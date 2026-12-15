import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import httpx

from backend.download import audio_source, download_mp3_from_url, original_file
from backend.downloader import fetch_spotify_direct_metadata
from backend.errors import ErrorCode, classify_error_message, public_error_message
from backend.jobs import ACTIVE_WORKERS, JOBS, Job, JobQueueFullError, cancel_job
from backend.main import app
from backend.models import DownloadError, TrackMetadata
from backend.services.audio_validation import probe_downloaded_audio
from backend.services.job_runner import _run_with_retries, run_download_job
from backend.storage.identity_cache import TrackIdentityCache


class DownloadReliabilityTests(unittest.TestCase):
    def test_optional_source_cannot_start_after_the_remaining_download_budget_expires(self) -> None:
        with TemporaryDirectory() as temp_dir, patch("backend.download.YoutubeDL") as ydl:
            with self.assertRaises(DownloadError) as failure:
                with audio_source("https://example.org/music", Path(temp_dir), "test", deadline=time.monotonic() - 1):
                    self.fail("an expired search cannot start another download")
            ydl.assert_not_called()
            self.assertEqual(failure.exception.code, ErrorCode.SOURCE_UNAVAILABLE)
            self.assertFalse(list(Path(temp_dir).iterdir()))

    def test_missing_output_does_not_select_another_job_with_the_same_prefix(self) -> None:
        with TemporaryDirectory() as temp_dir, patch("backend.download.YoutubeDL") as ydl:
            root = Path(temp_dir)
            other = root / "Artist - Track-transfer2.mp3"
            other.write_bytes(b"other job")
            ydl.return_value.__enter__.return_value.extract_info.return_value = {"title": "Track"}
            with self.assertRaisesRegex(DownloadError, "没有找到唯一的音频文件"):
                download_mp3_from_url(
                    "https://example.com/track", output_dir=root, base_name="Artist - Track-transfer",
                    display_title="Track", artist="Artist", album=None, duration_seconds=8,
                    thumbnail_url=None, isrc=None, metadata_source="local_test", match_score=None,
                )
            self.assertEqual(other.read_bytes(), b"other job")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are required")
    def test_http_download_preserves_output_path_and_applies_sample_rate(self) -> None:
        class QuietHandler(SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8_000)
                audio.writeframes(b"\x00\x00" * 8_000)

            output_dir = root / "output-%(id)s"
            output_dir.mkdir()
            title = "100%% Pure"
            base_name = f"Exact Artist - {title}-job123"
            with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=root)) as server:
                thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
                thread.start()
                try:
                    result = download_mp3_from_url(
                        f"http://127.0.0.1:{server.server_port}/source.wav",
                        output_dir=output_dir,
                        base_name=base_name,
                        display_title=title,
                        artist="Exact Artist",
                        album="Local Test",
                        duration_seconds=1,
                        thumbnail_url=None,
                        isrc=None,
                        metadata_source="local_test",
                        match_score=None,
                        audio_bitrate_kbps=128,
                        audio_sample_rate_hz=48_000,
                    )
                finally:
                    server.shutdown()
                    thread.join()

            output = output_dir / f"{base_name}.mp3"
            self.assertEqual(result.file_path, output)
            self.assertEqual(set(root.iterdir()), {source, output_dir})
            self.assertEqual(list(output_dir.iterdir()), [output])
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries",
                    "stream=codec_name,sample_rate,bit_rate,channels,duration:format_tags=title,artist,album",
                    "-of", "json", str(output),
                ],
                check=True, capture_output=True, text=True, timeout=30,
            )
            info = json.loads(probe.stdout)
            stream, = info["streams"]
            self.assertEqual(stream["codec_name"], "mp3")
            self.assertEqual(int(stream["sample_rate"]), 48_000)
            self.assertEqual(int(stream["bit_rate"]), 128_000)
            self.assertEqual(stream["channels"], 1)
            self.assertAlmostEqual(float(stream["duration"]), 1, delta=0.1)
            self.assertEqual(info["format"]["tags"], {"title": title, "artist": "Exact Artist", "album": "Local Test"})
            subprocess.run(
                ["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
                check=True, capture_output=True, timeout=30,
            )


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe are required")
class InterruptedTransferTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.output = root / "downloads"
        self.output.mkdir()
        self.other = self.output / "Artist - Track-transfer2.mp3"
        self.other.write_bytes(b"other job")
        self.job = Job(id="transfer")
        self.enterContext(patch.dict(JOBS, {self.job.id: self.job}))
        self.hold_open = False
        self.recover = False
        self.resume_requests = 0
        self.direct_requests = 0
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(44_100)
            audio.writeframes(b"\x00\x00" * 44_100 * 8)
        self.wav = buffer.getvalue()
        server = await asyncio.start_server(self.serve_audio, "127.0.0.1", 0)
        await self.enterAsyncContext(server)
        port = server.sockets[0].getsockname()[1]
        self.audio_url = f"http://127.0.0.1:{port}/test.wav"
        track = {"title": "Track", "artist": "Artist", "duration_seconds": 8}
        manifest = root / "providers.json"
        manifest.write_text(json.dumps([{
            **track, "download_authorized": True, "audio_url": self.audio_url,
        }]), encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST": str(manifest)}))
        self.url = "https://open.spotify.com/track/test"
        self.cache = TrackIdentityCache(root / "cache.sqlite3")
        self.cache.put(self.url, TrackMetadata(
            **track, album=None, isrc=None, thumbnail_url=None, spotify_url=self.url, metadata_source="spotify",
        ))

    async def serve_audio(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            # Truncate the initial transfer and yt-dlp's Range retry. Only the next worker gets a full WAV.
            complete = self.recover and self.resume_requests > 0
            if b"SPtoMP3/1.0" in headers:
                self.direct_requests += 1
                complete = self.recover and self.direct_requests == 2
            if b"\r\nrange: bytes=" in headers.lower():
                self.resume_requests += 1
            writer.write(b"HTTP/1.0 200 OK\r\nContent-Type: audio/wav\r\n")
            writer.write(f"Content-Length: {len(self.wav)}\r\n\r\n".encode())
            writer.write(self.wav if complete else self.wav[:512 * 1024])
            await writer.drain()
            if self.hold_open:
                await reader.read()
        except ConnectionError:
            # The metadata probes and cancelled worker can close their sockets early.
            pass
        finally:
            writer.close()

    async def run_transfer(self, native: bool = False) -> None:
        bitrate, rate = (0, 0) if native else (128, 44_100)
        await asyncio.wait_for(
            run_download_job(self.job.id, self.url, None, bitrate, rate, self.output, self.cache,
                             quality_mode="auto" if native else "standard"), 30,
        )
        self.assertNotIn(self.job.id, ACTIVE_WORKERS)
        self.assertEqual(self.other.read_bytes(), b"other job")

    async def test_disconnect_then_new_worker_succeeds(self) -> None:
        self.recover = True
        await self.run_transfer()
        self.assertEqual(self.resume_requests, 1)
        self.assertEqual(self.job.status, "done")
        self.assertTrue(any("2 / 3" in step for step in self.job.history))
        output = self.output / self.job.result["file_name"]
        self.assertEqual(set(self.output.iterdir()), {self.other, output})
        profile = probe_downloaded_audio(output)
        self.assertEqual(profile["codec"], "mp3")
        self.assertEqual(profile["duration_seconds"], 8)

    async def test_repeated_disconnects_leave_no_partial_files(self) -> None:
        await self.run_transfer()
        self.assertEqual(self.resume_requests, 3)
        self.assertEqual(self.job.status, "error")
        self.assertEqual(self.job.code, ErrorCode.SOURCE_UNAVAILABLE.value)
        self.assertIsNone(self.job.result)
        self.assertEqual(list(self.output.iterdir()), [self.other])

    def read_direct(self) -> bytes:
        with original_file(self.audio_url, self.output, "Artist-Track-transfer", deadline=time.monotonic() + 15) as path:
            return path.read_bytes()

    async def test_interrupted_original_restarts_without_appending_partial_audio(self) -> None:
        self.recover = True
        self.assertEqual(await asyncio.to_thread(self.read_direct), self.wav)
        self.assertEqual(self.direct_requests, 2)
        self.assertEqual(list(self.output.iterdir()), [self.other])

    async def test_repeatedly_interrupted_original_stops_and_cleans_up(self) -> None:
        with self.assertRaises(DownloadError) as error:
            await asyncio.to_thread(self.read_direct)
        self.assertEqual(self.direct_requests, 2)
        self.assertEqual(error.exception.code, ErrorCode.SOURCE_UNAVAILABLE)
        self.assertTrue(error.exception.retryable)
        self.assertEqual(list(self.output.iterdir()), [self.other])

    async def test_cancel_while_bytes_are_on_disk(self) -> None:
        await self.cancel_partial_transfer(native=False, pattern="*.part")

    async def test_cancel_during_native_http_transfer_leaves_other_jobs_untouched(self) -> None:
        await self.cancel_partial_transfer(native=True, pattern=".source-*.audio")

    async def cancel_partial_transfer(self, native: bool, pattern: str) -> None:
        self.hold_open = True
        transfer = asyncio.create_task(self.run_transfer(native=native))
        try:
            async with asyncio.timeout(15):
                while not any(p.stat().st_size for p in self.output.glob(pattern)):
                    if transfer.done():
                        await transfer
                        self.fail("Transfer ended before writing a partial file")
                    await asyncio.sleep(0.02)
            worker = ACTIVE_WORKERS[self.job.id]
            await cancel_job(self.job.id, self.output)
            await transfer
            self.assertIsNotNone(worker.returncode)
            self.assertEqual(self.job.status, "cancelled")
            self.assertIsNone(self.job.result)
            self.assertEqual(list(self.output.iterdir()), [self.other])
        finally:
            if not transfer.done():
                transfer.cancel()
                await asyncio.gather(transfer, return_exceptions=True)


class ErrorClassificationTests(unittest.TestCase):
    def test_required_error_codes_are_stable(self) -> None:
        required = {
            "INVALID_URL",
            "METADATA_FAILED",
            "NO_MATCH",
            "SOURCE_UNAVAILABLE",
            "CONVERSION_FAILED",
            "QUEUE_FULL",
            "RATE_LIMITED",
            "CANCELLED",
            "INTERNAL_ERROR",
        }
        self.assertTrue(required.issubset({code.value for code in ErrorCode}))

    def test_common_download_failures_are_classified(self) -> None:
        cases = {
            "请输入一个音乐平台的 http(s) 歌曲链接。": (ErrorCode.INVALID_URL, False),
            "无法从 Spotify 原链接读取歌曲信息。": (ErrorCode.METADATA_FAILED, False),
            "无法从这个音乐平台链接读取足够可靠的歌曲身份信息。": (
                ErrorCode.METADATA_FAILED,
                False,
            ),
            "没有候选通过严格匹配。": (ErrorCode.NO_MATCH, False),
            "搜索失败：connection timeout": (ErrorCode.SOURCE_UNAVAILABLE, True),
            "ffmpeg 转换失败：private/path": (ErrorCode.CONVERSION_FAILED, False),
            "任务已取消。": (ErrorCode.CANCELLED, False),
            "unexpected secret response": (ErrorCode.INTERNAL_ERROR, False),
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                self.assertEqual(classify_error_message(message), expected)

    def test_public_messages_do_not_include_internal_details(self) -> None:
        secret = "/Users/private/token=abc123"
        error = DownloadError(f"ffmpeg 转换失败：{secret}")
        self.assertNotIn(secret, public_error_message(error.code))

    def test_unknown_error_code_falls_back_to_internal_error(self) -> None:
        error = DownloadError("unexpected worker payload", code="NOT_A_REAL_CODE")

        self.assertEqual(error.code, ErrorCode.INTERNAL_ERROR)
        self.assertFalse(error.retryable)


class RetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_filesystem_error_is_not_retried(self) -> None:
        operation = AsyncMock(side_effect=PermissionError("private path"))
        with self.assertRaises(PermissionError):
            await _run_with_retries(Job(id="disk-error"), "downloading", operation)
        self.assertEqual(operation.await_count, 1)

    async def test_cancelled_operation_cannot_return_a_result(self) -> None:
        job = Job(id="late-result")

        async def operation() -> str:
            job.cancel_requested = True
            return "late result"

        with self.assertRaises(DownloadError) as raised:
            await _run_with_retries(job, "metadata", operation)
        self.assertEqual(raised.exception.code, ErrorCode.CANCELLED)

    async def test_cancelled_connection_failure_does_not_schedule_retry(self) -> None:
        job = Job(id="late-error")

        async def operation() -> None:
            job.cancel_requested = True
            raise ConnectionError("connection closed")

        with self.assertRaises(DownloadError) as raised:
            await _run_with_retries(job, "metadata", operation)
        self.assertEqual(raised.exception.code, ErrorCode.CANCELLED)
        self.assertEqual(job.history, [])

    async def test_spotify_connection_error_is_marked_retryable(self) -> None:
        request = httpx.Request("GET", "https://open.spotify.com/api/token")
        with patch(
            "backend.downloader.request_spotify_anonymous_token",
            new=AsyncMock(side_effect=httpx.ConnectError("private network detail", request=request)),
        ):
            with self.assertRaises(DownloadError) as raised:
                await fetch_spotify_direct_metadata(
                    "https://open.spotify.com/track/1234567890123456789012"
                )
        self.assertEqual(raised.exception.code, ErrorCode.METADATA_FAILED)
        self.assertTrue(raised.exception.retryable)
        self.assertNotIn("private network detail", str(raised.exception))

    async def test_retryable_error_is_attempted_three_times(self) -> None:
        job = Job(id="retry-job")
        attempts = 0
        cleanup_calls = 0

        async def operation() -> str:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise DownloadError(
                    "temporary upstream timeout",
                    code=ErrorCode.SOURCE_UNAVAILABLE,
                    retryable=True,
                )
            return "done"

        def cleanup() -> None:
            nonlocal cleanup_calls
            cleanup_calls += 1

        with patch("backend.services.job_runner.asyncio.sleep", new=AsyncMock()) as sleep:
            result = await _run_with_retries(job, "downloading", operation, cleanup_before_retry=cleanup)

        self.assertEqual(result, "done")
        self.assertEqual(attempts, 3)
        self.assertEqual(cleanup_calls, 2)
        self.assertEqual(sleep.await_count, 2)
        self.assertEqual(len([item for item in job.history if "次尝试" in item]), 2)

    async def test_non_retryable_error_is_not_repeated(self) -> None:
        job = Job(id="no-retry-job")
        operation = AsyncMock(
            side_effect=DownloadError("没有候选通过严格匹配。", code=ErrorCode.NO_MATCH)
        )
        with self.assertRaises(DownloadError):
            await _run_with_retries(job, "downloading", operation)
        self.assertEqual(operation.await_count, 1)
        self.assertEqual(job.history, [])

    async def test_retryable_error_stops_after_three_attempts(self) -> None:
        job = Job(id="exhausted-retry-job")
        operation = AsyncMock(
            side_effect=DownloadError(
                "temporary upstream timeout",
                code=ErrorCode.SOURCE_UNAVAILABLE,
                retryable=True,
            )
        )
        with (
            patch("backend.services.job_runner.asyncio.sleep", new=AsyncMock()) as sleep,
            self.assertRaises(DownloadError) as raised,
        ):
            await _run_with_retries(job, "downloading", operation)
        self.assertEqual(operation.await_count, 3)
        self.assertEqual(sleep.await_count, 2)
        self.assertEqual(raised.exception.code, ErrorCode.SOURCE_UNAVAILABLE)
        self.assertTrue(raised.exception.retryable)

    async def test_final_job_error_is_safe_and_structured(self) -> None:
        job = Job(id="safe-error-job")
        JOBS[job.id] = job
        secret = "/Users/private/provider-response?token=abc"
        try:
            with (
                TemporaryDirectory() as temp_dir,
                patch(
                    "backend.services.job_runner.fetch_track_metadata",
                    new=AsyncMock(
                        side_effect=DownloadError(
                            f"unexpected {secret}", code=ErrorCode.INTERNAL_ERROR, retryable=False
                        )
                    ),
                ),
            ):
                cache = MagicMock()
                cache.get.return_value = None
                await run_download_job(
                    job.id,
                    "https://example.com/song",
                    None,
                    -1,
                    -1,
                    Path(temp_dir),
                    identity_cache=cache,
                )
            self.assertEqual(job.status, "error")
            self.assertEqual(job.code, ErrorCode.INTERNAL_ERROR.value)
            self.assertFalse(job.retryable)
            self.assertNotIn(secret, job.error or "")
            self.assertEqual(job.message, public_error_message(ErrorCode.INTERNAL_ERROR))
        finally:
            JOBS.pop(job.id, None)

    async def test_final_download_failure_cleans_only_its_outputs(self) -> None:
        job = Job(id="failedjob")
        JOBS[job.id] = job
        cache = MagicMock()
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            own = root / "song-failedjob.part"
            other = root / "song-otherjob.mp3"
            other.write_bytes(b"complete")

            async def fail_download(*args, **kwargs):
                own.write_bytes(b"partial")
                raise DownloadError("conversion failed", code=ErrorCode.CONVERSION_FAILED)

            try:
                with patch("backend.services.job_runner.run_download_worker", side_effect=fail_download):
                    await run_download_job(job.id, "https://example.com/song", None, 0, 0, root, cache)
                self.assertEqual(job.status, "error")
                self.assertFalse(own.exists())
                self.assertTrue(other.exists())
                self.assertIsNone(job.result)
            finally:
                JOBS.pop(job.id, None)


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_late_metadata_does_not_restart_cancelled_job(self) -> None:
        job = Job(id="late-metadata")
        JOBS[job.id] = job
        entered = asyncio.Event()
        released = asyncio.Event()

        async def fetch(*args):
            entered.set()
            await released.wait()
            return MagicMock()

        cache = MagicMock()
        cache.get.return_value = None
        with (
            TemporaryDirectory() as temp_dir,
            patch("backend.services.job_runner.fetch_track_metadata", side_effect=fetch),
            patch("backend.services.job_runner.run_download_worker", new=AsyncMock()) as worker,
        ):
            runner = asyncio.create_task(run_download_job(
                job.id, "https://example.com/track", None, 0, 0, Path(temp_dir), cache,
            ))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await cancel_job(job.id, Path(temp_dir))
                cancelled_history = list(job.history)
                released.set()
                await asyncio.wait_for(runner, 2)
                self.assertEqual(job.status, "cancelled")
                self.assertEqual(job.history, cancelled_history)
                worker.assert_not_awaited()
                cache.put.assert_not_called()
            finally:
                released.set()
                if not runner.done():
                    runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)

    async def asyncSetUp(self) -> None:
        self.previous_jobs = dict(JOBS)
        JOBS.clear()

    async def asyncTearDown(self) -> None:
        for process in list(ACTIVE_WORKERS.values()):
            if process.returncode is None:
                process.kill()
                await process.wait()
        ACTIVE_WORKERS.clear()
        JOBS.clear()
        JOBS.update(self.previous_jobs)

    async def test_cancel_stops_process_and_cleans_only_its_outputs(self) -> None:
        with TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            job = Job(id="abc123job")
            JOBS[job.id] = job
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                "import time; time.sleep(60)",
                start_new_session=True,
            )
            ACTIVE_WORKERS[job.id] = process
            other_process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "import time; time.sleep(60)",
                start_new_session=True,
            )
            ACTIVE_WORKERS["otherjob999"] = other_process
            own_files = [
                output_dir / "song-abc123job.part",
                output_dir / "song-abc123job.tmp",
                output_dir / "song-abc123job.cover.jpg",
                output_dir / "song-abc123job.tags.txt",
            ]
            other_file = output_dir / "other-otherjob999.mp3"
            for path in [*own_files, other_file]:
                path.write_bytes(b"test")

            cancelled = await cancel_job(job.id, output_dir)

            self.assertIs(cancelled, job)
            self.assertEqual(job.status, "cancelled")
            self.assertEqual(job.code, ErrorCode.CANCELLED.value)
            self.assertIsNotNone(process.returncode)
            self.assertNotIn(job.id, ACTIVE_WORKERS)
            self.assertIsNone(other_process.returncode)
            self.assertIs(ACTIVE_WORKERS["otherjob999"], other_process)
            self.assertTrue(all(not path.exists() for path in own_files))
            self.assertTrue(other_file.exists())


class CancellationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        self.previous_jobs = dict(JOBS)
        JOBS.clear()

    def tearDown(self) -> None:
        JOBS.clear()
        JOBS.update(self.previous_jobs)

    def test_shared_mode_requires_job_token_to_cancel(self) -> None:
        job = Job(id="protected-job")
        JOBS[job.id] = job
        environment = {"DLDL_MODE": "shared", "DLDL_INVITE_CODE": "friend-code"}
        with patch.dict("os.environ", environment, clear=False):
            denied = self.client.post(f"/api/jobs/{job.id}/cancel").json()
            allowed = self.client.post(
                f"/api/jobs/{job.id}/cancel",
                headers={"X-DLDL-Job-Token": job.access_token},
            ).json()
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["code"], ErrorCode.ACCESS_DENIED.value)
        self.assertTrue(allowed["ok"])
        self.assertEqual(allowed["job"]["status"], "cancelled")

    def test_personal_mode_can_cancel_without_token(self) -> None:
        job = Job(id="personal-job")
        JOBS[job.id] = job
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False):
            response = self.client.post(f"/api/jobs/{job.id}/cancel").json()
        self.assertTrue(response["ok"])
        self.assertEqual(response["job"]["code"], ErrorCode.CANCELLED.value)

    def test_framework_validation_errors_use_structured_payload(self) -> None:
        response = self.client.post("/api/prepare", json={"track_url": "x" * 2049})
        payload = response.json()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(payload["code"], ErrorCode.INVALID_REQUEST.value)
        self.assertFalse(payload["retryable"])
        self.assertNotIn("input", payload)

    def test_missing_download_uses_structured_payload(self) -> None:
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False):
            response = self.client.get("/downloads/not-present.mp3")
        payload = response.json()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(payload["code"], ErrorCode.JOB_NOT_FOUND.value)
        self.assertFalse(payload["retryable"])

    def test_prepare_returns_stable_invalid_url_code(self) -> None:
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False):
            payload = self.client.post("/api/prepare", json={"track_url": "not-a-url"}).json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], ErrorCode.INVALID_URL.value)
        self.assertFalse(payload["retryable"])

    def test_prepare_returns_retryable_queue_full_code(self) -> None:
        with (
            patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False),
            patch("backend.api.routes.create_job", side_effect=JobQueueFullError("private queue details")),
        ):
            payload = self.client.post(
                "/api/prepare",
                json={"track_url": "https://open.spotify.com/track/1234567890123456789012"},
            ).json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], ErrorCode.QUEUE_FULL.value)
        self.assertTrue(payload["retryable"])
        self.assertNotIn("private queue details", payload["error"])

    def test_prepare_returns_retryable_rate_limit_code(self) -> None:
        environment = {"DLDL_MODE": "shared", "DLDL_INVITE_CODE": "friend-code"}
        with (
            patch.dict("os.environ", environment, clear=False),
            patch("backend.api.routes.SUBMISSION_LIMITER.allow", return_value=(False, "稍后再试")),
        ):
            payload = self.client.post(
                "/api/prepare",
                headers={"X-DLDL-Invite": "friend-code"},
                json={"track_url": "https://open.spotify.com/track/1234567890123456789012"},
            ).json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], ErrorCode.RATE_LIMITED.value)
        self.assertTrue(payload["retryable"])


if __name__ == "__main__":
    unittest.main()
