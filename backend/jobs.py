from __future__ import annotations

import asyncio
import json
import os
import signal
import secrets
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .download import AUTO_AUDIO_OPTION, output_job_tag
from .errors import ErrorCode, public_error_message
from .models import DownloadError, DownloadResult, TrackMetadata


MAX_CONCURRENT_JOBS = 2
MAX_ACTIVE_JOBS = 20
JOB_RETENTION_SECONDS = 6 * 60 * 60
DOWNLOAD_RETENTION_SECONDS = 24 * 60 * 60
CLEANUP_INTERVAL_SECONDS = 10 * 60
DOWNLOAD_JOB_TIMEOUT_SECONDS = 5 * 60
WORKER_STOP_GRACE_SECONDS = 3
WORKER_RESULT_PREFIX = "SPTOMP3_RESULT="


class JobQueueFullError(RuntimeError):
    pass


@dataclass
class Job:
    id: str
    access_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    status: str = "queued"
    message: str = "等待开始"
    result: dict[str, Any] | None = None
    error: str | None = None
    code: str | None = None
    retryable: bool = False
    cancel_requested: bool = False
    history: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def set_status(self, status: str, message: str) -> None:
        self.status = status
        self.message = message
        self.updated_at = time.time()
        self.history.append(message)


JOBS: dict[str, Job] = {}
ACTIVE_WORKERS: dict[str, asyncio.subprocess.Process] = {}
JOB_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_JOBS)
LAST_CLEANUP_AT = 0.0


def create_job() -> Job:
    active_jobs = sum(1 for job in JOBS.values() if job.status not in {"done", "error", "cancelled"})
    if active_jobs >= MAX_ACTIVE_JOBS:
        raise JobQueueFullError(f"当前已有 {active_jobs} 个任务等待或运行，请稍后再试。")
    job = Job(id=uuid.uuid4().hex)
    JOBS[job.id] = job
    return job


def get_job_payload(job_id: str) -> dict[str, Any] | None:
    job = JOBS.get(job_id)
    if job is None:
        return None
    payload = asdict(job)
    payload.pop("access_token", None)
    return payload


PUBLIC_SOURCE_QUERY_KEYS = {"v", "list"}
PRIVATE_DETAIL_MARKERS = ("/", "\\", "?", "token", "secret", "key", "authorization", "bearer")


def public_source_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme in {"http", "https"}:
        query = urlencode(
            [
                (key, item_value)
                for key, item_value in parse_qsl(parsed.query, keep_blank_values=True)
                if key in PUBLIC_SOURCE_QUERY_KEYS
            ]
        )
        return urlunparse((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], parsed.path, "", query, ""))
    if parsed.scheme == "file" or Path(value).expanduser().is_absolute():
        return "local://authorized-audio"
    return value


def public_provider_reason(value: str | None) -> str | None:
    if not value:
        return value
    normalized = value.casefold()
    if any(marker in normalized for marker in PRIVATE_DETAIL_MARKERS):
        return "provider 细节已隐藏。"
    return value


def download_result_to_payload(result: DownloadResult) -> dict[str, Any]:
    provider_matches = []
    for item in result.provider_matches:
        safe_item = dict(item)
        safe_item.pop("audio_url", None)
        safe_item["page_url"] = public_source_url(str(safe_item["page_url"])) if safe_item.get("page_url") else None
        safe_item["reason"] = public_provider_reason(safe_item.get("reason"))
        provider_matches.append(safe_item)

    return {
        "title": result.title,
        "artist": result.artist,
        "album": result.album,
        "duration_seconds": result.duration_seconds,
        "source_title": result.source_title,
        "source_url": public_source_url(result.source_url),
        "file_name": result.file_name,
        "download_url": f"/downloads/{result.file_name}",
        "thumbnail_url": result.thumbnail_url,
        "match_score": result.match_score,
        "isrc": result.isrc,
        "metadata_source": result.metadata_source,
        "matched_artist": result.matched_artist,
        "matched_album": result.matched_album,
        "matched_duration_seconds": result.matched_duration_seconds,
        "matched_source": result.matched_source,
        "matched_video_type": result.matched_video_type,
        "cover_embedded": result.cover_embedded,
        "audio_bitrate_kbps": result.audio_bitrate_kbps,
        "audio_sample_rate_hz": result.audio_sample_rate_hz,
        "audio_output_mode": result.audio_output_mode,
        "source_audio_codec": result.source_audio_codec,
        "source_audio_format": result.source_audio_format,
        "source_audio_bitrate_kbps": result.source_audio_bitrate_kbps,
        "source_audio_sample_rate_hz": result.source_audio_sample_rate_hz,
        "isrc_verified": result.isrc_verified,
        "preview_only": result.preview_only,
        "preview_seconds": result.preview_seconds,
        "provider_matches": tuple(provider_matches),
    }


async def run_download_worker(
    metadata: TrackMetadata,
    output_dir: Path,
    search_query: str | None,
    job_id: str,
    timeout_seconds: int = DOWNLOAD_JOB_TIMEOUT_SECONDS,
    audio_bitrate_kbps: int = AUTO_AUDIO_OPTION,
    audio_sample_rate_hz: int = AUTO_AUDIO_OPTION,
) -> dict[str, Any]:
    job = JOBS.get(job_id)
    if job is not None and job.cancel_requested:
        raise DownloadError(public_error_message(ErrorCode.CANCELLED), code=ErrorCode.CANCELLED)
    request = json.dumps(
        {
            "metadata": asdict(metadata),
            "output_dir": str(output_dir),
            "search_query": search_query,
            "job_id": job_id,
            "audio_bitrate_kbps": audio_bitrate_kbps,
            "audio_sample_rate_hz": audio_sample_rate_hz,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "backend.worker",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parent.parent),
        env=environment,
        start_new_session=os.name != "nt",
    )
    ACTIVE_WORKERS[job_id] = process
    if job is not None and job.cancel_requested:
        await terminate_worker_process(process)
        ACTIVE_WORKERS.pop(job_id, None)
        cleanup_job_outputs(output_dir, job_id)
        raise DownloadError(public_error_message(ErrorCode.CANCELLED), code=ErrorCode.CANCELLED)

    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(request), timeout=max(timeout_seconds, 1))
    except TimeoutError as exc:
        await terminate_worker_process(process)
        cleanup_job_outputs(output_dir, job_id)
        raise DownloadError(
            f"下载任务超过 {timeout_seconds // 60} 分钟，相关进程已终止。",
            code=ErrorCode.SOURCE_UNAVAILABLE,
            retryable=False,
        ) from exc
    except asyncio.CancelledError:
        await terminate_worker_process(process)
        cleanup_job_outputs(output_dir, job_id)
        raise
    finally:
        if ACTIVE_WORKERS.get(job_id) is process:
            ACTIVE_WORKERS.pop(job_id, None)

    job = JOBS.get(job_id)
    if job is not None and job.cancel_requested:
        cleanup_job_outputs(output_dir, job_id)
        raise DownloadError(public_error_message(ErrorCode.CANCELLED), code=ErrorCode.CANCELLED)

    worker_payload = parse_worker_result(stdout.decode("utf-8", errors="replace"))
    if process.returncode != 0 or not worker_payload.get("ok"):
        detail = str(worker_payload.get("error") or stderr.decode("utf-8", errors="replace").strip())
        raise DownloadError(
            detail or "下载子进程没有返回可用结果。",
            code=worker_payload.get("code"),
            retryable=bool(worker_payload.get("retryable", False)),
        )
    result = worker_payload.get("result")
    if not isinstance(result, dict):
        raise DownloadError("下载子进程返回了无效结果。")
    return result


async def cancel_job(job_id: str, output_dir: Path) -> Job | None:
    job = JOBS.get(job_id)
    if job is None:
        return None
    if job.status in {"done", "error", "cancelled"}:
        return job
    job.cancel_requested = True
    process = ACTIVE_WORKERS.get(job_id)
    if process is not None:
        await terminate_worker_process(process)
        if ACTIVE_WORKERS.get(job_id) is process:
            ACTIVE_WORKERS.pop(job_id, None)
    cleanup_job_outputs(output_dir, job_id)
    job.error = public_error_message(ErrorCode.CANCELLED)
    job.code = ErrorCode.CANCELLED.value
    job.retryable = False
    if job.status != "cancelled":
        job.set_status("cancelled", job.error)
    return job


def parse_worker_result(stdout: str) -> dict[str, Any]:
    for line in reversed(stdout.splitlines()):
        if not line.startswith(WORKER_RESULT_PREFIX):
            continue
        try:
            payload = json.loads(line[len(WORKER_RESULT_PREFIX) :])
        except json.JSONDecodeError:
            return {}
        return payload if isinstance(payload, dict) else {}
    return {}


async def terminate_worker_process(process: asyncio.subprocess.Process) -> None:
    # The session leader can exit before ffmpeg/yt-dlp descendants do.
    # On POSIX, terminate the whole group even when the leader has exited.
    if os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            await process.wait()
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + WORKER_STOP_GRACE_SECONDS
        while True:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                # macOS can briefly report EPERM while the last group member exits.
                if sys.platform != "darwin" or loop.time() >= deadline:
                    raise
            else:
                if loop.time() >= deadline:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    break
            await asyncio.sleep(0.05)
        await process.wait()
        return

    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return

    try:
        await asyncio.wait_for(process.wait(), timeout=WORKER_STOP_GRACE_SECONDS)
        return
    except TimeoutError:
        pass

    try:
        process.kill()
    except ProcessLookupError:
        return
    await process.wait()


def cleanup_job_outputs(output_dir: Path, job_id: str) -> None:
    job_tag = output_job_tag(job_id)
    if not job_tag or not output_dir.exists():
        return
    for path in output_dir.iterdir():
        if not path.is_file() or f"-{job_tag}." not in path.name:
            continue
        try:
            path.unlink()
        except OSError:
            continue


def cleanup_expired_artifacts(download_dir: Path, now: float | None = None) -> None:
    global LAST_CLEANUP_AT
    current = now or time.time()
    if current - LAST_CLEANUP_AT < CLEANUP_INTERVAL_SECONDS:
        return
    LAST_CLEANUP_AT = current

    expired_job_ids = [
        job_id
        for job_id, job in JOBS.items()
        if job.status in {"done", "error", "cancelled"} and current - job.updated_at > JOB_RETENTION_SECONDS
    ]
    for job_id in expired_job_ids:
        JOBS.pop(job_id, None)

    if not download_dir.exists():
        return
    for path in download_dir.iterdir():
        if not path.is_file() or path.name == ".DS_Store":
            continue
        if path.suffix.lower() not in {".mp3", ".m4a", ".webm", ".part", ".tmp"}:
            continue
        try:
            if current - path.stat().st_mtime > DOWNLOAD_RETENTION_SECONDS:
                path.unlink()
        except OSError:
            continue
