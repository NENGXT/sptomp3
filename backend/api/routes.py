from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..access import SUBMISSION_LIMITER, app_mode, client_key, invite_is_configured, invite_is_valid, token_matches
from ..download import AUDIO_MEDIA_TYPES, AUTO_AUDIO_OPTION, is_generated_audio_file, normalize_audio_output_options
from ..downloader import DownloadError, validate_music_track_url, validate_spotify_track_url_or_none
from ..errors import ErrorCode, error_payload
from ..jobs import JOBS, JobQueueFullError, cancel_job, cleanup_expired_artifacts, create_job, get_job_payload
from ..services.job_runner import run_download_job


router = APIRouter()
ROOT_DIR = Path(__file__).resolve().parents[2]
DOWNLOAD_DIR = ROOT_DIR / "downloads"


class PrepareRequest(BaseModel):
    track_url: str | None = Field(default=None, max_length=2048)
    spotify_url: str | None = Field(default=None, max_length=2048)
    search_query: str | None = Field(default=None, max_length=300)
    audio_bitrate_kbps: int = AUTO_AUDIO_OPTION
    audio_sample_rate_hz: int = AUTO_AUDIO_OPTION
    keep_original: bool = False
    quality_mode: Literal["auto", "strict", "standard"] | None = None


class DownloadRequest(BaseModel):
    job_id: str = Field(max_length=64)
    job_token: str = Field(max_length=128)


@router.get("/api/config")
async def get_config() -> dict:
    mode = app_mode()
    return {
        "ok": True,
        "mode": mode,
        "invite_required": mode == "shared",
        "invite_configured": invite_is_configured() if mode == "shared" else False,
    }


@router.post("/api/access")
async def verify_access(x_dldl_invite: str | None = Header(default=None)) -> dict:
    if not invite_is_valid(x_dldl_invite):
        return error_payload(ErrorCode.ACCESS_DENIED, message="邀请口令不正确。")
    return {"ok": True}


@router.post("/api/prepare")
async def prepare_mp3(
    payload: PrepareRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    x_dldl_invite: str | None = Header(default=None),
) -> dict:
    if not invite_is_valid(x_dldl_invite):
        return error_payload(ErrorCode.ACCESS_DENIED, message="需要正确的朋友测试邀请口令。")
    cleanup_expired_artifacts(DOWNLOAD_DIR)
    try:
        track_url = validate_music_track_url(payload.track_url or payload.spotify_url or "")
    except DownloadError as exc:
        return error_payload(exc.code, retryable=exc.retryable)
    try:
        audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
            payload.audio_bitrate_kbps,
            payload.audio_sample_rate_hz,
        )
    except DownloadError:
        return error_payload(ErrorCode.INVALID_REQUEST)

    quality_mode = payload.quality_mode
    if quality_mode is None:
        automatic = validate_spotify_track_url_or_none(track_url) and not (audio_bitrate_kbps or audio_sample_rate_hz)
        quality_mode = "auto" if automatic else "standard"
    if quality_mode != "standard" and (audio_bitrate_kbps or audio_sample_rate_hz):
        return error_payload(ErrorCode.INVALID_REQUEST)

    if app_mode() == "shared":
        allowed, error = SUBMISSION_LIMITER.allow(client_key(request))
        if not allowed:
            return error_payload(ErrorCode.RATE_LIMITED, message=error, retryable=True)

    try:
        job = create_job()
    except JobQueueFullError:
        return error_payload(ErrorCode.QUEUE_FULL, retryable=True)
    background_tasks.add_task(
        run_download_job,
        job.id,
        track_url,
        payload.search_query,
        audio_bitrate_kbps,
        audio_sample_rate_hz,
        DOWNLOAD_DIR,
        keep_original=payload.keep_original or quality_mode != "standard",
        quality_mode=quality_mode,
    )
    return {"ok": True, "job_id": job.id, "job_token": job.access_token}


@router.get("/api/jobs/{job_id}")
async def get_job(job_id: str, x_dldl_job_token: str | None = Header(default=None)) -> dict:
    raw_job = JOBS.get(job_id)
    if raw_job is None or (
        app_mode() == "shared" and not token_matches(raw_job.access_token, x_dldl_job_token)
    ):
        code = ErrorCode.JOB_NOT_FOUND if raw_job is None else ErrorCode.ACCESS_DENIED
        return error_payload(code)
    return _public_job_response(job_id)


@router.post("/api/jobs/{job_id}/cancel")
async def cancel_download_job(
    job_id: str,
    x_dldl_job_token: str | None = Header(default=None),
) -> dict:
    job = JOBS.get(job_id)
    if job is None:
        return error_payload(ErrorCode.JOB_NOT_FOUND)
    if app_mode() == "shared" and not token_matches(job.access_token, x_dldl_job_token):
        return error_payload(ErrorCode.ACCESS_DENIED)
    await cancel_job(job_id, DOWNLOAD_DIR)
    return _public_job_response(job_id)


def _public_job_response(job_id: str) -> dict:
    job = get_job_payload(job_id)
    if job is None:
        return error_payload(ErrorCode.JOB_NOT_FOUND)
    result = job.get("result")
    if app_mode() == "shared" and isinstance(result, dict):
        job["result"] = {**result, "download_method": "POST"}
    return {"ok": True, "job": job}


@router.get("/downloads/{file_name}")
async def download_file(file_name: str) -> FileResponse:
    if app_mode() == "shared":
        raise HTTPException(status_code=404, detail="朋友测试版需要通过受保护的下载请求获取文件。")
    return _file_response(file_name)


@router.post("/downloads/{file_name}")
async def download_protected_file(file_name: str, payload: DownloadRequest) -> FileResponse:
    target = DOWNLOAD_DIR / Path(file_name).name
    if app_mode() == "shared":
        job = JOBS.get(payload.job_id)
        expected_file = job.result.get("file_name") if job and isinstance(job.result, dict) else None
        if (
            job is None
            or job.status != "done"
            or not token_matches(job.access_token, payload.job_token)
            or expected_file != target.name
        ):
            raise HTTPException(status_code=404, detail="没有找到这个下载文件。")
    return _file_response(file_name)


def _file_response(file_name: str) -> FileResponse:
    target = DOWNLOAD_DIR / Path(file_name).name
    media_type = AUDIO_MEDIA_TYPES.get(target.suffix.lower())
    if (
        not media_type or target.is_symlink() or not target.is_file()
        or target.name.startswith((".source-", ".cover-", ".encode-"))
        or (target.suffix.lower() != ".mp3" and not is_generated_audio_file(target))
    ):
        raise HTTPException(status_code=404, detail="没有找到这个音频文件。")
    return FileResponse(target, media_type=media_type, filename=target.name)
