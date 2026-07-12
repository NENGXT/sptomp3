from __future__ import annotations

from pathlib import Path

from ..downloader import DownloadError, fetch_track_metadata
from ..jobs import JOBS, JOB_SEMAPHORE, cleanup_expired_artifacts, run_download_worker
from ..storage.identity_cache import TrackIdentityCache


async def run_download_job(
    job_id: str,
    track_url: str,
    search_query: str | None,
    audio_bitrate_kbps: int,
    audio_sample_rate_hz: int,
    download_dir: Path,
    identity_cache: TrackIdentityCache | None = None,
) -> None:
    job = JOBS[job_id]
    cache = identity_cache or TrackIdentityCache()
    try:
        job.set_status("queued", "等待可用下载任务槽")
        async with JOB_SEMAPHORE:
            job.set_status("metadata", "正在读取原始音乐链接里的歌曲信息")
            metadata = cache.get(track_url)
            if metadata is None:
                metadata = await fetch_track_metadata(track_url)
                cache.put(track_url, metadata)
                cache_note = "并已保存歌曲身份缓存"
            else:
                cache_note = "（来自本地身份缓存）"
            artist_note = f" - {metadata.artist}" if metadata.artist else ""
            job.set_status("metadata", f"已识别：{metadata.title}{artist_note}{cache_note}")

            job.set_status("downloading", "正在跨多个来源严格匹配同一首歌并下载")
            job.result = await run_download_worker(
                metadata,
                download_dir,
                search_query,
                job.id,
                audio_bitrate_kbps=audio_bitrate_kbps,
                audio_sample_rate_hz=audio_sample_rate_hz,
            )
            job.set_status("done", "MP3 已准备好")
    except DownloadError as exc:
        job.error = str(exc)
        job.set_status("error", str(exc))
    except Exception as exc:
        job.error = f"未知错误：{exc}"
        job.set_status("error", job.error)
    finally:
        cleanup_expired_artifacts(download_dir)
