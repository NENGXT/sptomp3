import unittest

from backend.models import Candidate, Selection, TrackMetadata
from tools.benchmark_dry_run import classify_match_confidence, select_sample


class BenchmarkTests(unittest.TestCase):
    def test_balanced_sampling_rotates_across_playlists(self) -> None:
        pool = [(f"main-{index}", "mainstream") for index in range(20)]
        pool.extend((f"niche-{index}", "niche") for index in range(2))

        sample = select_sample(pool, limit=4, seed=7, sampling_mode="balanced")

        self.assertEqual({playlist for _, playlist in sample}, {"mainstream", "niche"})

    def test_confidence_separates_exact_music_entry_from_fallback(self) -> None:
        metadata = TrackMetadata(
            title="Small Catalog Test",
            artist="Exact Artist",
            album="Album",
            duration_seconds=181,
            isrc=None,
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )
        exact = Selection(
            candidate=Candidate(
                title="Small Catalog Test",
                artist="Exact Artist",
                album="Album",
                duration_seconds=182,
                score=900,
                url="https://music.youtube.com/watch?v=test",
                source="youtube_music",
                video_type="MUSIC_VIDEO_TYPE_ATV",
            )
        )
        fallback = Selection(
            candidate=Candidate(
                title="Small Catalog Test",
                artist="Exact Artist",
                album=None,
                duration_seconds=182,
                score=800,
                url="https://soundcloud.com/test",
                source="soundcloud",
            )
        )

        self.assertEqual(classify_match_confidence(metadata, exact)[0], "high")
        self.assertEqual(classify_match_confidence(metadata, fallback)[0], "fallback")


if __name__ == "__main__":
    unittest.main()
