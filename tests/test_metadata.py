import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend.downloader import fetch_spotify_metadata
from backend.models import TrackMetadata


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    async def test_optional_songlink_timeout_does_not_discard_spotify_metadata(self) -> None:
        direct = TrackMetadata(
            title="Small Catalog Test",
            artist="Exact Artist",
            album="Album",
            duration_seconds=181,
            isrc="TEST123",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        with (
            patch("backend.downloader.fetch_spotify_direct_metadata", AsyncMock(return_value=direct)),
            patch(
                "backend.downloader.fetch_songlink_metadata",
                AsyncMock(side_effect=httpx.ReadTimeout("optional service timeout")),
            ),
        ):
            result = await fetch_spotify_metadata(direct.spotify_url)

        self.assertEqual(result, direct)


if __name__ == "__main__":
    unittest.main()
