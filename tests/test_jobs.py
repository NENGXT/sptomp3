import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from backend import jobs
from backend.models import TrackMetadata


class JobTests(unittest.TestCase):
    def setUp(self) -> None:
        self.previous_jobs = dict(jobs.JOBS)
        jobs.JOBS.clear()

    def tearDown(self) -> None:
        jobs.JOBS.clear()
        jobs.JOBS.update(self.previous_jobs)

    def test_queue_limit_rejects_more_active_jobs(self) -> None:
        for index in range(jobs.MAX_ACTIVE_JOBS):
            jobs.JOBS[str(index)] = jobs.Job(id=str(index), status="queued")

        with self.assertRaises(jobs.JobQueueFullError):
            jobs.create_job()

    def test_completed_jobs_do_not_fill_active_queue(self) -> None:
        for index in range(jobs.MAX_ACTIVE_JOBS):
            jobs.JOBS[str(index)] = jobs.Job(id=str(index), status="done")

        created = jobs.create_job()

        self.assertEqual(created.status, "queued")

    def test_cleanup_job_outputs_only_removes_matching_task(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            matching = root / "Artist - Track-abc123.part"
            other = root / "Artist - Track-other456.mp3"
            matching.write_bytes(b"partial")
            other.write_bytes(b"complete")

            jobs.cleanup_job_outputs(root, "abc123")

            self.assertFalse(matching.exists())
            self.assertTrue(other.exists())

    def test_cleanup_does_not_match_a_task_prefix_or_title(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job_id = "abcdef12345600000000000000000000"
            own = root / f"song-{job_id}.part"
            others = [
                root / "song-abcdef12345611111111111111111111.mp3",
                root / f"song-{job_id}-otherjob.mp3",
                root / f"song-{job_id}.remix-{'b' * 32}.flac",
                root / f"song-{job_id}.notes.txt",
                root / f"song-{job_id}.edition-otherjob.mp3",
            ]
            for path in [own, *others]:
                path.write_bytes(b"test")
            jobs.cleanup_job_outputs(root, job_id)
            self.assertFalse(own.exists())
            self.assertTrue(all(path.exists() for path in others))

    def test_expiry_handles_original_formats_and_preserves_unrelated_files(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        tag = "a" * 32
        outputs = [root / f"Song-{tag}.{ext}" for ext in ("webm", "m4a", "opus", "flac", "wav", "ogg", "aiff")]
        outputs.append(root / f".cover-{tag}.{'b' * 32}.jpg")
        originals = [root / "master.flac", root / "private.wav", root / "recording.m4a"]
        for path in outputs + originals:
            path.write_bytes(b"fixture")
            os.utime(path, (1, 1))
        with patch.object(jobs, "LAST_CLEANUP_AT", 0):
            jobs.cleanup_expired_artifacts(root, now=jobs.DOWNLOAD_RETENTION_SECONDS + 2)
        self.assertEqual(set(root.iterdir()), set(originals))


@unittest.skipIf(os.name == "nt", "process-group termination test is POSIX-specific")
class WorkerTerminationTests(unittest.IsolatedAsyncioTestCase):
    async def test_macos_rechecks_transient_permission_error_while_group_exits(self) -> None:
        process = AsyncMock(pid=12345)
        with (
            patch.object(sys, "platform", "darwin"),
            patch("os.killpg", side_effect=[None, PermissionError(), ProcessLookupError()]) as signal_group,
        ):
            await jobs.terminate_worker_process(process)
        self.assertEqual([call.args[1] for call in signal_group.call_args_list], [signal.SIGTERM, 0, 0])
        process.wait.assert_awaited_once()

    async def test_macos_persistent_group_permission_error_is_reported(self) -> None:
        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(jobs, "WORKER_STOP_GRACE_SECONDS", 0.01),
            patch("os.killpg", side_effect=[None, PermissionError(), PermissionError()]) as signal_group,
            self.assertRaises(PermissionError),
        ):
            await jobs.terminate_worker_process(AsyncMock(pid=12345))
        self.assertEqual([call.args[1] for call in signal_group.call_args_list], [signal.SIGTERM, 0, 0])

    async def test_termination_reaps_descendants_after_leader_exits(self) -> None:
        child_code = (
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); time.sleep(60)"
        )
        parent_code = (
            "import subprocess,sys; "
            f"child=subprocess.Popen([sys.executable, '-c', {child_code!r}], "
            "stdout=subprocess.PIPE); child.stdout.readline(); print(child.pid, flush=True)"
        )
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", parent_code,
            stdout=asyncio.subprocess.PIPE, start_new_session=True,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=5)
            child_pid = int(stdout.strip())
            self.assertIsNotNone(process.returncode)
            with patch("backend.jobs.WORKER_STOP_GRACE_SECONDS", 0.1):
                await jobs.terminate_worker_process(process)
            for _ in range(100):
                probe = await asyncio.create_subprocess_exec(
                    "ps", "-o", "stat=", "-p", str(child_pid),
                    stdout=asyncio.subprocess.PIPE,
                )
                state, _ = await probe.communicate()
                if not state.strip() or state.strip().startswith(b"Z"):
                    break
                await asyncio.sleep(0.01)
            else:
                self.fail("worker descendant is still running")
        finally:
            try:
                os.killpg(process.pid, 9)
            except ProcessLookupError:
                pass
            await process.wait()

    async def test_terminate_worker_process_stops_process_group(self) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            start_new_session=True,
        )

        await jobs.terminate_worker_process(process)

        self.assertIsNotNone(process.returncode)


@unittest.skipIf(shutil.which("ffmpeg") is None, "ffmpeg is required for worker integration test")
class WorkerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_worker_converts_local_authorized_audio(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8_000)
                audio.writeframes(b"\x00\x00" * 8_000)

            manifest = root / "providers.json"
            manifest.write_text(
                json.dumps(
                    {
                        "tracks": [
                            {
                                "provider": "local_test",
                                "title": "Small Catalog Test",
                                "artist": "Exact Artist",
                                "duration_seconds": 1,
                                "file_path": str(source),
                                "download_authorized": True,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            metadata = TrackMetadata(
                title="Small Catalog Test",
                artist="Exact Artist",
                album=None,
                duration_seconds=1,
                isrc=None,
                thumbnail_url=None,
                spotify_url="https://open.spotify.com/track/test",
                metadata_source="spotify",
            )

            with patch.dict(os.environ, {"SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST": str(manifest)}):
                result = await jobs.run_download_worker(
                    metadata,
                    root,
                    None,
                    "integration123",
                    timeout_seconds=30,
                    audio_bitrate_kbps=128,
                    audio_sample_rate_hz=48_000,
                )

            output = root / result["file_name"]
            self.assertTrue(output.exists())
            self.assertIn("integration1", output.name)
            self.assertEqual(result["matched_source"], "provider_local_test")
            self.assertEqual(result["audio_bitrate_kbps"], 128)
            self.assertEqual(result["audio_sample_rate_hz"], 48_000)
            self.assertEqual(result["audio_output_mode"], "manual")
            self.assertEqual(result["source_audio_codec"], "pcm_s16le")
            self.assertEqual(result["source_audio_sample_rate_hz"], 8_000)

            probe = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "stream=sample_rate,bit_rate",
                    "-of",
                    "json",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            stream = json.loads(probe.stdout)["streams"][0]
            self.assertEqual(int(stream["sample_rate"]), 48_000)
            self.assertEqual(int(stream["bit_rate"]), 128_000)

            tags_probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format_tags=title,artist",
                    "-of", "json", str(output),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            tags = json.loads(tags_probe.stdout)["format"]["tags"]
            self.assertEqual(tags["title"], "Small Catalog Test")
            self.assertEqual(tags["artist"], "Exact Artist")

    async def test_download_worker_smart_mode_uses_source_profile(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8_000)
                audio.writeframes(b"\x00\x00" * 8_000)
            manifest = root / "providers.json"
            manifest.write_text(json.dumps({"tracks": [{
                "provider": "local_test", "title": "Smart Quality Test", "artist": "Exact Artist",
                "duration_seconds": 1, "file_path": str(source), "download_authorized": True,
            }]}), encoding="utf-8")
            metadata = TrackMetadata(
                title="Smart Quality Test", artist="Exact Artist", album=None, duration_seconds=1,
                isrc=None, thumbnail_url=None, spotify_url="https://open.spotify.com/track/test",
                metadata_source="spotify",
            )
            with patch.dict(os.environ, {"SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST": str(manifest)}):
                result = await jobs.run_download_worker(
                    metadata, root, None, "smart123", timeout_seconds=30,
                    audio_bitrate_kbps=0, audio_sample_rate_hz=0,
                )

            self.assertEqual(result["audio_output_mode"], "smart")
            self.assertEqual(result["source_audio_bitrate_kbps"], 128)
            self.assertEqual(result["source_audio_sample_rate_hz"], 8_000)
            self.assertEqual(result["audio_bitrate_kbps"], 320)
            self.assertEqual(result["audio_sample_rate_hz"], 44_100)

            with patch.dict(os.environ, {"SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST": str(manifest)}):
                original = await jobs.run_download_worker(
                    metadata, root, None, "original123", timeout_seconds=30, keep_original=True,
                )
            self.assertEqual(original["audio_output_mode"], "original")
            self.assertEqual(original["audio_output_format"], "wav")
            self.assertEqual(original["audio_sample_rate_hz"], 8_000)
            self.assertEqual(original["source_audio_channels"], 1)
            self.assertEqual(original["source_audio_bit_depth"], 16)
            self.assertTrue((root / original["file_name"]).is_file())


if __name__ == "__main__":
    unittest.main()
