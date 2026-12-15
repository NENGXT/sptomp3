from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Awaitable, Callable, TypeVar

from ..downloader import DownloadError, fetch_track_metadata
from ..errors import ErrorCode, public_error_message
from ..jobs import (
    JOBS,
    JOB_SEMAPHORE,
    Job,
    cleanup_expired_artifacts,
    cleanup_job_outputs,
    run_download_worker,
)
from ..models import TrackMetadata
from ..storage.identity_cache import TrackIdentityCache


MAX_OPERATION_ATTEMPTS = 3
RETRY_DELAYS_SECONDS = (0.25, 0.75)
T = TypeVar("T")


def _cancelled_error() -> DownloadError:
    return DownloadError(public_error_message(ErrorCode.CANCELLED), code=ErrorCode.CANCELLED)


async def _run_with_retries(
    job: Job,
    stage: str,
    operation: Callable[[], Awaitable[T]],
    *,
    cleanup_before_retry: Callable[[], None] | None = None,
) -> T:
    for attempt in range(1, MAX_OPERATION_ATTEMPTS + 1):
        if job.cancel_requested:
            raise _cancelled_error()
        try:
            result = await operation()
            if job.cancel_requested:
                raise _cancelled_error()
            return result
        except DownloadError as exc:
            failure = exc
        except (TimeoutError, ConnectionError) as exc:
            failure = DownloadError(
                "上游服务连接暂时不可用。",
                code=ErrorCode.SOURCE_UNAVAILABLE,
                retryable=True,
            )
            failure.__cause__ = exc
        if failure.code == ErrorCode.CANCELLED or job.cancel_requested:
            raise _cancelled_error() from failure
        if not failure.retryable or attempt >= MAX_OPERATION_ATTEMPTS:
            raise failure
        if cleanup_before_retry is not None:
            cleanup_before_retry()
        job.set_status(stage, f"临时连接失败，正在进行第 {attempt + 1} / {MAX_OPERATION_ATTEMPTS} 次尝试")
        await asyncio.sleep(RETRY_DELAYS_SECONDS[attempt - 1])
    raise AssertionError("retry loop exited unexpectedly")


async def run_download_job(
    job_id: str,
    track_url: str,
    search_query: str | None,
    audio_bitrate_kbps: int,
    audio_sample_rate_hz: int,
    download_dir: Path,
    identity_cache: TrackIdentityCache | None = None,
    *,
    keep_original: bool = False,
    quality_mode: str = "standard",
) -> None:
    job = JOBS[job_id]
    try:
        if job.cancel_requested:
            raise _cancelled_error()
        cache = identity_cache or TrackIdentityCache()
        job.set_status("queued", "等待可用下载任务槽")
        async with JOB_SEMAPHORE:
            if job.cancel_requested:
                raise _cancelled_error()
            job.set_status("metadata", "正在读取原始音乐链接里的歌曲信息")
            metadata = cache.get(track_url)
            if metadata is None:
                async def fetch_metadata() -> TrackMetadata:
                    return await fetch_track_metadata(track_url)

                metadata = await _run_with_retries(job, "metadata", fetch_metadata)
                cache.put(track_url, metadata)
                cache_note = "并已保存歌曲身份缓存"
            else:
                cache_note = "（来自本地身份缓存）"
            artist_note = f" - {metadata.artist}" if metadata.artist else ""
            job.set_status("metadata", f"已识别：{metadata.title}{artist_note}{cache_note}")

            job.set_status("downloading", "正在核对同一录音并检查原生 320 或无损文件" if quality_mode != "standard"
                           else "正在跨多个来源严格匹配同一首歌并下载")
            async def download() -> dict:
                return await run_download_worker(
                    metadata,
                    download_dir,
                    search_query,
                    job.id,
                    audio_bitrate_kbps=audio_bitrate_kbps,
                    audio_sample_rate_hz=audio_sample_rate_hz,
                    keep_original=keep_original,
                    quality_mode=quality_mode,
                )

            job.result = await _run_with_retries(
                job,
                "downloading",
                download,
                cleanup_before_retry=lambda: cleanup_job_outputs(download_dir, job.id),
            )
            if job.cancel_requested:
                cleanup_job_outputs(download_dir, job.id)
                raise _cancelled_error()
            job.set_status("done", "原始音轨已准备好" if keep_original or quality_mode != "standard" else "MP3 已准备好")
    except DownloadError as exc:
        if job.cancel_requested:
            exc = _cancelled_error()
        job.error = public_error_message(exc.code)
        job.code = exc.code.value
        job.retryable = exc.retryable
        terminal_status = "cancelled" if exc.code == ErrorCode.CANCELLED else "error"
        if job.status != terminal_status:
            job.set_status(terminal_status, job.error)
    except Exception:
        code = ErrorCode.CANCELLED if job.cancel_requested else ErrorCode.INTERNAL_ERROR
        job.error = public_error_message(code)
        job.code = code.value
        job.retryable = False
        terminal_status = "cancelled" if job.cancel_requested else "error"
        if job.status != terminal_status:
            job.set_status(terminal_status, job.error)
    finally:
        if job.status in {"error", "cancelled"}:
            job.result = None
            cleanup_job_outputs(download_dir, job.id)
        cleanup_expired_artifacts(download_dir)
