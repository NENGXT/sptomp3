from __future__ import annotations

import glob
import hashlib
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import httpx
from yt_dlp import YoutubeDL

from .errors import ErrorCode
from .models import Candidate, DownloadError, DownloadResult
from .providers.native import USER_AGENT
from .services.audio_validation import (
    SourceAudioProbes, is_linear_pcm, probe_downloaded_audio, require_native_quality, validate_downloaded_audio,
)


DOWNLOAD_SOCKET_TIMEOUT = 20
ORIGINAL_MAX_BYTES = 1024 ** 3
DOWNLOAD_TOTAL_TIMEOUT_SECONDS = 5 * 60
ALBUM_COVER_TIMEOUT = 20
ALBUM_COVER_MAX_BYTES = 8 * 1024 * 1024
AUTO_AUDIO_OPTION = 0
DEFAULT_AUDIO_BITRATE_KBPS = AUTO_AUDIO_OPTION
DEFAULT_AUDIO_SAMPLE_RATE_HZ = AUTO_AUDIO_OPTION
SUPPORTED_AUDIO_BITRATES_KBPS = {128, 192, 256, 320}
SUPPORTED_AUDIO_SAMPLE_RATES_HZ = {44_100, 48_000}
AUDIO_MEDIA_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".opus": "audio/ogg",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".aiff": "audio/aiff",
}
ORIGINAL_EXTENSIONS = {
    "mp3": ".mp3", "aac": ".m4a", "alac": ".m4a", "flac": ".flac",
    "opus": ".opus", "vorbis": ".ogg",
}
LOSSLESS_CODECS = {"flac", "alac", "wav", "aiff", "aif", "ape", "wavpack"}


def output_job_tag(job_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "", job_id)


def is_generated_audio_file(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_MEDIA_TYPES and re.search(r"-[0-9a-f]{32}$", path.stem) is not None


def _staging_prefix(kind: str, base_name: str) -> str:
    # The parent process uses this tag for cleanup if the worker is stopped mid-transfer.
    tag = output_job_tag(base_name.rsplit("-", 1)[-1])
    return f".{kind}-{tag}.{uuid.uuid4().hex}"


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
    source_codec: str | None = None,
) -> tuple[int, int, str]:
    if (
        source_codec == "mp3"
        and source_sample_rate_hz
        and requested_sample_rate_hz in (AUTO_AUDIO_OPTION, source_sample_rate_hz)
        and requested_bitrate_kbps in (AUTO_AUDIO_OPTION, source_bitrate_kbps)
    ):
        return source_bitrate_kbps or 0, source_sample_rate_hz, "copy"

    # An AAC or Opus bitrate is not an equivalent MP3 encoding target.
    bitrate = requested_bitrate_kbps or max(SUPPORTED_AUDIO_BITRATES_KBPS)
    sample_rate = requested_sample_rate_hz
    if sample_rate == AUTO_AUDIO_OPTION:
        if source_sample_rate_hz == 32_000:
            sample_rate = 32_000
        elif source_sample_rate_hz and source_sample_rate_hz % 44_100 == 0:
            sample_rate = 44_100
        else:
            sample_rate = 48_000 if source_sample_rate_hz and source_sample_rate_hz >= 46_000 else 44_100
    mode = "smart" if requested_bitrate_kbps == AUTO_AUDIO_OPTION else "manual"
    return bitrate, sample_rate, mode


def is_lossless_codec(codec: str) -> bool:
    return codec in LOSSLESS_CODECS or is_linear_pcm(codec)


def select_audio_format(context: dict[str, Any]) -> Iterator[dict[str, Any]]:
    # yt-dlp supplies formats from worst to best. Keep its ordering for ties,
    # including similarly rated Opus and AAC variants of the same track.
    formats = [
        item for item in reversed(context["formats"])
        if item.get("acodec") != "none" and not item.get("has_drm")
    ]
    if not formats:
        return
    audio = [item for item in formats if item.get("vcodec") == "none"]
    choices = audio or formats
    preferred = choices[0]

    def rank(item: dict[str, Any]) -> tuple:
        codec = str(item.get("acodec") or item.get("ext") or "").lower()
        abr = item.get("abr") or (item.get("tbr") if audio else None)
        return (
            is_lossless_codec(codec),
            item.get("quality") if item.get("quality") is not None else -1,
            item.get("source_preference") if item.get("source_preference") is not None else -1,
            round((abr or 0) / 16),
        )

    # Higher total bitrate on a different channel mix is not a quality upgrade.
    yield max(
        (item for item in choices if item.get("language") == preferred.get("language")
         and item.get("preference") == preferred.get("preference")
         and (item.get("audio_channels") or 2) == (preferred.get("audio_channels") or 2)),
        key=rank,
    )


def ensure_runtime_dependencies() -> None:
    if shutil.which("ffprobe") is None:
        raise DownloadError("找不到 ffprobe，无法验证音频文件。")
    if shutil.which("ffmpeg") is None:
        raise DownloadError("找不到 ffmpeg。请先安装 ffmpeg，MP3 转换需要它。")


@contextmanager
def audio_source(
    source_url: str, output_dir: Path, base_name: str, *, deadline: float | None = None,
) -> Iterator[tuple[Path, str, str]]:
    local = resolve_local_audio_path(source_url)
    if local is not None:
        yield local, local.name, str(local.resolve())
        return

    prefix = _staging_prefix("source", base_name) + "."
    now = time.monotonic()
    stop_at = now + DOWNLOAD_TOTAL_TIMEOUT_SECONDS if deadline is None else deadline
    if stop_at <= now:
        raise DownloadError("下载音轨超时。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)

    def check_timeout(_: dict[str, Any]) -> None:
        if time.monotonic() >= stop_at:
            raise DownloadError("下载音轨超时。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)

    options = {
        "format": select_audio_format,
        "format_sort": ["lang", "quality", "source", "channels:2"],
        "paths": {"home": str(output_dir)},
        "outtmpl": prefix + "%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "no_warnings": True,
        "socket_timeout": min(DOWNLOAD_SOCKET_TIMEOUT, stop_at - now),
        "retries": 1,
        "fragment_retries": 1,
        "file_access_retries": 1,
        "progress_hooks": [check_timeout],
    }
    try:
        try:
            with YoutubeDL(options) as ydl:
                info = ydl.extract_info(source_url, download=True)
        except Exception as exc:
            raise DownloadError(f"下载失败：{exc}") from exc

        entry = _first_entry(info)
        downloads = entry.get("requested_downloads") or []
        if len(downloads) != 1 or not downloads[0].get("filepath"):
            raise DownloadError("下载完成后没有找到唯一的音频文件。")
        path = Path(downloads[0]["filepath"])
        if (
            path.parent.resolve() != output_dir.resolve() or not path.name.startswith(prefix)
            or path.is_symlink() or not path.is_file()
        ):
            raise DownloadError("下载的音频文件不属于当前任务。")
        yield path, str(entry.get("title") or ""), str(entry.get("webpage_url") or source_url)
    finally:
        for path in output_dir.glob(prefix + "*"):
            path.unlink(missing_ok=True)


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
    keep_original: bool = False,
) -> DownloadResult:
    audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
        audio_bitrate_kbps, audio_sample_rate_hz,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    with audio_source(source_url, output_dir, base_name) as (source_path, source_title, resolved_url):
        return download_mp3_from_local_file(
            source_path, output_dir, base_name, display_title, artist, album, duration_seconds,
            thumbnail_url, isrc, metadata_source, match_score, matched_candidate,
            audio_bitrate_kbps, audio_sample_rate_hz,
            source_title=source_title or display_title, source_url=resolved_url, keep_original=keep_original,
        )


def resolve_local_audio_path(source_url: str) -> Path | None:
    if not source_url or source_url.lower().startswith(("https://", "http://")):
        return None
    if source_url.startswith("file://"):
        parsed = urlparse(source_url)
        path = Path(unquote(parsed.path)).expanduser()
        return path if path.exists() and path.is_file() else None
    path = Path(source_url).expanduser()
    if path.exists() and path.is_file():
        return path
    return None


def _fetch_original(url: str, path: Path, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DownloadError("原文件下载超时。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    with httpx.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=min(remaining, DOWNLOAD_SOCKET_TIMEOUT),
                      follow_redirects=True) as response:
        response.raise_for_status()
        if response.status_code != 200 or "content-range" in response.headers:
            raise DownloadError("原文件下载只返回了部分内容。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
        with path.open("xb") as handle:
            for chunk in response.iter_bytes(128 * 1024):
                if time.monotonic() >= deadline:
                    raise DownloadError("原文件下载超时。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
                # Reject web pages and playlists before probing. The codec is verified separately.
                if not handle.tell() and not (
                    chunk.startswith((b"fLaC", b"ID3", b"RIFF", b"RF64", b"FORM", b"OggS", b"\x1a\x45\xdf\xa3"))
                    or chunk[4:8] == b"ftyp" or (len(chunk) >= 2 and chunk[0] == 0xff and chunk[1] & 0xe0 == 0xe0)
                ):
                    raise DownloadError("下载内容不属于支持的原始音频格式。", code=ErrorCode.NATIVE_UNAVAILABLE)
                if handle.tell() + len(chunk) > ORIGINAL_MAX_BYTES:
                    raise DownloadError("原文件超过单曲大小限制。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=False)
                handle.write(chunk)
            if not handle.tell():
                raise DownloadError("原文件下载内容为空。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)


def _transfer_original(url: str, path: Path, deadline: float) -> None:
    try:
        try:
            _fetch_original(url, path, deadline)
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ReadTimeout):
            # Restart one interrupted transfer while this source still has time. Never join two responses.
            if not path.exists() or time.monotonic() >= deadline:
                raise
            path.unlink()
            _fetch_original(url, path, deadline)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise DownloadError(f"原文件下载 HTTP {status}", code=ErrorCode.SOURCE_UNAVAILABLE,
                            retryable=status in {408, 429} or status >= 500) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise DownloadError(f"原文件传输失败 ({type(exc).__name__})", code=ErrorCode.SOURCE_UNAVAILABLE,
                            retryable=True) from exc
    except OSError as exc:
        raise DownloadError("无法写入原始音频文件。", code=ErrorCode.CONVERSION_FAILED) from exc


@contextmanager
def original_file(url: str, output_dir: Path, base_name: str, *, deadline: float) -> Iterator[Path]:
    """Fetch one authorized file, never a player, playlist, preview or extractor fallback."""
    if not url.lower().startswith(("https://", "http://")):
        local = resolve_local_audio_path(url)
        if not local:
            raise DownloadError("已授权的本地音频文件不存在。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=False)
        yield local
        return

    path = output_dir / (_staging_prefix("source", base_name) + ".audio")
    try:
        _transfer_original(url, path, deadline)
        yield path
    finally:
        path.unlink(missing_ok=True)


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
    *,
    source_title: str | None = None,
    source_url: str | None = None,
    keep_original: bool = False,
    native_only: bool = False,
    source_probes: SourceAudioProbes | None = None,
) -> DownloadResult:
    audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
        audio_bitrate_kbps, audio_sample_rate_hz,
    )
    source_profile = (source_probes.measure(source_path) if source_probes is not None
                      else probe_downloaded_audio(source_path, measure_bitrate=True))
    codec = str(source_profile["codec"] or "")
    output_bitrate, output_sample_rate, output_mode = choose_audio_output_options(
        audio_bitrate_kbps, audio_sample_rate_hz, source_profile["bitrate_kbps"],
        source_profile["sample_rate_hz"], codec,
    )
    extension = ".mp3"
    if native_only:
        extension = require_native_quality(source_profile, duration_seconds)
        output_mode = "native"
    elif keep_original:
        extension = ORIGINAL_EXTENSIONS.get(codec)
        if codec.startswith("pcm_"):
            extension = ".aiff" if codec.endswith("be") or source_profile["format"] == "aiff" else ".wav"
        if codec in {"opus", "vorbis"} and source_profile["format"] in {"webm", "matroska"}:
            # Preserve WebM timing. Ogg remuxing can introduce rounding at the last Opus packet.
            extension = ".webm"
        if not extension:
            raise DownloadError(
                f"无法保留这种音频编码，请选择 MP3 转换：{codec}",
                code=ErrorCode.ORIGINAL_UNSUPPORTED, retryable=False,
            )
        output_mode = "original"

    output_dir.mkdir(parents=True, exist_ok=True)
    file_path = output_dir / f"{base_name}{extension}"
    if file_path.resolve() == source_path.resolve():
        raise DownloadError("输出路径与原始音频文件相同。")
    staged = output_dir / (_staging_prefix("encode", base_name) + extension)
    copy_audio = output_mode in {"copy", "original", "native"}
    try:
        if native_only:
            # Do not remux a complete high-quality file. Keep its gapless timing, credits and artwork.
            shutil.copyfile(source_path, staged)
            with source_path.open("rb") as src, staged.open("rb") as dest:
                if hashlib.file_digest(src, "sha256").digest() != hashlib.file_digest(dest, "sha256").digest():
                    raise DownloadError("原始音频文件复制校验失败。")
        else:
            command = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(source_path), "-map", "0:a:0"]
            if copy_audio:
                command.extend(["-c:a", "copy"])
            else:
                command.extend(["-c:a", "libmp3lame", "-b:a", f"{output_bitrate}k", "-ar", str(output_sample_rate)])
            if source_profile["cover_index"] is not None and extension in {".mp3", ".flac", ".m4a"}:
                command.extend([
                    "-map", f"0:{source_profile['cover_index']}", "-c:v", "copy", "-disposition:v:0", "attached_pic",
                ])
            command.extend(["-map_metadata", "-1", "-map_chapters", "-1"])
            if extension == ".aiff":
                command.extend(["-write_id3v2", "1"])
            if extension in {".mp3", ".aiff"}:
                command.extend(["-id3v2_version", "3"])
            isrc_tag = "TSRC" if extension in {".mp3", ".aiff"} else "ISRC"
            for key, value in (("title", display_title), ("artist", artist), ("album", album), (isrc_tag, isrc)):
                if value:
                    command.extend(["-metadata", f"{key}={value}"])
            # Adding a Xing header to a headerless MP3 would skip 529 valid samples.
            preserve_start = copy_audio and codec == "mp3" and not source_profile["has_start_delay"]
            if preserve_start:
                command.extend(["-write_xing", "0"])
            command.append(str(staged))
            completed = subprocess.run(
                command, capture_output=True, text=True, check=False, timeout=DOWNLOAD_TOTAL_TIMEOUT_SECONDS,
            )
            if completed.returncode:
                lines = completed.stderr.strip().splitlines()
                detail = lines[-1] if lines else "ffmpeg 返回错误"
                raise DownloadError(f"音频转换失败：{detail}")
            embed_album_cover_if_available(staged, thumbnail_url, output_dir, base_name, preserve_start=preserve_start)
        output_profile = validate_downloaded_audio(staged, duration_seconds, verify_copy=copy_audio)
        if copy_audio:
            for field in ("codec", "sample_rate_hz", "channels", "bit_depth"):
                if output_profile[field] != source_profile[field]:
                    raise DownloadError("音频文件与原始音轨规格不一致。")
        elif (
            output_profile["codec"] != "mp3"
            or output_profile["sample_rate_hz"] != output_sample_rate
            or output_profile["bitrate_kbps"] != output_bitrate
        ):
            raise DownloadError("MP3 转换结果与所选码率或采样率不一致。")
        if source_probes is not None:
            source_probes.check_unchanged(source_path)
        staged.replace(file_path)
    except subprocess.TimeoutExpired as exc:
        raise DownloadError("音频转换超时。") from exc
    except OSError as exc:
        raise DownloadError(f"无法写入音频文件：{exc}") from exc
    finally:
        staged.unlink(missing_ok=True)

    return DownloadResult(
        title=display_title,
        artist=artist,
        album=album,
        duration_seconds=duration_seconds,
        source_title=source_title or source_path.name,
        source_url=source_url or str(source_path),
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
        cover_embedded=output_profile["cover_index"] is not None,
        audio_bitrate_kbps=source_profile["bitrate_kbps"] if copy_audio else output_profile["bitrate_kbps"],
        audio_sample_rate_hz=output_profile["sample_rate_hz"],
        audio_output_mode=output_mode,
        source_audio_codec=source_profile.get("codec"),
        source_audio_format=source_profile.get("format"),
        source_audio_bitrate_kbps=source_profile.get("bitrate_kbps"),
        source_audio_sample_rate_hz=source_profile.get("sample_rate_hz"),
        source_audio_channels=source_profile.get("channels"),
        source_audio_bit_depth=source_profile.get("bit_depth"),
    )


def embed_album_cover_if_available(
    file_path: Path, thumbnail_url: str | None, output_dir: Path, base_name: str, *, preserve_start: bool = False,
) -> bool:
    if not thumbnail_url or file_path.suffix not in {".mp3", ".flac", ".m4a"}:
        return False

    cover_path = download_album_cover(thumbnail_url, output_dir, base_name)
    if cover_path is None:
        return False

    temp_path = output_dir / (_staging_prefix("cover", base_name) + file_path.suffix)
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
        "-disposition:v:0",
        "attached_pic",
        "-metadata:s:v",
        "title=Album cover",
        "-metadata:s:v",
        "comment=Cover (front)",
        *(["-id3v2_version", "3"] if file_path.suffix == ".mp3" else []),
        *(["-write_xing", "0"] if preserve_start else []),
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

    cover_path = output_dir / (_staging_prefix("cover", base_name) + suffix)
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
