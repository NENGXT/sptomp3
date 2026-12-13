from __future__ import annotations

import glob
import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from yt_dlp import YoutubeDL

from .models import Candidate, DownloadError, DownloadResult
from .services.audio_validation import validate_downloaded_audio


DOWNLOAD_SOCKET_TIMEOUT = 20
DOWNLOAD_TOTAL_TIMEOUT_SECONDS = 5 * 60
ALBUM_COVER_TIMEOUT = 20
ALBUM_COVER_MAX_BYTES = 8 * 1024 * 1024
AUTO_AUDIO_OPTION = 0
DEFAULT_AUDIO_BITRATE_KBPS = AUTO_AUDIO_OPTION
DEFAULT_AUDIO_SAMPLE_RATE_HZ = AUTO_AUDIO_OPTION
SUPPORTED_AUDIO_BITRATES_KBPS = {128, 192, 256, 320}
SUPPORTED_AUDIO_SAMPLE_RATES_HZ = {44_100, 48_000}


def output_job_tag(job_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "", job_id)


def normalize_audio_output_options(bitrate_kbps: int, sample_rate_hz: int) -> tuple[int, int]:
    try:
        bitrate = int(bitrate_kbps)
        sample_rate = int(sample_rate_hz)
    except (TypeError, ValueError) as exc:
        raise DownloadError("音质或采样率不是有效数字。") from exc
    if bitrate != AUTO_AUDIO_OPTION and bitrate not in SUPPORTED_AUDIO_BITRATES_KBPS:
        raise DownloadError("不支持这个 MP3 音质，请选择智能最高、128、192、256 或 320 kbps。")
    if sample_rate != AUTO_AUDIO_OPTION and sample_rate not in SUPPORTED_AUDIO_SAMPLE_RATES_HZ:
        raise DownloadError("不支持这个 MP3 采样率，请选择跟随音源、44.1 或 48 kHz。")
    return bitrate, sample_rate


def choose_audio_output_options(
    requested_bitrate_kbps: int,
    requested_sample_rate_hz: int,
    source_bitrate_kbps: int | None,
    source_sample_rate_hz: int | None,
) -> tuple[int, int, str]:
    bitrate = requested_bitrate_kbps
    if bitrate == AUTO_AUDIO_OPTION:
        if not source_bitrate_kbps:
            bitrate = 320
        elif source_bitrate_kbps <= 144:
            bitrate = 128
        elif source_bitrate_kbps <= 224:
            bitrate = 192
        elif source_bitrate_kbps <= 288:
            bitrate = 256
        else:
            bitrate = 320

    sample_rate = requested_sample_rate_hz
    if sample_rate == AUTO_AUDIO_OPTION:
        sample_rate = 48_000 if source_sample_rate_hz and source_sample_rate_hz >= 46_000 else 44_100

    mode = "smart" if AUTO_AUDIO_OPTION in {requested_bitrate_kbps, requested_sample_rate_hz} else "manual"
    return bitrate, sample_rate, mode


def probe_local_audio(source_path: Path) -> dict[str, Any]:
    command = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,bit_rate:format=format_name,bit_rate",
        "-of", "json", str(source_path),
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
        payload = json.loads(completed.stdout or "{}") if completed.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        payload = {}
    streams = payload.get("streams") or []
    stream = streams[0] if streams and isinstance(streams[0], dict) else {}
    container = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    bitrate = _positive_int(stream.get("bit_rate")) or _positive_int(container.get("bit_rate"))
    return {
        "codec": _optional_string(stream.get("codec_name")),
        "format": _optional_string(container.get("format_name")) or source_path.suffix.lstrip(".") or None,
        "bitrate_kbps": round(bitrate / 1000) if bitrate else None,
        "sample_rate_hz": _positive_int(stream.get("sample_rate")),
    }


def audio_profile_from_yt_dlp_info(info: dict[str, Any]) -> dict[str, Any]:
    entry = _first_entry(info)
    bitrate = entry.get("abr") or entry.get("tbr")
    return {
        "codec": _optional_string(entry.get("acodec")),
        "format": _optional_string(entry.get("audio_ext") or entry.get("ext")),
        "bitrate_kbps": round(float(bitrate)) if isinstance(bitrate, (int, float)) and bitrate > 0 else None,
        "sample_rate_hz": _positive_int(entry.get("asr")),
    }


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _optional_string(value: Any) -> str | None:
    text = str(value or "").strip()
    return text if text and text.lower() != "none" else None


def ensure_runtime_dependencies() -> None:
    if shutil.which("ffmpeg") is None:
        raise DownloadError("找不到 ffmpeg。请先安装 ffmpeg，MP3 转换需要它。")


def download_mp3_from_url(
    source_url: str,
    output_dir: Path,
    base_name: str,
    display_title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
    thumbnail_url: str | None,
    isrc: str | None,
    metadata_source: str | None,
    match_score: int | None,
    matched_candidate: Candidate | None = None,
    audio_bitrate_kbps: int = DEFAULT_AUDIO_BITRATE_KBPS,
    audio_sample_rate_hz: int = DEFAULT_AUDIO_SAMPLE_RATE_HZ,
) -> DownloadResult:
    audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
        audio_bitrate_kbps,
        audio_sample_rate_hz,
    )
    local_source = resolve_local_audio_path(source_url)
    if local_source is not None:
        return download_mp3_from_local_file(
            local_source,
            output_dir=output_dir,
            base_name=base_name,
            display_title=display_title,
            artist=artist,
            album=album,
            duration_seconds=duration_seconds,
            thumbnail_url=thumbnail_url,
            isrc=isrc,
            metadata_source=metadata_source,
            match_score=match_score,
            matched_candidate=matched_candidate,
            audio_bitrate_kbps=audio_bitrate_kbps,
            audio_sample_rate_hz=audio_sample_rate_hz,
        )

    output_template = str(output_dir / base_name).replace("%", "%%") + ".%(ext)s"
    file_path = output_dir / f"{base_name}.mp3"
    started_at = time.monotonic()

    def abort_if_download_takes_too_long(_: dict[str, Any]) -> None:
        if time.monotonic() - started_at > DOWNLOAD_TOTAL_TIMEOUT_SECONDS:
            raise DownloadError(f"下载超过 {DOWNLOAD_TOTAL_TIMEOUT_SECONDS // 60} 分钟，已自动停止。")

    common_ydl_opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": DOWNLOAD_SOCKET_TIMEOUT,
        "retries": 1,
        "fragment_retries": 1,
        "file_access_retries": 1,
    }
    try:
        with YoutubeDL(common_ydl_opts) as ydl:
            inspected_info = ydl.extract_info(source_url, download=False)
    except Exception as exc:
        raise DownloadError(f"无法读取音源规格：{exc}") from exc
    source_profile = audio_profile_from_yt_dlp_info(inspected_info)
    output_bitrate, output_sample_rate, output_mode = choose_audio_output_options(
        audio_bitrate_kbps,
        audio_sample_rate_hz,
        source_profile["bitrate_kbps"],
        source_profile["sample_rate_hz"],
    )

    ydl_opts: dict[str, Any] = {
        **common_ydl_opts,
        "outtmpl": output_template,
        "progress_hooks": [abort_if_download_takes_too_long],
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": str(output_bitrate),
            }
        ],
        "postprocessor_args": {
            "extractaudio+ffmpeg_o": ["-ar", str(output_sample_rate)],
        },
    }

    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(source_url, download=True)
    except Exception as exc:
        remove_partial_outputs(output_dir, base_name)
        raise DownloadError(f"下载失败：{exc}") from exc

    entry = _first_entry(info)
    source_title = str(entry.get("title") or display_title)
    source_url = str(entry.get("webpage_url") or entry.get("url") or "")

    if not file_path.exists():
        matches = sorted(
            output_dir.glob(f"{glob.escape(base_name)}.*.mp3"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        if matches:
            file_path = matches[0]

    if not file_path.exists():
        raise DownloadError("下载完成后没有找到 MP3 文件。")

    try:
        cover_embedded = embed_album_cover_if_available(file_path, thumbnail_url, output_dir, base_name)
        embed_mp3_tags(file_path, display_title, artist, album, isrc, output_dir, base_name)
        output_profile = validate_downloaded_audio(file_path, duration_seconds)
    except DownloadError:
        remove_partial_outputs(output_dir, base_name)
        raise

    return build_download_result(
        file_path=file_path,
        source_title=source_title,
        source_url=source_url,
        display_title=display_title,
        artist=artist,
        album=album,
        duration_seconds=duration_seconds,
        thumbnail_url=thumbnail_url,
        isrc=isrc,
        metadata_source=metadata_source,
        match_score=match_score,
        matched_candidate=matched_candidate,
        cover_embedded=cover_embedded,
        audio_bitrate_kbps=int(output_profile.get("bitrate_kbps") or output_bitrate),
        audio_sample_rate_hz=int(output_profile.get("sample_rate_hz") or output_sample_rate),
        audio_output_mode=output_mode,
        source_profile=source_profile,
    )


def resolve_local_audio_path(source_url: str) -> Path | None:
    if not source_url:
        return None
    if source_url.startswith("file://"):
        parsed = urlparse(source_url)
        path = Path(unquote(parsed.path)).expanduser()
        return path if path.exists() and path.is_file() else None
    path = Path(source_url).expanduser()
    if path.exists() and path.is_file():
        return path
    return None


def download_mp3_from_local_file(
    source_path: Path,
    output_dir: Path,
    base_name: str,
    display_title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
    thumbnail_url: str | None,
    isrc: str | None,
    metadata_source: str | None,
    match_score: int | None,
    matched_candidate: Candidate | None = None,
    audio_bitrate_kbps: int = DEFAULT_AUDIO_BITRATE_KBPS,
    audio_sample_rate_hz: int = DEFAULT_AUDIO_SAMPLE_RATE_HZ,
) -> DownloadResult:
    audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
        audio_bitrate_kbps,
        audio_sample_rate_hz,
    )
    source_profile = probe_local_audio(source_path)
    output_bitrate, output_sample_rate, output_mode = choose_audio_output_options(
        audio_bitrate_kbps,
        audio_sample_rate_hz,
        source_profile["bitrate_kbps"],
        source_profile["sample_rate_hz"],
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / f"{base_name}.mp3"
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(source_path),
        "-vn",
        "-codec:a",
        "libmp3lame",
        "-b:a",
        f"{output_bitrate}k",
        "-ar",
        str(output_sample_rate),
        str(file_path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=DOWNLOAD_TOTAL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        remove_partial_outputs(output_dir, base_name)
        raise DownloadError(f"本地授权音频转换超过 {DOWNLOAD_TOTAL_TIMEOUT_SECONDS // 60} 分钟，已自动停止。") from exc
    except Exception as exc:
        remove_partial_outputs(output_dir, base_name)
        raise DownloadError(f"本地授权音频转换失败：{exc}") from exc
    if completed.returncode != 0:
        remove_partial_outputs(output_dir, base_name)
        lines = (completed.stderr or completed.stdout or "").strip().splitlines()
        detail = lines[-1] if lines else "ffmpeg 返回错误"
        raise DownloadError(f"本地授权音频转换失败：{detail}")
    if not file_path.exists():
        raise DownloadError("本地授权音频转换完成后没有找到 MP3 文件。")

    try:
        cover_embedded = embed_album_cover_if_available(file_path, thumbnail_url, output_dir, base_name)
        embed_mp3_tags(file_path, display_title, artist, album, isrc, output_dir, base_name)
        output_profile = validate_downloaded_audio(file_path, duration_seconds)
    except DownloadError:
        remove_partial_outputs(output_dir, base_name)
        raise

    return build_download_result(
        file_path=file_path,
        source_title=source_path.name,
        source_url=str(source_path),
        display_title=display_title,
        artist=artist,
        album=album,
        duration_seconds=duration_seconds,
        thumbnail_url=thumbnail_url,
        isrc=isrc,
        metadata_source=metadata_source,
        match_score=match_score,
        matched_candidate=matched_candidate,
        cover_embedded=cover_embedded,
        audio_bitrate_kbps=int(output_profile.get("bitrate_kbps") or output_bitrate),
        audio_sample_rate_hz=int(output_profile.get("sample_rate_hz") or output_sample_rate),
        audio_output_mode=output_mode,
        source_profile=source_profile,
    )


def build_download_result(
    file_path: Path,
    source_title: str,
    source_url: str,
    display_title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
    thumbnail_url: str | None,
    isrc: str | None,
    metadata_source: str | None,
    match_score: int | None,
    matched_candidate: Candidate | None,
    cover_embedded: bool,
    audio_bitrate_kbps: int,
    audio_sample_rate_hz: int,
    audio_output_mode: str,
    source_profile: dict[str, Any],
) -> DownloadResult:
    return DownloadResult(
        title=display_title,
        artist=artist,
        album=album,
        duration_seconds=duration_seconds,
        source_title=source_title,
        source_url=source_url,
        file_name=file_path.name,
        file_path=file_path,
        thumbnail_url=thumbnail_url,
        match_score=match_score,
        isrc=isrc,
        metadata_source=metadata_source,
        matched_artist=matched_candidate.artist if matched_candidate else None,
        matched_album=matched_candidate.album if matched_candidate else None,
        matched_duration_seconds=matched_candidate.duration_seconds if matched_candidate else None,
        matched_source=matched_candidate.source if matched_candidate else None,
        matched_video_type=matched_candidate.video_type if matched_candidate else None,
        cover_embedded=cover_embedded,
        audio_bitrate_kbps=audio_bitrate_kbps,
        audio_sample_rate_hz=audio_sample_rate_hz,
        audio_output_mode=audio_output_mode,
        source_audio_codec=source_profile.get("codec"),
        source_audio_format=source_profile.get("format"),
        source_audio_bitrate_kbps=source_profile.get("bitrate_kbps"),
        source_audio_sample_rate_hz=source_profile.get("sample_rate_hz"),
    )


def embed_album_cover_if_available(file_path: Path, thumbnail_url: str | None, output_dir: Path, base_name: str) -> bool:
    if not thumbnail_url:
        return False

    cover_path = download_album_cover(thumbnail_url, output_dir, base_name)
    if cover_path is None:
        return False

    temp_path = output_dir / f"{base_name}.{uuid.uuid4().hex}.cover.mp3"
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(file_path),
        "-i",
        str(cover_path),
        "-map",
        "0:a",
        "-map",
        "1:v",
        "-c:a",
        "copy",
        "-c:v",
        "mjpeg",
        "-id3v2_version",
        "3",
        "-metadata:s:v",
        "title=Album cover",
        "-metadata:s:v",
        "comment=Cover (front)",
        str(temp_path),
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=DOWNLOAD_TOTAL_TIMEOUT_SECONDS,
        )
        if completed.returncode != 0 or not temp_path.exists():
            return False
        temp_path.replace(file_path)
        return True
    except Exception:
        return False
    finally:
        for path in (cover_path, temp_path):
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                continue


def embed_mp3_tags(
    file_path: Path,
    title: str,
    artist: str | None,
    album: str | None,
    isrc: str | None,
    output_dir: Path,
    base_name: str,
) -> None:
    temp_path = output_dir / f"{base_name}.{uuid.uuid4().hex}.tags.mp3"
    command = [
        "ffmpeg", "-y", "-i", str(file_path), "-map", "0", "-c", "copy",
        "-id3v2_version", "3", "-metadata", f"title={title}",
    ]
    for key, value in (("artist", artist), ("album", album), ("TSRC", isrc)):
        if value:
            command.extend(["-metadata", f"{key}={value}"])
    command.append(str(temp_path))
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=60)
        if completed.returncode != 0 or not temp_path.exists() or temp_path.stat().st_size == 0:
            lines = (completed.stderr or completed.stdout or "").strip().splitlines()
            detail = lines[-1] if lines else "ffmpeg 返回错误"
            raise DownloadError(f"写入 MP3 歌曲信息失败：{detail}")
        temp_path.replace(file_path)
    finally:
        temp_path.unlink(missing_ok=True)


def download_album_cover(thumbnail_url: str, output_dir: Path, base_name: str) -> Path | None:
    try:
        with httpx.Client(timeout=ALBUM_COVER_TIMEOUT, follow_redirects=True, headers={"user-agent": "Mozilla/5.0"}) as client:
            response = client.get(thumbnail_url)
            if response.status_code >= 400:
                return None
            content = response.content
            if not content or len(content) > ALBUM_COVER_MAX_BYTES:
                return None
            suffix = cover_suffix_from_content_type(response.headers.get("content-type"))
    except Exception:
        return None

    cover_path = output_dir / f"{base_name}.{uuid.uuid4().hex}.cover{suffix}"
    try:
        cover_path.write_bytes(content)
    except OSError:
        return None
    return cover_path


def cover_suffix_from_content_type(content_type: str | None) -> str:
    value = (content_type or "").lower()
    if "png" in value:
        return ".png"
    if "webp" in value:
        return ".webp"
    return ".jpg"


def remove_partial_outputs(output_dir: Path, base_name: str) -> None:
    for path in output_dir.glob(f"{glob.escape(base_name)}.*"):
        if path.suffix.lower() not in {".mp3", ".m4a", ".webm", ".part", ".tmp"}:
            continue
        try:
            path.unlink()
        except OSError:
            continue


def _first_entry(info: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(info, dict):
        return {}
    entries = info.get("entries")
    if isinstance(entries, list) and entries:
        first = entries[0]
        return first if isinstance(first, dict) else {}
    return info
