"""Local-only UI state preview server.

Run with:
    uvicorn tools.preview_frontend:app --port 8001

This server never calls music platforms or downloads audio. It exists so the
frontend's queued, metadata, downloading, and completed states can be reviewed
deterministically in a browser. Real music links are rejected so this preview
cannot be mistaken for the production downloader.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel


ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "frontend"

app = FastAPI(title="SPtoMP3 UI Preview")
PREVIEW_JOBS: dict[str, dict[str, Any]] = {}


class PreviewRequest(BaseModel):
    track_url: str | None = None
    search_query: str | None = None


@app.post("/api/prepare")
async def prepare_preview(payload: PreviewRequest) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    track_url = payload.track_url or ""
    if "preview" not in track_url:
        return {
            "ok": False,
            "error": (
                "当前运行的是界面预览服务器，不会下载真实音频。"
                "请改为启动 uvicorn backend.main:app --host 127.0.0.1 --port 8001。"
            ),
        }
    if "preview-error" in track_url:
        mode = "error"
    elif "preview-flaky" in track_url:
        mode = "flaky"
    elif "preview-dead" in track_url:
        mode = "dead"
    elif "preview-no-cover" in track_url:
        mode = "no_cover"
    else:
        mode = "success"
    PREVIEW_JOBS[job_id] = {
        "polls": 0,
        "track_url": payload.track_url,
        "search_query": payload.search_query,
        "mode": mode,
    }
    return {"ok": True, "job_id": job_id}


@app.get("/api/jobs/{job_id}")
async def get_preview_job(job_id: str) -> dict[str, Any]:
    preview = PREVIEW_JOBS.get(job_id)
    if preview is None:
        return {"ok": False, "error": "没有找到这个预览任务。"}

    preview["polls"] += 1
    polls = preview["polls"]
    if polls == 1:
        return {
            "ok": True,
            "job": {
                "status": "metadata",
                "message": "已识别：Plastic Love — 竹内まりや",
                "history": ["等待可用下载任务槽", "正在读取原始音乐链接里的歌曲信息", "已识别：Plastic Love — 竹内まりや"],
            },
        }
    if preview["mode"] == "dead" and polls >= 2:
        return {"ok": False, "error": "preview connection unavailable"}

    if preview["mode"] == "flaky" and polls in {2, 3}:
        return {"ok": False, "error": "preview connection interrupted"}

    if polls == 2 or (preview["mode"] == "flaky" and polls == 4):
        if preview["mode"] == "error":
            return {
                "ok": True,
                "job": {
                    "status": "error",
                    "message": (
                        "没有找到能严格确认的同一首歌。\n"
                        "正式音源 provider: 没有配置已授权的完整音频 provider。\n"
                        "YouTube Music 搜索: 没有候选通过严格匹配。\n"
                        "spotDL-like YouTube Music: 没有候选通过模糊匹配。"
                    ),
                    "history": [
                        "等待可用下载任务槽",
                        "已识别：Preview Error Track",
                        "没有找到能严格确认的同一首歌。完整候选诊断已记录。",
                    ],
                },
            }
        return {
            "ok": True,
            "job": {
                "status": "downloading",
                "message": "已找到高可信音源，正在生成 MP3",
                "history": [
                    "等待可用下载任务槽",
                    "已识别：Plastic Love — 竹内まりや",
                    "正在跨多个来源严格匹配同一首歌并下载",
                    "已找到高可信音源，正在生成 MP3",
                ],
            },
        }

    return {
        "ok": True,
        "job": {
            "status": "done",
            "message": "MP3 已准备好",
            "history": [
                "等待可用下载任务槽",
                "已识别：Plastic Love — 竹内まりや",
                "已找到高可信音源，正在生成 MP3",
                "MP3 已准备好",
            ],
            "result": {
                "title": "Plastic Love",
                "artist": "竹内まりや",
                "album": "VARIETY",
                "duration_seconds": 293,
                "source_title": "Plastic Love",
                "source_url": "https://music.youtube.com/",
                "file_name": "竹内まりや-Plastic-Love-preview.mp3",
                "download_url": "/preview/sample.mp3",
                "thumbnail_url": None if preview["mode"] == "no_cover" else "/preview/cover.svg",
                "match_score": 987,
                "isrc": "JPWP08420180",
                "metadata_source": "spotify",
                "matched_artist": "Mariya Takeuchi",
                "matched_album": "VARIETY",
                "matched_duration_seconds": 293,
                "matched_source": "songlink_youtube_music",
                "matched_video_type": "MUSIC_VIDEO_TYPE_ATV",
                "cover_embedded": True,
                "isrc_verified": True,
                "preview_only": False,
                "preview_seconds": None,
                "provider_matches": [],
            },
        },
    }


@app.get("/preview/cover.svg")
async def preview_cover() -> Response:
    artwork = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">
      <rect width="600" height="600" fill="#171713"/>
      <circle cx="405" cy="305" r="230" fill="#e6532f"/>
      <circle cx="405" cy="305" r="150" fill="#f1ecdc"/>
      <circle cx="405" cy="305" r="28" fill="#171713"/>
      <path d="M64 66h22v468H64z" fill="#f1ecdc"/>
      <text x="112" y="140" fill="#f1ecdc" font-family="sans-serif" font-size="54" font-weight="800">PLASTIC</text>
      <text x="112" y="198" fill="#f1ecdc" font-family="sans-serif" font-size="54" font-weight="800">LOVE</text>
    </svg>"""
    return Response(content=artwork, media_type="image/svg+xml")


@app.get("/preview/sample.mp3")
async def preview_download() -> Response:
    return Response(
        content=b"UI preview only - no audio data",
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="ui-preview-not-audio.txt"'},
    )


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
