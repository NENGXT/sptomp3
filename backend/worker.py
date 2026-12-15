from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from .download import AUTO_AUDIO_OPTION
from .downloader import download_mp3_for_track
from .errors import ErrorCode, public_error_message
from .jobs import WORKER_RESULT_PREFIX, download_result_to_payload
from .models import DownloadError, TrackMetadata


def emit_result(payload: dict[str, Any]) -> None:
    # A failed yt-dlp download can leave a progress line without a newline.
    print("\n" + WORKER_RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


async def run() -> int:
    try:
        payload = json.load(sys.stdin)
        metadata = TrackMetadata(**payload["metadata"])
        result = download_mp3_for_track(
            metadata,
            Path(payload["output_dir"]),
            payload.get("search_query"),
            output_id=payload["job_id"],
            audio_bitrate_kbps=payload.get("audio_bitrate_kbps", AUTO_AUDIO_OPTION),
            audio_sample_rate_hz=payload.get("audio_sample_rate_hz", AUTO_AUDIO_OPTION),
            keep_original=payload.get("keep_original", False),
            quality_mode=payload.get("quality_mode", "standard"),
        )
        emit_result({"ok": True, "result": download_result_to_payload(result)})
        return 0
    except DownloadError as exc:
        emit_result(
            {
                "ok": False,
                "error": public_error_message(exc.code),
                "code": exc.code.value,
                "retryable": exc.retryable,
            }
        )
        return 2
    except Exception:
        emit_result(
            {
                "ok": False,
                "error": public_error_message(ErrorCode.INTERNAL_ERROR),
                "code": ErrorCode.INTERNAL_ERROR.value,
                "retryable": False,
            }
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
