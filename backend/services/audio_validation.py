from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from ..models import DownloadError


PREVIEW_MAX_SECONDS = 35


def validate_downloaded_audio(file_path: Path, expected_duration_seconds: int | None) -> dict[str, int | str | None]:
    if not file_path.exists() or not file_path.is_file() or file_path.stat().st_size == 0:
        raise DownloadError("生成的音频文件不存在或内容为空。")

    profile = probe_downloaded_audio(file_path)
    duration = profile.get("duration_seconds")
    if expected_duration_seconds and isinstance(duration, int):
        if expected_duration_seconds >= 60 and duration <= PREVIEW_MAX_SECONDS:
            raise DownloadError(f"检测到试听片段：文件只有 {duration} 秒，原曲约 {expected_duration_seconds} 秒。")
        allowed_difference = max(8, round(expected_duration_seconds * 0.05))
        if abs(duration - expected_duration_seconds) > allowed_difference:
            raise DownloadError(f"下载文件时长不匹配：文件 {duration} 秒，原曲约 {expected_duration_seconds} 秒。")
    return profile


def probe_downloaded_audio(file_path: Path) -> dict[str, int | str | None]:
    command = [
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_name,sample_rate,bit_rate,duration:format=duration,bit_rate",
        "-of", "json", str(file_path),
    ]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
        payload = json.loads(completed.stdout or "{}") if completed.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise DownloadError(f"无法检查生成的音频文件：{exc}") from exc
    streams = payload.get("streams") or []
    if not streams or not isinstance(streams[0], dict):
        raise DownloadError("生成的文件里没有找到音频轨道。")
    stream = streams[0]
    container = payload.get("format") if isinstance(payload.get("format"), dict) else {}
    duration = _positive_float(stream.get("duration")) or _positive_float(container.get("duration"))
    bitrate = _positive_int(stream.get("bit_rate")) or _positive_int(container.get("bit_rate"))
    return {
        "codec": str(stream.get("codec_name") or "") or None,
        "duration_seconds": round(duration) if duration else None,
        "bitrate_kbps": round(bitrate / 1000) if bitrate else None,
        "sample_rate_hz": _positive_int(stream.get("sample_rate")),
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
