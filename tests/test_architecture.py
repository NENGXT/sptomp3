import shutil
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from backend import jobs
from backend.models import DownloadError, TrackMetadata
from backend.providers import ProviderAttempt, run_provider_attempts
from backend.services.audio_validation import validate_downloaded_audio
from backend.services.job_runner import run_download_job
from backend.storage.identity_cache import TrackIdentityCache


def sample_metadata() -> TrackMetadata:
    return TrackMetadata(
        title="Identity Test",
        artist="Exact Artist",
        album="Exact Album",
        duration_seconds=180,
        isrc="JPTEST123456",
        thumbnail_url=None,
        spotify_url="https://open.spotify.com/track/1234567890123456789012",
        metadata_source="spotify",
    )


class IdentityCacheTests(unittest.TestCase):
    def test_round_trip_and_expiry(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache = TrackIdentityCache(Path(temp_dir) / "identity.sqlite3", ttl_seconds=60)
            metadata = sample_metadata()
            cache.put(metadata.spotify_url, metadata, now=100)

            self.assertEqual(cache.get(metadata.spotify_url, now=150), metadata)
            self.assertIsNone(cache.get(metadata.spotify_url, now=161))

    def test_purge_expired_removes_only_old_entries(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cache = TrackIdentityCache(Path(temp_dir) / "identity.sqlite3", ttl_seconds=60)
            old = sample_metadata()
            fresh = TrackMetadata(**{**old.__dict__, "spotify_url": old.spotify_url + "fresh"})
            cache.put(old.spotify_url, old, now=100)
            cache.put(fresh.spotify_url, fresh, now=190)

            self.assertEqual(cache.purge_expired(now=200), 1)
            self.assertIsNone(cache.get(old.spotify_url, now=200))
            self.assertEqual(cache.get(fresh.spotify_url, now=200), fresh)


class ProviderAttemptTests(unittest.TestCase):
    def test_uses_first_success_and_keeps_previous_error(self) -> None:
        calls = []

        def fail():
            calls.append("first")
            raise DownloadError("unavailable")

        def succeed():
            calls.append("second")
            return "track"

        result, errors = run_provider_attempts(
            [ProviderAttempt("first", fail), ProviderAttempt("second", succeed)]
        )

        self.assertEqual(result, "track")
        self.assertEqual(calls, ["first", "second"])
        self.assertEqual(errors, {"first": "unavailable"})


@unittest.skipIf(shutil.which("ffprobe") is None, "ffprobe is required for audio validation")
class AudioValidationTests(unittest.TestCase):
    def test_rejects_short_preview_for_full_track(self) -> None:
        with TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "preview.wav"
            with wave.open(str(source), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8_000)
                audio.writeframes(b"\x00\x00" * 8_000)

            with self.assertRaisesRegex(DownloadError, "试听片段"):
                validate_downloaded_audio(source, expected_duration_seconds=180)


class JobRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_cache_hit_skips_external_metadata_request(self) -> None:
        with TemporaryDirectory() as temp_dir:
            metadata = sample_metadata()
            cache = TrackIdentityCache(Path(temp_dir) / "identity.sqlite3")
            cache.put(metadata.spotify_url, metadata)
            job = jobs.Job(id="cached-job")
            jobs.JOBS[job.id] = job
            try:
                with (
                    patch("backend.services.job_runner.fetch_track_metadata", new=AsyncMock()) as fetch_mock,
                    patch(
                        "backend.services.job_runner.run_download_worker",
                        new=AsyncMock(return_value={"file_name": "cached.mp3"}),
                    ) as worker_mock,
                    patch("backend.services.job_runner.cleanup_expired_artifacts"),
                ):
                    await run_download_job(
                        job.id,
                        metadata.spotify_url,
                        None,
                        0,
                        0,
                        Path(temp_dir),
                        identity_cache=cache,
                    )
                fetch_mock.assert_not_awaited()
                worker_mock.assert_awaited_once()
                self.assertEqual(job.status, "done")
                self.assertIn("本地身份缓存", job.history[2])
            finally:
                jobs.JOBS.pop(job.id, None)


if __name__ == "__main__":
    unittest.main()
