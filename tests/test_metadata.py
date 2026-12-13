import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx

from backend.downloader import fetch_spotify_metadata, fetch_track_metadata
from backend.errors import ErrorCode
from backend.models import DownloadError, TrackMetadata


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.direct = TrackMetadata(
            title="Small Catalog Test",
            artist="Exact Artist",
            album="Album",
            duration_seconds=181,
            isrc="TEST123",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

    async def test_spotify_identity_skips_deprecated_public_api(self) -> None:
        with (
            patch("backend.downloader.fetch_spotify_direct_metadata", return_value=self.direct),
            patch("backend.downloader.fetch_songlink_metadata", side_effect=httpx.ReadTimeout("timeout")) as fallback,
        ):
            result = await fetch_spotify_metadata(self.direct.spotify_url)
        self.assertEqual(result, self.direct)
        fallback.assert_not_awaited()

    async def test_missing_duration_can_still_be_backfilled(self) -> None:
        partial = replace(self.direct, duration_seconds=None)
        secondary = replace(self.direct, metadata_source="songlink")
        with (
            patch("backend.downloader.fetch_spotify_direct_metadata", return_value=partial),
            patch("backend.downloader.fetch_songlink_metadata", return_value=secondary) as fallback,
        ):
            result = await fetch_spotify_metadata(partial.spotify_url)
        fallback.assert_awaited_once_with(partial.spotify_url)
        self.assertEqual(result, self.direct)

    async def test_songlink_deprecation_is_explicit_when_required(self) -> None:
        response = httpx.Response(401, json={"code": "PUBLIC_API_ACCESS_DEPRECATED"})
        with (
            patch("httpx.AsyncClient.get", new=AsyncMock(return_value=response)),
            self.assertRaisesRegex(DownloadError, "HTTP 401.*PUBLIC_API_ACCESS_DEPRECATED") as raised,
        ):
            await fetch_track_metadata("https://song.link/example")
        self.assertEqual(raised.exception.code, ErrorCode.METADATA_FAILED)
        self.assertFalse(raised.exception.retryable)

    async def test_songlink_temporary_errors_allow_retry_without_returning_partial_metadata(self) -> None:
        partial = replace(self.direct, artist=None)
        with (
            patch("backend.downloader.fetch_spotify_direct_metadata", return_value=partial),
            patch("httpx.AsyncClient.get", return_value=httpx.Response(503, text="unavailable")),
            self.assertRaisesRegex(DownloadError, "HTTP 503") as raised,
        ):
            await fetch_spotify_metadata(partial.spotify_url)
        self.assertEqual(raised.exception.code, ErrorCode.METADATA_FAILED)
        self.assertTrue(raised.exception.retryable)


if __name__ == "__main__":
    unittest.main()
