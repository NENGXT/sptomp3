from __future__ import annotations

import hmac
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..access import SUBMISSION_LIMITER, app_mode, client_key, invite_is_configured, invite_is_valid
from ..download import AUTO_AUDIO_OPTION, normalize_audio_output_options
from ..downloader import DownloadError, validate_music_track_url
from ..jobs import JOBS, JobQueueFullError, cleanup_expired_artifacts, create_job, get_job_payload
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
        return {"ok": False, "error": "邀请口令不正确。"}
    return {"ok": True}


@router.post("/api/prepare")
async def prepare_mp3(
    payload: PrepareRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    x_dldl_invite: str | None = Header(default=None),
) -> dict:
    if not invite_is_valid(x_dldl_invite):
        return {"ok": False, "error": "需要正确的朋友测试邀请口令。"}
    cleanup_expired_artifacts(DOWNLOAD_DIR)
    try:
        track_url = validate_music_track_url(payload.track_url or payload.spotify_url or "")
        audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
            payload.audio_bitrate_kbps,
            payload.audio_sample_rate_hz,
        )
    except DownloadError as exc:
        return {"ok": False, "error": str(exc)}

    if app_mode() == "shared":
        allowed, error = SUBMISSION_LIMITER.allow(client_key(request))
        if not allowed:
            return {"ok": False, "error": error}

    try:
        job = create_job()
    except JobQueueFullError as exc:
        return {"ok": False, "error": str(exc)}
    background_tasks.add_task(
        run_download_job,
        job.id,
        track_url,
        payload.search_query,
        audio_bitrate_kbps,
        audio_sample_rate_hz,
        DOWNLOAD_DIR,
    )
    return {"ok": True, "job_id": job.id, "job_token": job.access_token}


@router.get("/api/jobs/{job_id}")
async def get_job(job_id: str, x_dldl_job_token: str | None = Header(default=None)) -> dict:
    raw_job = JOBS.get(job_id)
    if raw_job is None or (
        app_mode() == "shared" and not hmac.compare_digest(raw_job.access_token, x_dldl_job_token or "")
    ):
        return {"ok": False, "error": "没有找到这个任务，或者任务访问令牌不正确。"}
    job = get_job_payload(job_id)
    if app_mode() == "shared" and job and isinstance(job.get("result"), dict):
        result = dict(job["result"])
        result["download_method"] = "POST"
        job["result"] = result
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
            or not hmac.compare_digest(job.access_token, payload.job_token)
            or expected_file != target.name
        ):
            raise HTTPException(status_code=404, detail="没有找到这个下载文件。")
    return _file_response(file_name)


def _file_response(file_name: str) -> FileResponse:
    target = DOWNLOAD_DIR / Path(file_name).name
    if target.suffix.lower() != ".mp3" or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="没有找到这个 MP3 文件。")
    return FileResponse(target, media_type="audio/mpeg", filename=target.name)
