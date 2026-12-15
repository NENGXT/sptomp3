import unittest
import json
import os
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend import jobs as app_jobs
from backend.download import cover_suffix_from_content_type, remove_partial_outputs, resolve_local_audio_path
from backend.models import DownloadResult
from backend.downloader import (
    Candidate,
    DownloadError,
    ProviderMatch,
    TrackMetadata,
    build_official_youtube_search_queries,
    build_spotdl_like_search_queries,
    build_unique_base_name,
    candidate_is_strict_match,
    build_youtube_music_search_queries,
    deezer_data_to_provider_match,
    ensure_strict_metadata,
    generate_spotify_totp,
    artist_matches,
    extract_youtube_video_id,
    load_authorized_provider_manifest_matches,
    netease_candidate_is_match,
    netease_search_data_to_candidates,
    provider_match_is_relevant,
    provider_match_from_manifest_item,
    provider_match_is_strict_match,
    require_strict_best_candidate,
    select_authorized_provider_candidate,
    select_best_youtube_music_candidate,
    spotdl_like_strict_candidates,
    spotify_track_id_to_gid,
    validate_music_track_url,
    ytmusic_items_to_candidates,
)


class StrictMatchingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.metadata = TrackMetadata(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=213,
            isrc="GBARL9300135",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            metadata_source="spotify",
        )

    def test_accepts_exact_song_with_close_duration(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            score=940,
            url="https://music.youtube.com/watch?v=lYBUbBu4W08",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertTrue(candidate_is_strict_match(self.metadata, candidate))

    def test_artist_match_rejects_shared_generic_words(self) -> None:
        self.assertFalse(artist_matches("The Weeknd", "The Beatles"))
        self.assertFalse(artist_matches("DJ Snake", "DJ Khaled"))
        self.assertFalse(artist_matches("Lil Baby", "Lil Wayne"))

    def test_artist_match_accepts_primary_artist_from_collaboration(self) -> None:
        self.assertTrue(artist_matches("Taylor Swift feat. Bon Iver", "Taylor Swift"))
        self.assertTrue(artist_matches("Creams, kordz", "Creams"))

    def test_unique_output_name_keeps_task_id_after_long_title(self) -> None:
        metadata = TrackMetadata(
            title="A" * 180,
            artist="Artist",
            album=None,
            duration_seconds=180,
            isrc=None,
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        first = build_unique_base_name(metadata, "fallback", "job-one")
        second = build_unique_base_name(metadata, "fallback", "job-two")

        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith("-jobone"))
        self.assertLessEqual(len(first), 113)

    def test_output_names_preserve_full_task_identity(self) -> None:
        first_id = "abcdef12345600000000000000000000"
        second_id = "abcdef12345611111111111111111111"
        first = build_unique_base_name(self.metadata, "fallback", first_id)
        second = build_unique_base_name(self.metadata, "fallback", second_id)
        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith(f"-{first_id}"))

    def test_rejects_other_track_from_same_album(self) -> None:
        candidate = Candidate(
            title="Together Forever",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=206,
            score=999,
            url="https://music.youtube.com/watch?v=i_Q88T1HI_w",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_rejects_unrequested_remaster(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up (2022 Remaster)",
            artist="Rick Astley",
            album="Whenever You Need Somebody (Deluxe Edition - 2022 Remaster)",
            duration_seconds=214,
            score=999,
            url="https://music.youtube.com/watch?v=3BFTio5296w",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_rejects_unrequested_remix(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up (Cake Mix)",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=348,
            score=999,
            url="https://music.youtube.com/watch?v=n3jMY98KIEw",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_rejects_missing_duration_when_spotify_duration_is_known(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=None,
            score=999,
            url="https://example.com",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_require_strict_best_candidate_raises_when_only_wrong_album_track_exists(self) -> None:
        candidates = [
            Candidate(
                title="Together Forever",
                artist="Rick Astley",
                album="Whenever You Need Somebody",
                duration_seconds=206,
                score=999,
                url="https://music.youtube.com/watch?v=i_Q88T1HI_w",
                source="youtube_music",
                video_type="MUSIC_VIDEO_TYPE_ATV",
            )
        ]

        with self.assertRaises(DownloadError):
            require_strict_best_candidate(self.metadata, candidates, "YouTube Music")

    def test_requires_metadata_before_downloading(self) -> None:
        weak_metadata = TrackMetadata(
            title="Never Gonna Give You Up",
            artist=None,
            album=None,
            duration_seconds=None,
            isrc=None,
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            metadata_source="spotify_oembed",
        )

        with self.assertRaises(DownloadError):
            ensure_strict_metadata(weak_metadata)

    def test_requires_spotify_direct_metadata_source_before_downloading(self) -> None:
        # Non-authoritative source (e.g. raw manual query) is rejected,
        # even if the user typed in artist + duration.
        third_party_metadata = TrackMetadata(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            isrc="GBARL9300135",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            metadata_source="manual_query",
        )

        with self.assertRaises(DownloadError):
            ensure_strict_metadata(third_party_metadata)

    def test_accepts_songlink_metadata_when_it_has_strict_identity_fields(self) -> None:
        """song.link can be the identity layer for non-Spotify music links."""
        trusted_metadata = TrackMetadata(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            isrc="GBARL9300135",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            metadata_source="songlink",
        )
        ensure_strict_metadata(trusted_metadata)

    def test_accepts_netease_metadata_as_identity_source(self) -> None:
        trusted_metadata = TrackMetadata(
            title="孤枕难眠",
            artist="周华健",
            album="滚石香港黄金十年 周华健精选",
            duration_seconds=255,
            isrc=None,
            thumbnail_url=None,
            spotify_url="https://music.163.com/#/song?id=186432",
            metadata_source="netease",
        )

        ensure_strict_metadata(trusted_metadata)

    def test_validates_generic_music_track_url(self) -> None:
        self.assertEqual(
            validate_music_track_url(" https://music.163.com/#/song?id=186432 "),
            "https://music.163.com/#/song?id=186432",
        )
        with self.assertRaises(DownloadError):
            validate_music_track_url("not a link")

    def test_rejects_spotify_metadata_without_artist_even_when_isrc_present(self) -> None:
        """ISRC helps, but alone is not enough to protect YouTube Music search."""
        isrc_only = TrackMetadata(
            title="Never Gonna Give You Up",
            artist=None,
            album=None,
            duration_seconds=None,
            isrc="GBARL9300135",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
            metadata_source="spotify",
        )
        with self.assertRaises(DownloadError):
            ensure_strict_metadata(isrc_only)

    def test_isrc_matches_is_case_insensitive(self) -> None:
        from backend.downloader import _isrc_matches
        self.assertTrue(_isrc_matches("GBARL9300135", "gbarl9300135"))
        self.assertTrue(_isrc_matches("GBARL9300135", "GBARL9300135"))
        self.assertFalse(_isrc_matches("GBARL9300135", "GBARL9300136"))
        self.assertFalse(_isrc_matches("GBARL9300135", None))
        self.assertFalse(_isrc_matches(None, "GBARL9300135"))

    def test_title_matches_strips_remix_suffix(self) -> None:
        """Spotify remix metadata must only match the same remix title/version."""
        from backend.downloader import title_matches
        self.assertTrue(title_matches("Need To Talk - Kordz Remix", "Need To Talk (Kordz Remix)"))
        self.assertFalse(title_matches("Need To Talk - Kordz Remix", "Need to Talk"))
        self.assertFalse(title_matches("Need to Talk", "Need To Talk (Kordz Remix)"))

    def test_title_matches_strips_other_version_markers(self) -> None:
        from backend.downloader import title_matches
        self.assertFalse(title_matches("Yesterday (Remastered 2022)", "Yesterday"))
        self.assertFalse(title_matches("Yesterday - Acoustic", "Yesterday"))
        self.assertTrue(title_matches("Yesterday feat. Mariah", "Yesterday"))

    def test_title_still_rejects_truly_different_songs(self) -> None:
        from backend.downloader import title_matches
        self.assertFalse(title_matches("Never Gonna Give You Up", "Together Forever"))
        self.assertFalse(title_matches("Bad Habit", "Bad Habits"))
        self.assertTrue(title_matches("美人局", "美人局 - Honey Trap (Tsutsu Motase)"))
        self.assertTrue(title_matches("kimagure", "気まぐれ - kimagure"))
        self.assertTrue(title_matches("Down South (feat. Key Glock)", "Down South"))
        self.assertTrue(title_matches("Nothin' Better To Do (with Wyatt Flores)", "Nothin' Better To Do"))

    def test_candidate_title_can_use_album_for_version_marker(self) -> None:
        candidate = Candidate(
            title="Wonderwall",
            artist="Oasis",
            album="(What's The Story) Morning Glory? (Deluxe Remastered Edition)",
            duration_seconds=259,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Wonderwall - Remastered",
            artist="Oasis",
            album="(What's The Story) Morning Glory? [Remastered]",
            duration_seconds=259,
            isrc="GBQCP1400109",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/5qqabIl2vWzo9ApSC317sa",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_remaster_marker_can_be_missing_when_artist_and_duration_match(self) -> None:
        candidate = Candidate(
            title="In the Air Tonight",
            artist="Phil Collins",
            album="Face Value",
            duration_seconds=336,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="In the Air Tonight - 2015 Remaster",
            artist="Phil Collins",
            album="Face Value (Deluxe Edition)",
            duration_seconds=336,
            isrc="USAT21502937",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/18AXbzPzBS8Y3AkgSxzJPb",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_radio_in_title_is_not_treated_as_version_marker(self) -> None:
        candidate = Candidate(
            title="Radio Ga Ga",
            artist="Queen",
            album="The Works",
            duration_seconds=349,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Radio Ga Ga - Remastered 2011",
            artist="Queen",
            album="The Works (2011 Remaster)",
            duration_seconds=348,
            isrc="GBUM71029623",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/1nQRg9q9uwALGzouOX5OyQ",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_live_marker_is_not_allowed_even_when_duration_is_close(self) -> None:
        candidate = Candidate(
            title="Same Song (Live)",
            artist="Same Artist",
            album="Same Song (Live)",
            duration_seconds=271,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Same Song",
            artist="Same Artist",
            album="Same Song",
            duration_seconds=270,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )
        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_album_deluxe_version_does_not_create_track_version_mismatch(self) -> None:
        candidate = Candidate(
            title="Holiday",
            artist="Madonna",
            album="Celebration (Deluxe Version)",
            duration_seconds=369,
            score=940,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Holiday",
            artist="Madonna",
            album="Madonna",
            duration_seconds=370,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_cjk_title_can_match_romanized_artist_when_duration_is_close(self) -> None:
        candidate = Candidate(
            title="まーいいや - Mahiiya",
            artist="Yuki Chiba",
            album="Mahiiya",
            duration_seconds=194,
            score=180,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="まーいいや",
            artist="千葉雄喜",
            album="まーいいや",
            duration_seconds=193,
            isrc="JPWP02600457",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/7dtY6CoVdmqXtiLwjL20xi",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_refinement_timeout_only_preserves_strict_audio_matches(self) -> None:
        import requests

        song = {
            "resultType": "song", "title": self.metadata.title,
            "artists": [{"name": self.metadata.artist}],
            "duration_seconds": self.metadata.duration_seconds,
            "videoId": "matched", "videoType": "MUSIC_VIDEO_TYPE_ATV",
        }
        with patch("backend.downloader.make_ytmusic") as make:
            search = make.return_value.search
            search.side_effect = [[song], requests.Timeout("timeout")]
            with self.assertLogs("backend.downloader", level="WARNING"):
                selected = select_best_youtube_music_candidate(self.metadata, "first query")
            self.assertEqual(selected.url, "https://music.youtube.com/watch?v=matched")
            search.side_effect = [[dict(song, videoType="MUSIC_VIDEO_TYPE_OMV")], requests.Timeout("timeout")]
            with self.assertRaisesRegex(DownloadError, "timeout"):
                select_best_youtube_music_candidate(self.metadata, "first query")

    def test_youtube_music_skips_only_after_a_strict_maximum(self) -> None:
        exact = {
            "resultType": "song",
            "title": self.metadata.title,
            "artists": [{"name": self.metadata.artist}],
            "album": {"name": self.metadata.album},
            "duration_seconds": self.metadata.duration_seconds,
            "videoId": "exact",
            "videoType": "MUSIC_VIDEO_TYPE_ATV",
        }
        for first, expected_calls in (
            (exact, 1),
            (dict(exact, videoId="video", videoType="MUSIC_VIDEO_TYPE_OMV"), 2),
            (dict(exact, videoId="other", album={"name": "Compilation"}), 2),
            (dict(exact, videoId="remix", title=self.metadata.title + " (Remix)"), 2),
        ):
            with self.subTest(first=first["videoId"]), patch("backend.downloader.make_ytmusic") as make:
                search = make.return_value.search
                search.side_effect = [[first], [exact]]
                selected = select_best_youtube_music_candidate(self.metadata, "first query")
                self.assertEqual(selected.url, "https://music.youtube.com/watch?v=exact")
                self.assertEqual(search.call_count, expected_calls)

    def test_youtube_music_search_queries_include_album_fallback(self) -> None:
        metadata = TrackMetadata(
            title="Hit 'Em",
            artist="MEOVV",
            album="BITE NOW",
            duration_seconds=168,
            isrc="KSA002651340",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/0oFpuvfX2uwcuIGTMJr2kt",
            metadata_source="spotify",
        )
        self.assertIn("Hit 'Em MEOVV BITE NOW", build_youtube_music_search_queries(metadata, "Hit 'Em MEOVV official audio"))
        self.assertIn("Hit Em MEOVV BITE NOW", build_youtube_music_search_queries(metadata, "Hit 'Em MEOVV official audio"))

    def test_artist_matches_handles_primary_only(self) -> None:
        """'Creams, kordz' should match 'Creams' (drop the secondary collaborator)."""
        from backend.downloader import artist_matches
        self.assertTrue(artist_matches("Creams, kordz", "Creams"))
        self.assertTrue(artist_matches("Taylor Swift feat. Bon Iver", "Taylor Swift"))
        self.assertTrue(artist_matches("Artist A & Artist B", "Artist A"))
        self.assertTrue(artist_matches("Artist A, Artist B", "Artist A"))
        self.assertTrue(artist_matches("I.O.I", "I.O.I"))
        # Truly different artists rejected
        self.assertFalse(artist_matches("Rick Astley", "Michael Jackson"))

    def test_duration_tolerance_allows_same_version_within_5s(self) -> None:
        """Real remix case: Spotify 218s, YTMusic 219s — should pass (1s diff)."""
        from backend.downloader import candidate_is_strict_match
        candidate = Candidate(
            title="Need To Talk (Kordz Remix)",
            artist="Creams",
            album="Need To Talk (Kordz Remix)",
            duration_seconds=219,
            score=840,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Need To Talk - Kordz Remix",
            artist="Creams, kordz",
            album=None,
            duration_seconds=218,
            isrc="QM4TX2402423",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/1QaWHjfOLFKjUGczBY02Xz",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_duration_tolerance_rejects_6s_diff(self) -> None:
        from backend.downloader import candidate_is_strict_match
        candidate = Candidate(
            title="Same Song",
            artist="Same Artist",
            album=None,
            duration_seconds=276,
            score=999,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Same Song",
            artist="Same Artist",
            album=None,
            duration_seconds=270,
            isrc=None,
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/abc",
            metadata_source="spotify",
        )
        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_rejects_non_youtube_music_audio_track_type(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            score=940,
            url="https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_OMV",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_rejects_unstructured_youtube_candidate_even_if_title_matches(self) -> None:
        candidate = Candidate(
            title="Rick Astley - Never Gonna Give You Up",
            artist=None,
            album=None,
            duration_seconds=214,
            score=999,
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            source="youtube",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_keeps_with_when_it_is_part_of_title(self) -> None:
        candidate = Candidate(
            title="하루에 하루만 더 (Stick With You)",
            artist="TOMORROW X TOGETHER",
            album=None,
            duration_seconds=154,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Stick With You",
            artist="TOMORROW X TOGETHER",
            album="7TH YEAR: A Moment of Stillness in the Thorns",
            duration_seconds=154,
            isrc="USA2P2611408",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/1ttNlwhsAwCvSKWGxA6fDk",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_accepts_transliterated_artist_when_album_title_and_duration_match(self) -> None:
        candidate = Candidate(
            title="0.2mm",
            artist="Motoki Ohmori",
            album="OITOMA",
            duration_seconds=279,
            score=760,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="0.2mm",
            artist="大森元貴",
            album="OITOMA",
            duration_seconds=279,
            isrc="JPPO02600408",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/2TIYGZ9G65jf1FcwF9iknF",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_accepts_classical_artist_order_when_title_and_duration_match(self) -> None:
        candidate = Candidate(
            title="Symphony No. 5 in C-Sharp Minor: IV. Adagietto. Sehr langsam",
            artist="Daniel Barenboim, Chicago Symphony Orchestra, Gustav Mahler",
            album="Mahler: Symphony No. 5",
            duration_seconds=584,
            score=520,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Mahler: Symphony No. 5 in C-Sharp Minor: IV. Adagietto. Sehr langsam",
            artist="Gustav Mahler, Daniel Barenboim, Chicago Symphony Orchestra",
            album="Mahler: Symphony No. 5",
            duration_seconds=583,
            isrc="DEA809802804",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_accepts_reordered_classical_long_title_when_duration_and_artist_match(self) -> None:
        candidate = Candidate(
            title='Puccini: La bohème, Act I: O soave fanciulla (Love Duet)',
            artist="Luciano Pavarotti, Mirella Freni, Berliner Philharmoniker, Herbert von Karajan",
            album="Puccini: La Bohème - Highlights",
            duration_seconds=254,
            score=760,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title='La Bohème / Act 1: "O soave fanciulla"',
            artist="Giacomo Puccini, Luciano Pavarotti, Mirella Freni, Berliner Philharmoniker, Herbert von Karajan",
            album="Puccini: La Bohème",
            duration_seconds=254,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_rejects_reordered_classical_title_when_artist_does_not_match(self) -> None:
        candidate = Candidate(
            title='Puccini: La bohème, Act I: O soave fanciulla (Love Duet)',
            artist="Another Tenor, Another Orchestra",
            album="Puccini: La Bohème - Highlights",
            duration_seconds=254,
            score=760,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title='La Bohème / Act 1: "O soave fanciulla"',
            artist="Giacomo Puccini, Luciano Pavarotti, Mirella Freni, Berliner Philharmoniker, Herbert von Karajan",
            album="Puccini: La Bohème",
            duration_seconds=254,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_accepts_symbol_title_when_raw_title_artist_and_duration_match(self) -> None:
        title = "⋆.✩ ࣪₊˚.⋆☾⋆⁺₊✧"
        candidate = Candidate(
            title=title,
            artist="HNNY",
            album="Close",
            duration_seconds=140,
            score=1020,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title=title,
            artist="HNNY",
            album="Close",
            duration_seconds=140,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_official_youtube_queries_include_non_official_variant(self) -> None:
        metadata = TrackMetadata(
            title="I Really Want To Stay At Your House - Spotify Singles",
            artist="Rosa Walton",
            album="Spotify Singles",
            duration_seconds=230,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        queries = build_official_youtube_search_queries(metadata)
        self.assertIn("I Really Want To Stay At Your House - Spotify Singles Rosa Walton", queries)
        self.assertIn("I Really Want To Stay At Your House - Spotify Singles Rosa Walton Spotify Singles", queries)

    def test_spotdl_like_queries_are_capped_to_core_queries(self) -> None:
        metadata = TrackMetadata(
            title="Slow It Down (feat. TopOppGen)",
            artist="Jay Montana, FattMack, TopOppGen",
            album="Slow It Down",
            duration_seconds=176,
            isrc="TESTISRC123",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        queries = build_spotdl_like_search_queries(metadata, "Slow It Down Jay Montana official audio")
        self.assertEqual(queries, ["TESTISRC123", "Jay Montana, FattMack, TopOppGen - Slow It Down (feat. TopOppGen)"])

    def test_search_counts_are_not_artist_names(self) -> None:
        for count in ("511.463\xa0Wiedergaben", "128\xa0Wiedergaben", "1.2M views"):
            with self.subTest(count=count):
                item = {
                    "resultType": "song", "videoId": "fixture", "title": self.metadata.title,
                    "artists": [{"name": self.metadata.artist, "id": "verified"}, {"name": count, "id": None}],
                    "duration_seconds": self.metadata.duration_seconds,
                }
                candidates = ytmusic_items_to_candidates(self.metadata, [item], "songs")
                self.assertEqual(candidates[0].artist, self.metadata.artist)
                self.assertEqual(spotdl_like_strict_candidates(self.metadata, candidates), candidates)

    def test_song_title_and_duration_cannot_supply_missing_artist_evidence(self) -> None:
        for artist in ("Different Performer", "511.463\xa0Wiedergaben"):
            with self.subTest(artist=artist):
                item = {
                    "resultType": "song", "videoId": "fixture", "title": self.metadata.title,
                    "artists": [{"name": artist, "id": None}], "duration_seconds": self.metadata.duration_seconds,
                }
                candidates = ytmusic_items_to_candidates(self.metadata, [item], "songs")
                self.assertFalse(spotdl_like_strict_candidates(self.metadata, candidates))

    def test_rejects_classical_artist_order_when_duration_is_not_close(self) -> None:
        candidate = Candidate(
            title="Elgar: Cello Concerto in E Minor, Op. 85: I. Adagio - Moderato",
            artist="Sheku Kanneh-Mason, London Symphony Orchestra, Edward Elgar",
            album="Elgar",
            duration_seconds=494,
            score=760,
            url="https://music.youtube.com/watch?v=test",
            source="youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )
        metadata = TrackMetadata(
            title="Elgar: Cello Concerto in E Minor, Op. 85: I. Adagio - Moderato",
            artist="Edward Elgar, Jacqueline du Pré, London Symphony Orchestra, Sir John Barbirolli",
            album="Elgar: Cello Concerto",
            duration_seconds=479,
            isrc="GBAYC8803400",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_accepts_strict_official_youtube_fallback(self) -> None:
        candidate = Candidate(
            title="izna 이즈나 'METRONOME' Official Audio",
            artist="izna",
            album=None,
            duration_seconds=180,
            score=900,
            url="https://www.youtube.com/watch?v=fnGhLK3I29o",
            source="youtube_official",
        )
        metadata = TrackMetadata(
            title="METRONOME",
            artist="izna",
            album="SET THE TEMPO",
            duration_seconds=180,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )
        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_rejects_non_official_youtube_fallback(self) -> None:
        candidate = Candidate(
            title='HANA "Bloom" Color Coded Lyrics',
            artist="fan channel",
            album=None,
            duration_seconds=205,
            score=900,
            url="https://www.youtube.com/watch?v=test",
            source="youtube_official",
        )
        metadata = TrackMetadata(
            title="Bloom",
            artist="HANA",
            album="HANA",
            duration_seconds=205,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )
        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_accepts_strict_soundcloud_public_fallback(self) -> None:
        candidate = Candidate(
            title="Independent Song - Test Artist",
            artist="Test Artist",
            album="https://soundcloud.com/test-artist/independent-song",
            duration_seconds=181,
            score=720,
            url="https://soundcloud.com/test-artist/independent-song",
            source="soundcloud",
            video_type="Soundcloud",
        )
        metadata = TrackMetadata(
            title="Independent Song",
            artist="Test Artist",
            album="Independent Song",
            duration_seconds=180,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertTrue(candidate_is_strict_match(metadata, candidate))

    def test_soundcloud_cannot_use_the_title_to_override_an_unrelated_uploader(self) -> None:
        metadata = TrackMetadata("Sneaky Snitch", "Kevin MacLeod", "Album", 137, None, None, "link", "spotify")
        for uploader in ("Unrelated Uploader", "Kevin MacLeod Fans", None, "Kevin MacLeod"):
            candidate = Candidate(
                title="Kevin MacLeod ~ Sneaky Snitch", artist=uploader, duration_seconds=136, score=800,
                url="https://soundcloud.com/example/song", source="soundcloud",
            )
            with self.subTest(uploader=uploader):
                self.assertEqual(candidate_is_strict_match(metadata, candidate), uploader == metadata.artist)

    def test_rejects_soundcloud_sped_up_hidden_in_url(self) -> None:
        candidate = Candidate(
            title="Madwoman - Laufey",
            artist="Miwakoo",
            album="https://soundcloud.com/example/laufey-madwoman_sped-up",
            duration_seconds=198,
            score=720,
            url="https://soundcloud.com/example/laufey-madwoman_sped-up",
            source="soundcloud",
            video_type="Soundcloud",
        )
        metadata = TrackMetadata(
            title="Madwoman",
            artist="Laufey",
            album="Madwoman",
            duration_seconds=198,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_rejects_soundcloud_cover_even_when_duration_is_close(self) -> None:
        candidate = Candidate(
            title="Madwoman - Laufey cover",
            artist="Fan Singer",
            album="https://soundcloud.com/example/madwoman-laufey-cover",
            duration_seconds=198,
            score=720,
            url="https://soundcloud.com/example/madwoman-laufey-cover",
            source="soundcloud",
            video_type="Soundcloud",
        )
        metadata = TrackMetadata(
            title="Madwoman",
            artist="Laufey",
            album="Madwoman",
            duration_seconds=198,
            isrc="TEST",
            thumbnail_url=None,
            spotify_url="https://open.spotify.com/track/test",
            metadata_source="spotify",
        )

        self.assertFalse(candidate_is_strict_match(metadata, candidate))

    def test_accepts_strict_netease_candidate(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            score=900,
            url="https://music.163.com/#/song?id=123",
            source="netease",
            video_type="netease:song",
        )

        self.assertTrue(candidate_is_strict_match(self.metadata, candidate))

    def test_rejects_netease_candidate_with_wrong_artist(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Wrong Artist",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            score=900,
            url="https://music.163.com/#/song?id=123",
            source="netease",
            video_type="netease:song",
        )

        self.assertFalse(netease_candidate_is_match(self.metadata, candidate))

    def test_rejects_netease_cover_even_when_duration_is_close(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up Cover",
            artist="Rick Astley",
            album="Fan Covers",
            duration_seconds=214,
            score=900,
            url="https://music.163.com/#/song?id=123",
            source="netease",
            video_type="netease:song",
        )

        self.assertFalse(candidate_is_strict_match(self.metadata, candidate))

    def test_converts_netease_search_result_to_candidates(self) -> None:
        data = {
            "result": {
                "songs": [
                    {
                        "id": 123,
                        "name": "Never Gonna Give You Up",
                        "ar": [{"name": "Rick Astley"}],
                        "al": {"name": "Whenever You Need Somebody"},
                        "dt": 214000,
                    }
                ]
            }
        }

        candidates = netease_search_data_to_candidates(self.metadata, data)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].source, "netease")
        self.assertEqual(candidates[0].duration_seconds, 214)
        self.assertTrue(netease_candidate_is_match(self.metadata, candidates[0]))

    def test_skips_unplayable_netease_search_result(self) -> None:
        data = {
            "result": {
                "songs": [
                    {
                        "id": 123,
                        "name": "Never Gonna Give You Up",
                        "ar": [{"name": "Rick Astley"}],
                        "al": {"name": "Whenever You Need Somebody"},
                        "dt": 214000,
                        "privilege": {"st": -100, "pl": 0},
                    }
                ]
            }
        }

        candidates = netease_search_data_to_candidates(self.metadata, data)

        self.assertEqual(candidates, [])

    def test_deezer_preview_is_verification_only_not_downloadable(self) -> None:
        data = {
            "title": "Never Gonna Give You Up",
            "duration": 214,
            "isrc": "GBARL9300135",
            "preview": "https://cdns-preview.example/track.mp3",
            "link": "https://www.deezer.com/track/3135556",
            "artist": {"name": "Rick Astley"},
            "album": {"title": "Whenever You Need Somebody"},
        }

        match = deezer_data_to_provider_match(data, self.metadata)

        self.assertIsNotNone(match)
        assert match is not None
        self.assertTrue(provider_match_is_relevant(self.metadata, match))
        self.assertFalse(match.download_allowed)
        self.assertEqual(match.preview_seconds, 30)
        self.assertFalse(provider_match_is_strict_match(self.metadata, match))

    def test_authorized_provider_manifest_candidate_can_be_selected(self) -> None:
        match = ProviderMatch(
            provider="qobuz",
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            isrc="GBARL9300135",
            page_url="https://www.qobuz.com/track/test",
            audio_url="https://authorized.example/Never%20Gonna%20Give%20You%20Up.flac",
            score=1300,
            isrc_verified=True,
            download_allowed=True,
            preview_seconds=None,
        )

        selection = select_authorized_provider_candidate(self.metadata, (match,))

        self.assertEqual(selection.candidate.source, "provider_qobuz")
        self.assertEqual(selection.candidate.url, match.audio_url)
        self.assertTrue(selection.isrc_verified)

        mp3 = replace(match, audio_url="https://authorized.example/audio.mp3")
        flac = replace(match, audio_url="https://authorized.example/audio.FLAC?version=1")
        selection = select_authorized_provider_candidate(self.metadata, (mp3, flac))
        self.assertEqual(selection.candidate.url, flac.audio_url)
        for rejected in (
            replace(flac, download_allowed=False),
            replace(flac, preview_seconds=30),
            replace(flac, isrc="GBXXX2600001"),
            replace(flac, title=match.title + " (Remix)", isrc=None),
            replace(flac, score=mp3.score - 1),
        ):
            with self.subTest(rejected=rejected):
                chosen = select_authorized_provider_candidate(self.metadata, (rejected, mp3))
                self.assertEqual(chosen.candidate.url, mp3.audio_url)

    def test_manifest_requires_explicit_boolean_authorization(self) -> None:
        for value in (False, "false", "true", 1, None, True):
            with self.subTest(value=value):
                match = provider_match_from_manifest_item({
                    "title": self.metadata.title, "download_authorized": value, "download_allowed": True,
                }, self.metadata)
                self.assertEqual(match.download_allowed, value is True)

    def test_authorized_provider_manifest_requires_download_permission(self) -> None:
        match = ProviderMatch(
            provider="tidal",
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=214,
            isrc="GBARL9300135",
            page_url="https://tidal.com/browse/track/test",
            audio_url="https://authorized.example/track.flac",
            score=1300,
            isrc_verified=True,
            download_allowed=False,
            preview_seconds=None,
        )

        with self.assertRaises(DownloadError):
            select_authorized_provider_candidate(self.metadata, (match,))

    def test_loads_authorized_provider_manifest_from_env(self) -> None:
        with TemporaryDirectory() as temp_dir:
            manifest_path = os.path.join(temp_dir, "providers.json")
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "tracks": [
                            {
                                "provider": "amazon",
                                "title": "Never Gonna Give You Up",
                                "artist": "Rick Astley",
                                "album": "Whenever You Need Somebody",
                                "duration_seconds": 214,
                                "isrc": "GBARL9300135",
                                "page_url": "https://music.amazon.com/tracks/test",
                                "audio_url": "https://authorized.example/track.mp3",
                                "download_authorized": True,
                            }
                        ]
                    },
                    fh,
                )
            previous = os.environ.get("SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST")
            os.environ["SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST"] = manifest_path
            try:
                matches = load_authorized_provider_manifest_matches(self.metadata)
            finally:
                if previous is None:
                    os.environ.pop("SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST", None)
                else:
                    os.environ["SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST"] = previous

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].provider, "amazon")
        self.assertTrue(matches[0].download_allowed)

    def test_loads_authorized_provider_manifest_local_file_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            audio_path = os.path.join(temp_dir, "track.flac")
            with open(audio_path, "wb") as fh:
                fh.write(b"fake-audio")
            manifest_path = os.path.join(temp_dir, "providers.json")
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "tracks": [
                            {
                                "provider": "qobuz",
                                "title": "Never Gonna Give You Up",
                                "artist": "Rick Astley",
                                "album": "Whenever You Need Somebody",
                                "duration_seconds": 214,
                                "isrc": "GBARL9300135",
                                "file_path": audio_path,
                                "download_authorized": True,
                            }
                        ]
                    },
                    fh,
                )
            previous = os.environ.get("SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST")
            os.environ["SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST"] = manifest_path
            try:
                matches = load_authorized_provider_manifest_matches(self.metadata)
            finally:
                if previous is None:
                    os.environ.pop("SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST", None)
                else:
                    os.environ["SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST"] = previous

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].audio_url, audio_path)
        self.assertTrue(matches[0].download_allowed)

    def test_resolves_local_audio_file_url(self) -> None:
        with TemporaryDirectory() as temp_dir:
            audio_path = os.path.join(temp_dir, "track.flac")
            with open(audio_path, "wb") as fh:
                fh.write(b"fake-audio")

            resolved = resolve_local_audio_path(f"file://{audio_path}")
            self.assertEqual(str(resolved), os.path.abspath(audio_path))

    def test_accepts_songlink_resolved_youtube_music_candidate(self) -> None:
        candidate = Candidate(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album=None,
            duration_seconds=214,
            score=1200,
            url="https://music.youtube.com/watch?v=lYBUbBu4W08",
            source="songlink_youtube_music",
            video_type="MUSIC_VIDEO_TYPE_ATV",
        )

        self.assertTrue(candidate_is_strict_match(self.metadata, candidate))

    def test_extracts_youtube_video_id_from_music_url(self) -> None:
        self.assertEqual(
            extract_youtube_video_id("https://music.youtube.com/watch?v=lYBUbBu4W08&si=test"),
            "lYBUbBu4W08",
        )

    def test_spotify_track_id_to_gid_matches_known_value(self) -> None:
        self.assertEqual(
            spotify_track_id_to_gid("4cOdK2wGLETKBW3PvgPWqT"),
            "8a37517ba69f47c3aeeee164eecee933",
        )

    def test_generated_spotify_totp_is_six_digits(self) -> None:
        code = generate_spotify_totp(now=1_783_438_000)
        self.assertRegex(code, r"^\d{6}$")

    def test_remove_partial_outputs_deletes_audio_temp_files_only(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            mp3 = root / "track.mp3"
            part = root / "track.part"
            note = root / "track.txt"
            mp3.write_bytes(b"partial")
            part.write_bytes(b"partial")
            note.write_text("keep", encoding="utf-8")

            remove_partial_outputs(root, "track")

            self.assertFalse(mp3.exists())
            self.assertFalse(part.exists())
            self.assertTrue(note.exists())

    def test_cover_suffix_from_content_type(self) -> None:
        self.assertEqual(cover_suffix_from_content_type("image/png"), ".png")
        self.assertEqual(cover_suffix_from_content_type("image/webp"), ".webp")
        self.assertEqual(cover_suffix_from_content_type("image/jpeg"), ".jpg")
        self.assertEqual(cover_suffix_from_content_type(None), ".jpg")

    def test_download_result_payload_keeps_cover_flag_without_audio_url(self) -> None:
        result = DownloadResult(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=213,
            source_title="Never Gonna Give You Up",
            source_url="https://music.youtube.com/watch?v=test",
            file_name="Rick Astley - Never Gonna Give You Up.mp3",
            file_path=Path("downloads/Rick Astley - Never Gonna Give You Up.mp3"),
            thumbnail_url="https://i.scdn.co/image/test",
            cover_embedded=True,
            provider_matches=(
                {
                    "provider": "authorized",
                    "audio_url": "https://private.example/audio.flac",
                    "download_allowed": True,
                },
            ),
        )

        payload = app_jobs.download_result_to_payload(result)

        self.assertTrue(payload["cover_embedded"])
        self.assertNotIn("audio_url", payload["provider_matches"][0])

    def test_download_result_payload_hides_private_provider_details(self) -> None:
        result = DownloadResult(
            title="Never Gonna Give You Up",
            artist="Rick Astley",
            album="Whenever You Need Somebody",
            duration_seconds=213,
            source_title="Authorized local source",
            source_url="/Users/private/Music/source.flac",
            file_name="Rick Astley - Never Gonna Give You Up.mp3",
            file_path=Path("downloads/Rick Astley - Never Gonna Give You Up.mp3"),
            thumbnail_url=None,
            provider_matches=(
                {
                    "provider": "authorized",
                    "page_url": "https://user:secret@authorized.example/track?token=secret&v=public-id",
                    "audio_url": "https://private.example/audio.flac?token=secret",
                    "reason": "failed at /Users/private/providers.json?token=secret",
                    "download_allowed": True,
                },
            ),
        )

        payload = app_jobs.download_result_to_payload(result)
        provider_payload = payload["provider_matches"][0]

        self.assertEqual(payload["source_url"], "local://authorized-audio")
        self.assertEqual(provider_payload["page_url"], "https://authorized.example/track?v=public-id")
        self.assertEqual(provider_payload["reason"], "provider 细节已隐藏。")
        self.assertNotIn("audio_url", provider_payload)
        self.assertNotIn("/Users/private", str(payload))
        self.assertNotIn("secret", str(payload))

    def test_cleanup_expired_artifacts_removes_old_jobs_and_downloads(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_mp3 = root / "old.mp3"
            fresh_mp3 = root / "fresh.mp3"
            old_mp3.write_bytes(b"old")
            fresh_mp3.write_bytes(b"fresh")

            now = 1_800_000_000.0
            os.utime(old_mp3, (now - app_jobs.DOWNLOAD_RETENTION_SECONDS - 1, now - app_jobs.DOWNLOAD_RETENTION_SECONDS - 1))
            os.utime(fresh_mp3, (now, now))

            previous_last_cleanup = app_jobs.LAST_CLEANUP_AT
            previous_jobs = dict(app_jobs.JOBS)
            app_jobs.LAST_CLEANUP_AT = 0
            app_jobs.JOBS.clear()
            old_job = app_jobs.Job(id="old", status="done")
            old_job.updated_at = now - app_jobs.JOB_RETENTION_SECONDS - 1
            queued_job = app_jobs.Job(id="queued", status="queued")
            queued_job.updated_at = now - app_jobs.JOB_RETENTION_SECONDS - 1
            app_jobs.JOBS["old"] = old_job
            app_jobs.JOBS["queued"] = queued_job
            try:
                app_jobs.cleanup_expired_artifacts(root, now=now)
                old_job_removed = "old" not in app_jobs.JOBS
                queued_job_kept = "queued" in app_jobs.JOBS
            finally:
                app_jobs.LAST_CLEANUP_AT = previous_last_cleanup
                app_jobs.JOBS.clear()
                app_jobs.JOBS.update(previous_jobs)

            self.assertFalse(old_mp3.exists())
            self.assertTrue(fresh_mp3.exists())
            self.assertTrue(old_job_removed)
            self.assertTrue(queued_job_kept)


if __name__ == "__main__":
    unittest.main()
