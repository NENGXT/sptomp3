import asyncio
import json
import os
import shutil
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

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


@unittest.skipIf(os.name == "nt", "process-group termination test is POSIX-specific")
class WorkerTerminationTests(unittest.IsolatedAsyncioTestCase):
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
            self.assertEqual(result["audio_bitrate_kbps"], 128)
            self.assertEqual(result["audio_sample_rate_hz"], 44_100)


if __name__ == "__main__":
    unittest.main()
