from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from ..errors import ErrorCode
from ..models import DownloadError


PREVIEW_MAX_SECONDS = 35


class SourceAudioProbes:
    """Reuse full source scans within one job. Never reuse measurements for a staged output."""

    def __init__(self) -> None:
        self._versions: dict[Path, tuple[int, ...]] = {}
        self._profiles: dict[Path, dict[str, int | str | None]] = {}

    def check_unchanged(self, path: Path) -> None:
        try:
            stat = path.stat()
        except OSError as exc:
            raise DownloadError("无法读取候选音频文件。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True) from exc
        version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if self._versions.setdefault(path, version) != version:
            raise DownloadError("匹配期间源文件已变化，请重试。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)

    def measure(self, path: Path) -> dict[str, int | str | None]:
        self.check_unchanged(path)
        if path not in self._profiles:
            profile = probe_downloaded_audio(path, measure_bitrate=True)
            self.check_unchanged(path)
            self._profiles[path] = profile
        return self._profiles[path]


def is_linear_pcm(codec: str) -> bool:
    # A-law and mu-law are not linear PCM, even in a WAV container.
    return bool(re.fullmatch(r"pcm_(?:s(?:16|24|32|64)|f(?:32|64))(?:le|be)", codec))


def require_native_quality(profile: dict[str, Any], expected_seconds: int | None) -> str:
    """Check the actual audio stream before tags, artwork or output settings can affect it."""
    seconds = profile.get("duration_seconds")
    if not seconds or not expected_seconds or abs(seconds - expected_seconds) > 2:
        raise DownloadError("原始音频文件时长不匹配。", code=ErrorCode.NO_MATCH)
    codec = profile.get("codec") or ""
    container = profile.get("format")
    rate = profile.get("sample_rate_hz") or 0
    if not profile.get("audio_only"):
        raise DownloadError("原文件含有其他媒体轨道。", code=ErrorCode.NATIVE_UNAVAILABLE)
    if codec in {"flac", "alac"} or is_linear_pcm(codec):
        formats = {"flac": {"flac": ".flac"}, "alac": {"mov": ".m4a", "m4a": ".m4a", "mp4": ".m4a"}}
        extension = formats.get(codec, {"wav": ".wav", "aiff": ".aiff"}).get(container)
        if extension and rate >= 44_100 and (profile.get("bit_depth") or 0) >= 16:
            return extension
    elif codec == "mp3" and container == "mp3" and profile.get("mp3_320"):
        return ".mp3"
    raise DownloadError("源文件未达到原生 320 kbps MP3 或无损规格。", code=ErrorCode.NATIVE_UNAVAILABLE)


def validate_downloaded_audio(
    file_path: Path,
    expected_duration_seconds: int | None,
    *,
    verify_copy: bool = False,
    measure_bitrate: bool = False,
    source_probes: SourceAudioProbes | None = None,
) -> dict[str, int | str | None]:
    if not file_path.exists() or not file_path.is_file() or file_path.stat().st_size == 0:
        raise DownloadError("生成的音频文件不存在或内容为空。")

    if source_probes is not None and not verify_copy:
        profile = source_probes.measure(file_path)
    else:
        profile = probe_downloaded_audio(file_path, measure_bitrate=measure_bitrate or verify_copy)
    duration = profile.get("duration_seconds")
    if verify_copy:
        # Stream copy never decodes packets. A truncated FLAC can retain its full duration header.
        decoded = _decoded_seconds(file_path)
        if isinstance(duration, int) and abs(decoded - duration) > 1:
            raise DownloadError("音频文件解码时长与标记时长不匹配。")
        duration = round(decoded)
    if expected_duration_seconds and isinstance(duration, int):
        if expected_duration_seconds >= 60 and duration <= PREVIEW_MAX_SECONDS:
            raise DownloadError(f"检测到试听片段：文件只有 {duration} 秒，原曲约 {expected_duration_seconds} 秒。")
        allowed_difference = max(8, round(expected_duration_seconds * 0.05))
        if abs(duration - expected_duration_seconds) > allowed_difference:
            raise DownloadError(f"下载文件时长不匹配：文件 {duration} 秒，原曲约 {expected_duration_seconds} 秒。")
    return profile


def _decoded_seconds(file_path: Path) -> float:
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(file_path), "-map", "0:a:0",
        "-af", "asetpts=N/SR/TB", "-nostats", "-progress", "pipe:1", "-f", "null", "-",
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DownloadError(f"无法验证音频文件：{exc}") from exc
    progress = dict(line.split("=", 1) for line in completed.stdout.splitlines() if "=" in line)
    elapsed = _positive_int(progress.get("out_time_us"))
    if completed.returncode or not elapsed:
        raise DownloadError(f"音频文件无法完整解码：{completed.stderr.strip() or '没有有效音频'}")
    return elapsed / 1_000_000


def _probe(file_path: Path, *options: str) -> dict[str, Any]:
    command = ["ffprobe", "-v", "error", *options, "-of", "json=compact=1", str(file_path)]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
        if completed.returncode:
            raise DownloadError(f"无法检查音频文件：{completed.stderr.strip() or 'ffprobe 返回错误'}")
        return json.loads(completed.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise DownloadError(f"无法检查生成的音频文件：{exc}") from exc


def probe_downloaded_audio(file_path: Path, *, measure_bitrate: bool = False) -> dict[str, int | str | None]:
    payload = _probe(
        file_path, "-show_entries",
        "stream=index,codec_type,codec_name,sample_rate,channels,bits_per_sample,bits_per_raw_sample,bit_rate,duration,start_time"
        ":stream_disposition=attached_pic:stream_tags=isrc,tsrc,title,artist,album"
        ":format=format_name,duration:format_tags=isrc,tsrc,title,artist,album",
    )
    streams = payload.get("streams") or []
    stream = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if not stream:
        raise DownloadError("生成的文件里没有找到音频轨道。")
    cover_index = next((
        item["index"] for item in streams
        if item.get("codec_name") in {"mjpeg", "png"} and item.get("disposition", {}).get("attached_pic")
    ), None)
    container = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    duration = _positive_float(stream.get("duration")) or _positive_float(container.get("duration"))
    bitrate = _positive_int(stream.get("bit_rate"))
    mp3_320 = False
    rate = _positive_int(stream.get("sample_rate"))
    if measure_bitrate and (not bitrate or stream.get("codec_name") in {"mp3", "vorbis", "opus", "aac", "alac", "flac"}):
        # Count only audio. Container rates can include artwork or an entire video.
        data = _probe(file_path, "-select_streams", "a:0", "-show_entries", "packet=size,duration_time")
        packets = data.get("packets", [])
        sizes = [int(packet["size"]) for packet in packets]
        if stream.get("codec_name") == "mp3" and sizes:
            # Without a Xing header even the reported duration may be based on the first frames.
            times = [_positive_float(packet.get("duration_time")) for packet in packets]
            if all(times):
                duration = sum(times)
            if rate in {44_100, 48_000}:
                # MPEG-1 Layer III has 1152 samples and up to one padding byte per frame.
                size, remainder = divmod(320_000 * 1152, 8 * rate)
                mp3_320 = set(sizes) <= {size, size + int(bool(remainder))}
        audio_bytes = sum(sizes)
        if duration and audio_bytes:
            bitrate = round(audio_bytes * 8 / duration)
    formats = str(container.get("format_name") or "").split(",")
    # Ogg stores Vorbis comments on the audio stream, MP3 and FLAC normally use the container.
    tags = {key.lower(): value for scope in (container, stream) for key, value in scope.get("tags", {}).items()}
    suffix = file_path.suffix[1:].lower()
    return {
        "codec": str(stream.get("codec_name") or "") or None,
        "audio_only": all(item is stream or (item.get("codec_type") == "video"
                           and item.get("disposition", {}).get("attached_pic")) for item in streams),
        "has_start_delay": _positive_float(stream.get("start_time")) is not None,
        "mp3_320": mp3_320,
        "tag_isrc": tags.get("isrc") or tags.get("tsrc"),
        "tag_title": tags.get("title"),
        "tag_artist": tags.get("artist"),
        "tag_album": tags.get("album"),
        "format": suffix if suffix in formats else formats[0] or None,
        "channels": _positive_int(stream.get("channels")),
        "bit_depth": _positive_int(stream.get("bits_per_raw_sample")) or _positive_int(stream.get("bits_per_sample")),
        "cover_index": cover_index,
        "duration_seconds": round(duration) if duration else None,
        "bitrate_kbps": round(bitrate / 1000) if bitrate else None,
        "sample_rate_hz": rate,
    }


def _positive_int(value: Any) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _positive_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
