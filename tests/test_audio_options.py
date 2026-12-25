import hashlib
import shutil
import subprocess
import unittest
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from yt_dlp import YoutubeDL

from backend.download import (
    choose_audio_output_options,
    download_mp3_from_url,
    normalize_audio_output_options,
    select_audio_format,
)
from backend.downloader import download_mp3_for_track, provider_match_from_manifest_item, select_authorized_provider_candidate
from backend.errors import ErrorCode
from backend.models import Candidate, DownloadError, TrackMetadata


class AudioOutputOptionTests(unittest.TestCase):
    def test_accepts_supported_mp3_options(self) -> None:
        self.assertEqual(normalize_audio_output_options(0, 0), (0, 0))
        self.assertEqual(normalize_audio_output_options(320, 44_100), (320, 44_100))
        self.assertEqual(normalize_audio_output_options(128, 48_000), (128, 48_000))

    def test_rejects_unsupported_bitrate(self) -> None:
        with self.assertRaises(DownloadError):
            normalize_audio_output_options(500, 44_100)

    def test_rejects_mp3_incompatible_sample_rate(self) -> None:
        with self.assertRaises(DownloadError):
            normalize_audio_output_options(320, 96_000)

    def test_smart_mode_avoids_a_second_low_bitrate_encode(self) -> None:
        self.assertEqual(choose_audio_output_options(0, 0, 128, 48_000), (320, 48_000, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, 190, 44_100), (320, 44_100, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, None, None), (320, 44_100, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, None, 88_200), (320, 44_100, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, None, 96_000), (320, 48_000, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, None, 32_000), (320, 32_000, "smart"))

    def test_manual_mode_can_downsize_high_quality_source(self) -> None:
        self.assertEqual(choose_audio_output_options(128, 44_100, 320, 48_000), (128, 44_100, "manual"))

    def test_format_selection_prefers_higher_quality_without_changing_track(self) -> None:
        opus = dict(acodec="opus", abr=130, vcodec="none", language="en")
        aac = dict(opus, acodec="mp4a.40.2", abr=256)
        flac = dict(opus, acodec="flac", abr=None)
        for variants, expected in (
            ([aac, opus], aac),
            ([flac, aac, opus], flac),
            ([dict(flac, acodec="pcm_mulaw"), aac], aac),
            ([dict(flac, language="ja"), dict(flac, has_drm=True), opus], opus),
            ([dict(flac, preference=-10), dict(aac, abr=129), opus], opus),
            ([dict(aac, source_preference=-10), opus], opus),
            ([dict(aac, audio_channels=6), dict(opus, audio_channels=2)], dict(opus, audio_channels=2)),
            ([dict(opus, acodec="none", tbr=5_000), opus], opus),
        ):
            with self.subTest(variants=variants):
                self.assertEqual(list(select_audio_format({"formats": variants})), [expected])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe required")
class AudioQualityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.root / "output"
        self.output.mkdir()
        # These tests provide their own media. Never query a live platform for a synthetic track.
        for selector in ("select_netease_candidate", "select_soundcloud_candidate",
                         "select_official_youtube_candidate", "select_spotdl_like_youtube_music_candidate"):
            self.enterContext(patch("backend.downloader." + selector,
                                    side_effect=DownloadError("No fixture", code=ErrorCode.NO_MATCH)))

    def make_source(self, name: str, *options: str) -> Path:
        source = self.root / name
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=997:duration=2",
            *options, "-ac", "2", str(source),
        ], check=True, timeout=20)
        return source

    def serve(self, source: Path) -> str:
        class QuietHandler(SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def copyfile(self, source, outputfile) -> None:
                # yt-dlp closes its initial probe before requesting the full file.
                try:
                    super().copyfile(source, outputfile)
                except (BrokenPipeError, ConnectionResetError):
                    return

        handler = partial(QuietHandler, directory=self.root)
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), handler))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}/{source.name}"

    def convert(self, url: str, name: str, bitrate: int = 0, rate: int = 0, *, original: bool = False):
        return download_mp3_from_url(
            url, self.output, name, "Song", "Artist", "Album", 2, None, "TEST123", "local_test", None,
            audio_bitrate_kbps=bitrate, audio_sample_rate_hz=rate, keep_original=original,
        )

    def audio_hash(self, path: Path, codec: str = "copy") -> bytes:
        return subprocess.check_output([
            "ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:a:0",
            "-c:a", codec, "-f", "hash", "-hash", "sha256", "-",
        ], timeout=20)

    def test_native_quality_requires_source_frames_and_never_encodes(self) -> None:
        from backend.download import download_mp3_from_local_file

        for name, args, accepted in (
            ("320.mp3", ("-b:a", "320k"), True),
            ("320-48.mp3", ("-ar", "48000", "-b:a", "320k"), True),
            ("low.mp3", ("-b:a", "256k"), False),
            ("vbr.mp3", ("-q:a", "0"), False),
            ("lossless.flac", ("-ar", "96000", "-sample_fmt", "s32"), True),
            ("alac.m4a", ("-c:a", "alac"), True),
            ("pcm.wav", ("-c:a", "pcm_s24le"), True),
            ("telephone.wav", ("-c:a", "pcm_mulaw"), False),
            ("aac.m4a", ("-b:a", "128k"), False),
        ):
            with self.subTest(name=name):
                source = self.make_source(name, *args)
                if name == "low.mp3":
                    source = source.rename(self.root / "looks-lossless.flac")
                existing = set(self.output.iterdir())
                args = (source, self.output, "saved-" + name, "Song", "Artist", "Album", 2,
                        None, None, "spotify", 100)
                if not accepted:
                    with self.assertRaises(DownloadError) as error:
                        download_mp3_from_local_file(*args, native_only=True)
                    self.assertEqual(error.exception.code, ErrorCode.NATIVE_UNAVAILABLE)
                    self.assertEqual(existing, set(self.output.iterdir()))
                    continue
                result = download_mp3_from_local_file(*args, native_only=True)
                self.assertEqual(result.audio_output_mode, "native")
                self.assertEqual(result.file_path.suffix, source.suffix)
                self.assertEqual(result.file_path.read_bytes(), source.read_bytes())
                self.assertEqual(self.audio_hash(source), self.audio_hash(result.file_path))
                self.assertEqual(self.audio_hash(source, "pcm_s32le"), self.audio_hash(result.file_path, "pcm_s32le"))

    def test_native_checks_actual_mp3_frames_even_if_header_claims_320(self) -> None:
        from backend.download import download_mp3_from_local_file
        from backend.services.audio_validation import probe_downloaded_audio

        source = self.make_source("lower.mp3", "-b:a", "128k")
        forged = {**probe_downloaded_audio(source), "bitrate_kbps": 320}
        with patch("backend.download.probe_downloaded_audio", return_value=forged):
            with self.assertRaises(DownloadError) as error:
                download_mp3_from_local_file(source, self.output, "no", "Song", "Artist", "Album",
                                             2, None, None, "spotify", 100, native_only=True)
        self.assertEqual(error.exception.code, ErrorCode.NATIVE_UNAVAILABLE)
        self.assertFalse(list(self.output.iterdir()))

    def test_mixed_bitrate_mp3_reports_real_average_and_play_time(self) -> None:
        from backend.services.audio_validation import probe_downloaded_audio
        args = ("-write_xing", "0", "-id3v2_version", "0")
        first = self.make_source("first.mp3", *args, "-b:a", "320k")
        last = self.make_source("last.mp3", *args, "-b:a", "128k")
        mixed = self.root / "mixed.mp3"
        mixed.write_bytes(first.read_bytes() + last.read_bytes())
        measured = probe_downloaded_audio(mixed, measure_bitrate=True)
        self.assertEqual(measured["bitrate_kbps"], 224)
        self.assertEqual(measured["duration_seconds"], 4)
        self.assertFalse(measured["mp3_320"])
        result = download_mp3_from_url(str(mixed), self.output, "real-rate", "Song", "Artist", "Album",
                                       4, None, None, "spotify", None, keep_original=True)
        self.assertEqual(result.audio_bitrate_kbps, 224)
        self.assertEqual(self.audio_hash(mixed, "pcm_s32le"), self.audio_hash(result.file_path, "pcm_s32le"))

    def test_native_skips_low_quality_and_wrong_recordings_without_falling_back_to_transcoding(self) -> None:
        metadata = TrackMetadata("Song", "Singer", "Album", 2, "USUAN1400011", None, "example", "spotify")
        low = self.make_source("low.mp3", "-b:a", "128k")
        original = self.make_source("original.flac", "-c:a", "flac")
        urls = [self.serve(low), self.serve(original)]
        def match(url):
            return provider_match_from_manifest_item({
                "title": "Song", "artist": "Singer", "duration_seconds": 2, "isrc": metadata.isrc,
                "audio_url": url, "download_authorized": True,
            }, metadata)
        low_match, high_match = map(match, urls)
        wrong = [replace(high_match, isrc="OTHER"), replace(high_match, title="Song (Live)"),
                 replace(high_match, preview_seconds=30), replace(high_match, download_allowed=False),
                 replace(high_match, artist="Another Singer"), replace(high_match, artist=None)]
        self.enterContext(patch("backend.downloader._stream_attempts", side_effect=AssertionError))
        public = self.enterContext(patch("backend.downloader.search_public_originals", return_value=([], [])))
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=wrong + [low_match]):
            with self.assertRaises(DownloadError) as error:
                download_mp3_for_track(metadata, self.output, quality_mode="strict")
            self.assertEqual(error.exception.code, ErrorCode.NATIVE_UNAVAILABLE)
            self.assertFalse(list(self.output.iterdir()))
        public.return_value = ([replace(high_match, provider="commons")], [])
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[low_match]):
            result = download_mp3_for_track(metadata, self.output, quality_mode="strict")
        self.assertEqual(result.audio_output_mode, "native")
        self.assertEqual(self.audio_hash(original), self.audio_hash(result.file_path))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])
        self.assertTrue(result.isrc_verified)

    def test_copying_a_headerless_mp3_does_not_introduce_a_529_sample_delay(self) -> None:
        source = self.make_source("legacy.mp3", "-b:a", "320k", "-write_xing", "0")
        for original in (False, True):
            with self.subTest(original=original):
                result = self.convert(str(source), f"legacy-{original}", original=original)
                self.assertEqual(self.audio_hash(source), self.audio_hash(result.file_path))
                self.assertEqual(self.audio_hash(source, "pcm_s32le"), self.audio_hash(result.file_path, "pcm_s32le"))

    def test_auto_prefers_real_source_over_fallback_and_does_not_inflate_lower_bitrate(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, "USUAN1400011", None, "example", "spotify")
        base = self.make_source("public.mp3", "-b:a", "256k")
        lower = self.make_source("lower.mp3", "-b:a", "128k")
        high = self.make_source("studio.wav", "-c:a", "pcm_s24le")
        fallback = self.make_source("stream.opus", "-b:a", "160k")
        entry = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2, "isrc": metadata.isrc,
            "audio_url": str(base), "download_authorized": True,
        }, metadata)
        self.enterContext(patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[]))
        public = self.enterContext(patch("backend.downloader.search_public_originals"))
        stream = self.enterContext(patch("backend.downloader.select_best_youtube_music_candidate",
                                        return_value=Candidate("Song", str(fallback), 2, 100)))
        for index, (sources, wanted) in enumerate((
            ([lower, base], base), ([base, high], high), ([lower], fallback), ([], fallback),
        )):
            with self.subTest(index=index):
                public.return_value = ([replace(entry, audio_url=str(source)) for source in sources], [])
                result = download_mp3_for_track(metadata, self.output, output_id=str(index), quality_mode="auto")
                self.assertEqual(result.audio_output_mode, "native" if wanted == high else "original")
                self.assertEqual(result.source_audio_bitrate_kbps, result.audio_bitrate_kbps)
                self.assertEqual(result.file_path.suffix, wanted.suffix)
                self.assertEqual(self.audio_hash(wanted), self.audio_hash(result.file_path))
        self.assertGreaterEqual(stream.call_count, 2)

    def test_auto_scans_each_source_once_and_checks_output_independently(self) -> None:
        from backend.services import audio_validation

        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        sources = [self.make_source("low.mp3", "-b:a", "128k"), self.make_source("studio.flac")]
        items = [provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2,
            "file_path": str(path), "download_authorized": True,
        }, metadata) for path in sources]
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=items), \
             patch("backend.downloader.search_personal_library", return_value=[]), \
             patch("backend.downloader.search_public_originals", side_effect=AssertionError), \
             patch.object(audio_validation, "_probe", wraps=audio_validation._probe) as probe, \
             patch.object(audio_validation, "_decoded_seconds", wraps=audio_validation._decoded_seconds) as decode:
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        scans = [call.args[0] for call in probe.call_args_list if "packet=size,duration_time" in call.args]
        decode.assert_called_once()
        staged = decode.call_args.args[0]
        self.assertEqual(staged.parent, self.output)
        self.assertCountEqual(scans, [*sources, staged])
        self.assertEqual(result.file_path.read_bytes(), sources[1].read_bytes())

    def test_auto_rejects_a_fallback_replaced_after_matching(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        source = self.make_source("candidate.mp3", "-b:a", "128k", "-metadata", "title=Song")
        replacement = self.make_source("other.mp3", "-b:a", "128k", "-metadata", "title=Live")
        item = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2,
            "file_path": str(source), "download_authorized": True,
        }, metadata)

        def replace_during_search(_):
            replacement.replace(source)
            return [], []

        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[item]), \
             patch("backend.downloader.search_personal_library", return_value=[]), \
             patch("backend.downloader.search_public_originals", side_effect=replace_during_search), \
             patch("backend.downloader._stream_attempts", return_value=[]):
            with self.assertRaises(DownloadError) as error:
                download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(error.exception.code, ErrorCode.SOURCE_UNAVAILABLE)
        self.assertTrue(error.exception.retryable)
        self.assertFalse(list(self.output.iterdir()))

    def test_auto_does_not_stop_at_256_when_a_matching_source_has_320(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        base = self.make_source("first.mp3", "-b:a", "256k")
        high = self.make_source("second.mp3", "-b:a", "320k")
        entry = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2,
            "file_path": str(base), "download_authorized": True,
        }, metadata)
        stream = Candidate("Song", str(high), 2, 100, artist="Artist")
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[entry]), \
             patch("backend.downloader.search_public_originals", return_value=([], [])), \
             patch("backend.downloader.select_best_youtube_music_candidate", return_value=stream):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(result.audio_output_mode, "native")
        self.assertEqual(result.file_path.read_bytes(), high.read_bytes())

    def test_auto_compares_independent_matching_streams_before_settling_for_low_quality(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        low = self.make_source("first.mp3", "-b:a", "96k")
        high = self.make_source("other.m4a", "-c:a", "aac", "-b:a", "192k")
        primary = Candidate("Song", str(low), 2, 100, artist="Artist", source="youtube_music")
        independent = replace(primary, url=str(high), source="soundcloud")
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[]), \
             patch("backend.downloader.search_public_originals", return_value=([], [])), \
             patch("backend.downloader.select_best_youtube_music_candidate", return_value=primary), \
             patch("backend.downloader.select_spotdl_like_youtube_music_candidate", side_effect=AssertionError("duplicate")), \
             patch("backend.downloader.select_soundcloud_candidate", return_value=independent):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(result.matched_source, "soundcloud")
        self.assertEqual(self.audio_hash(result.file_path), self.audio_hash(high))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_an_independent_lookup_failure_cannot_lose_a_verified_fallback(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        good = self.make_source("audio.mp3", "-b:a", "192k")
        primary = Candidate("Song", str(good), 2, 100, artist="Artist", source="youtube_music")
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[]), \
             patch("backend.downloader.search_public_originals", return_value=([], [])), \
             patch("backend.downloader.select_best_youtube_music_candidate", return_value=primary), \
             patch("backend.downloader.select_soundcloud_candidate", side_effect=ValueError("invalid catalog")), \
             self.assertLogs("backend.downloader", level="WARNING"):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertTrue(result.quality_search_incomplete)
        self.assertEqual(self.audio_hash(result.file_path), self.audio_hash(good))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_verified_classical_source_keeps_matching_when_file_tag_uses_number_abbreviation(self) -> None:
        metadata = TrackMetadata("Prelude 1 in C Major, BWV 846", "Johann Sebastian Bach, Kimiko Ishizaka",
                                 "Bach", 2, "USPMZ1419301", None, "example", "spotify")
        source = self.make_source("original.flac", "-metadata", "title=Prelude No. 1 in C major, BWV 846",
                                  "-metadata", "artist=Kimiko Ishizaka", "-metadata", "ISRC=USPMZ1419301")
        item = provider_match_from_manifest_item({
            "title": metadata.title, "artist": metadata.artist, "duration_seconds": 2, "isrc": metadata.isrc,
            "audio_url": str(source), "download_authorized": True,
        }, metadata)
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[item]), \
             patch("backend.downloader.search_public_originals", side_effect=AssertionError("unnecessary lookup")):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(source.read_bytes(), result.file_path.read_bytes())

    def test_native_rejects_a_different_remixer_in_catalog_or_embedded_title(self) -> None:
        metadata = TrackMetadata("Song - First Remix", "Artist", "Album", 2, "USUAN1400011", None, "link", "spotify")
        item = provider_match_from_manifest_item({
            "title": "Song (First Remix)", "artist": "Artist", "album": "Album", "duration_seconds": 2,
            "download_authorized": True, "isrc": metadata.isrc, "audio_url": "source",
        }, metadata)
        correct = self.make_source("right.mp3", "-b:a", "320k", "-metadata", "title=Song (First Remix)")
        wrong = self.make_source("wrong.mp3", "-b:a", "320k", "-metadata", "title=Song (Second Remix)")
        self.enterContext(patch("backend.downloader.search_public_originals", return_value=([], [])))
        for candidate in (replace(item, title="Song (Second Remix)", audio_url=str(correct)),
                          replace(item, audio_url=str(wrong))):
            with self.subTest(title=candidate.title), \
                 patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[candidate]):
                with self.assertRaises(DownloadError) as error:
                    download_mp3_for_track(metadata, self.output, quality_mode="strict")
                self.assertEqual(error.exception.code, ErrorCode.NATIVE_UNAVAILABLE)
                self.assertFalse(list(self.output.iterdir()))
        with patch("backend.downloader.load_authorized_provider_manifest_matches",
                   return_value=[replace(item, audio_url=str(correct))]):
            result = download_mp3_for_track(metadata, self.output, quality_mode="strict")
        self.assertEqual(result.file_path.read_bytes(), correct.read_bytes())

    def test_auto_checks_next_authorized_file_when_an_apparent_master_is_truncated(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        damaged = self.make_source("truncated.flac")
        damaged.write_bytes(damaged.read_bytes()[:damaged.stat().st_size // 2])
        good = self.make_source("good.mp3", "-b:a", "320k")
        items = [provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2, "download_authorized": True,
            "file_path": str(path),
        }, metadata) for path in (damaged, good)]
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=items), \
             self.assertLogs("backend.downloader", level="WARNING"):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(result.file_path.read_bytes(), good.read_bytes())
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_auto_retries_a_different_strict_source_after_a_download_error(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "example", "spotify")
        source = self.make_source("ok.opus", "-b:a", "160k")
        first = Candidate("Song", "https://music.youtube.com/watch?v=example1234", 2, 100, artist="Artist")
        other = replace(first, url="https://music.163.com/song?id=123", source="netease")
        attempted = []

        @contextmanager
        def serve(url, *_, **kwargs):
            attempted.append(url)
            if url == first.url:
                raise DownloadError("下载失败 HTTP 403", code=ErrorCode.SOURCE_UNAVAILABLE)
            yield source, "Song", url

        for target, value in (
            ("load_authorized_provider_manifest_matches", []), ("search_public_originals", ([], [])),
            ("select_best_youtube_music_candidate", first), ("select_spotdl_like_youtube_music_candidate", first),
            ("select_netease_candidate", other),
        ):
            self.enterContext(patch("backend.downloader." + target, return_value=value))
        with patch("backend.downloader.audio_source", serve):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(attempted, [first.url, other.url])
        self.assertEqual(result.matched_source, "netease")
        self.assertEqual(self.audio_hash(source), self.audio_hash(result.file_path))

    def test_auto_can_keep_authorized_http_opus_instead_of_a_lower_bitrate_stream(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "example", "spotify")
        opus = self.make_source("download.opus", "-b:a", "170k")
        mp3 = self.make_source("radio.mp3", "-b:a", "96k")
        entry = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2,
            "audio_url": self.serve(opus), "download_authorized": True,
        }, metadata)
        with patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[entry]), \
             patch("backend.downloader.search_public_originals", return_value=([], [])), \
             patch("backend.downloader.select_best_youtube_music_candidate", return_value=Candidate("Song", str(mp3), 2, 100)):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(result.source_audio_codec, "opus")
        self.assertEqual(self.audio_hash(opus), self.audio_hash(result.file_path))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_library_replacement_after_tag_read_uses_next_verified_source(self) -> None:
        from backend.services.audio_validation import probe_downloaded_audio

        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "link", "spotify")
        song = self.make_source("Song.flac", "-metadata", "title=Song", "-metadata", "artist=Artist",
                                "-metadata", "album=Album")
        replacement = self.make_source("other.flac")
        fallback = self.make_source("verified.mp3", "-b:a", "320k")
        item = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "duration_seconds": 2,
            "file_path": str(fallback), "download_authorized": True,
        }, metadata)

        def swap_after_read(path):
            tags = probe_downloaded_audio(path)
            replacement.replace(song)
            return tags

        with patch.dict("os.environ", {"SPTOMP3_AUTHORIZED_AUDIO_DIR": str(self.root), "DLDL_MODE": "personal"}), \
             patch("backend.providers.native.probe_downloaded_audio", side_effect=swap_after_read), \
             patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[]), \
             patch("backend.downloader.search_public_originals", return_value=([item], [])), \
             self.assertLogs("backend.downloader", level="WARNING"):
            result = download_mp3_for_track(metadata, self.output, quality_mode="strict")
        self.assertEqual(result.file_path.read_bytes(), fallback.read_bytes())

    def test_personal_library_requires_tags_and_rejects_symlinks_and_shared_requests(self) -> None:
        from backend.providers.native import search_personal_library
        from backend.jobs import download_result_to_payload
        metadata = TrackMetadata("My Song", "Artist", "Album", 2, "USUAN1400011", None, "example", "spotify")
        library = self.root / "licensed"
        (library / "Artist").mkdir(parents=True)
        def tagged(name, title="My Song", isrc="USUAN1400011", artist="Artist", album="Album"):
            return self.make_source(name, "-metadata", "title=" + title, "-metadata", "artist=" + artist,
                                    "-metadata", "album=" + album, "-metadata", "ISRC=" + isrc)

        source = tagged("licensed/Artist/01 My Song.flac")
        tagged("licensed/My Song-2.flac", isrc="USUAN0000000")
        tagged("licensed/My Song-3.flac", title="My Song (Live)")
        tagged("licensed/My Song-4.flac", artist="Different Artist")
        tagged("licensed/My Song-5.flac", album="Other", isrc="")
        tagged("licensed/USUAN1400011.flac", isrc="", album="")
        untagged = self.make_source("outside.flac")
        (library / "My Song-link.flac").symlink_to(untagged)
        with patch.dict("os.environ", {"SPTOMP3_AUTHORIZED_AUDIO_DIR": str(library), "DLDL_MODE": "personal"}):
            matches = search_personal_library(metadata)
            self.assertEqual([item.audio_url for item in matches], [str(source)])
            self.assertTrue(matches[0].isrc_verified)
            with patch("backend.downloader.search_public_originals", side_effect=AssertionError("unnecessary upload")):
                result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
            self.assertEqual(source.read_bytes(), result.file_path.read_bytes())
            self.assertNotIn(str(library), str(download_result_to_payload(result)))
            purchased = tagged("licensed/My Song-6.flac", isrc="")
            extra = [item for item in search_personal_library(metadata) if item.audio_url == str(purchased)]
            self.assertEqual(len(extra), 1)
            self.assertFalse(extra[0].isrc_verified)
            with patch.dict("os.environ", {"DLDL_MODE": "shared"}):
                self.assertEqual(search_personal_library(metadata), [])

    def test_personal_library_can_read_stream_tags_and_keeps_the_better_opus_recording(self) -> None:
        metadata = TrackMetadata("Song", "Artist", "Album", 2, "USUAN1400011", None, "link", "spotify")
        original = self.make_source("Song.opus", "-b:a", "192k", "-metadata", "title=Song",
                                    "-metadata", "artist=Artist", "-metadata", "ISRC=USUAN1400011")
        self.make_source("Song-alt.opus", "-b:a", "256k", "-metadata", "title=Song",
                         "-metadata", "artist=Artist", "-metadata", "ISRC=USUAN0000001")
        low = self.make_source("lower.mp3", "-b:a", "96k")
        with patch.dict("os.environ", {"SPTOMP3_AUTHORIZED_AUDIO_DIR": str(self.root), "DLDL_MODE": "personal"}), \
             patch("backend.downloader.load_authorized_provider_manifest_matches", return_value=[]), \
             patch("backend.downloader.search_public_originals", return_value=([], [])), \
             patch("backend.downloader.select_best_youtube_music_candidate", return_value=Candidate("Song", str(low), 2, 100)):
            result = download_mp3_for_track(metadata, self.output, quality_mode="auto")
        self.assertEqual(result.matched_source, "provider_library")
        self.assertTrue(result.isrc_verified)
        self.assertEqual(self.audio_hash(result.file_path), self.audio_hash(original))
        self.assertEqual(self.audio_hash(result.file_path, "pcm_s32le"), self.audio_hash(original, "pcm_s32le"))

    def test_smart_mp3_preserves_vbr_audio_packets_locally_and_over_http(self) -> None:
        source = self.make_source("source.mp3", "-c:a", "libmp3lame", "-q:a", "3")
        original = hashlib.sha256(source.read_bytes()).digest()
        expected = self.audio_hash(source)
        for name, url in [("local", str(source)), ("remote", self.serve(source))]:
            with self.subTest(name=name):
                result = self.convert(url, name)
                self.assertEqual(self.audio_hash(result.file_path), expected)
                self.assertEqual(result.source_audio_codec, "mp3")
                self.assertEqual(result.audio_output_mode, "copy")
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), original)
        self.assertEqual(sorted(p.name for p in self.output.iterdir()), ["local.mp3", "remote.mp3"])

    def test_remote_mp3_respects_manual_conversion(self) -> None:
        source = self.make_source("source.mp3", "-b:a", "192k", "-ar", "44100")
        result = self.convert(self.serve(source), "manual", 128, 48_000)
        self.assertEqual((result.audio_bitrate_kbps, result.audio_sample_rate_hz), (128, 48_000))
        self.assertEqual((result.source_audio_bitrate_kbps, result.source_audio_sample_rate_hz), (192, 44_100))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_matching_manual_settings_do_not_recompress_mp3(self) -> None:
        source = self.make_source("source.mp3", "-b:a", "192k", "-ar", "44100")
        result = self.convert(str(source), "manual", 192, 44_100)
        self.assertEqual(result.audio_output_mode, "copy")
        self.assertEqual(self.audio_hash(source), self.audio_hash(result.file_path))

    def test_multi_format_download_selects_and_copies_high_rate_aac(self) -> None:
        high = self.make_source("high.m4a", "-c:a", "aac", "-b:a", "256k")
        low = self.make_source("low.webm", "-c:a", "libopus", "-b:a", "128k")
        high_url = self.serve(high)
        low_url = high_url.replace(high.name, low.name)

        def extract(ydl, url, download):
            # Supply only the catalog response. yt-dlp still selects and fetches the real HTTP stream.
            return ydl.process_ie_result({
                "id": "recording", "title": "Song", "extractor": "fixture",
                "extractor_key": "Fixture", "webpage_url": url,
                "formats": [
                    dict(format_id="low", url=low_url, vcodec="none", acodec="opus", abr=128),
                    dict(format_id="high", url=high_url, vcodec="none", acodec="mp4a.40.2", abr=256),
                ],
            }, download=download)

        with patch.object(YoutubeDL, "extract_info", extract):
            result = self.convert("https://example.org/recording", "multi", original=True)
        self.assertEqual(result.source_audio_codec, "aac")
        self.assertEqual(self.audio_hash(result.file_path), self.audio_hash(high))
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_remote_aac_without_advertised_specs_uses_actual_stream(self) -> None:
        source = self.make_source("source.m4a", "-c:a", "aac", "-b:a", "128k", "-ar", "48000")
        result = self.convert(self.serve(source), "smart")
        self.assertEqual((result.audio_bitrate_kbps, result.audio_sample_rate_hz), (320, 48_000))
        self.assertEqual((result.source_audio_codec, result.source_audio_sample_rate_hz), ("aac", 48_000))
        self.assertLess(result.source_audio_bitrate_kbps, 160)
        self.assertEqual(list(self.output.iterdir()), [result.file_path])

    def test_equal_matches_use_actual_local_codec_and_bitrate(self) -> None:
        low = self.make_source("first.m4a", "-c:a", "aac", "-b:a", "96k")
        high = self.make_source("second.m4a", "-c:a", "aac", "-b:a", "256k")
        lossless = self.make_source("third.m4a", "-c:a", "alac")
        metadata = TrackMetadata("Song", "Artist", "Album", 2, None, None, "test", "spotify")
        match = provider_match_from_manifest_item({
            "title": "Song", "artist": "Artist", "album": "Album", "duration_seconds": 2,
            "file_path": str(low), "download_authorized": True,
        }, metadata)
        candidates = [match]
        for source in (high, lossless):
            with self.subTest(source=source.name):
                candidates.append(replace(match, audio_url=str(source)))
                result = select_authorized_provider_candidate(metadata, tuple(candidates))
                self.assertEqual(result.candidate.url, str(source))

    def test_same_codec_without_header_bitrate_compares_actual_audio(self) -> None:
        metadata = TrackMetadata("Song", "Artist", None, 2, None, None, "test", "spotify")
        matches = []
        for bitrate in ("48k", "160k"):
            source = self.make_source(f"{bitrate}.webm", "-c:a", "libopus", "-b:a", bitrate)
            matches.append(provider_match_from_manifest_item({
                "title": "Song", "artist": "Artist", "duration_seconds": 2,
                "file_path": str(source), "download_authorized": True,
            }, metadata))
        result = select_authorized_provider_candidate(metadata, tuple(matches))
        self.assertEqual(result.candidate.url, matches[1].audio_url)

    def test_original_audio_preserves_packets_and_decoded_samples(self) -> None:
        for suffix, options, expected in (
            ("m4a", ["-c:a", "aac"], ".m4a"),
            ("webm", ["-c:a", "libopus"], ".webm"),
            ("ogg", ["-c:a", "vorbis", "-strict", "experimental"], ".ogg"),
            ("flac", ["-c:a", "flac", "-ar", "96000", "-sample_fmt", "s32"], ".flac"),
            ("wav", ["-c:a", "pcm_s16le"], ".wav"),
            ("aiff", ["-c:a", "pcm_s24be"], ".aiff"),
        ):
            with self.subTest(suffix=suffix):
                source = self.make_source(f"source.{suffix}", *options)
                result = self.convert(self.serve(source), f"track-{suffix}", original=True)
                self.assertEqual(result.file_path.suffix, expected)
                self.assertEqual(result.audio_output_mode, "original")
                self.assertEqual(result.audio_bitrate_kbps, result.source_audio_bitrate_kbps)
                self.assertEqual(result.source_audio_channels, 2)
                if suffix == "flac":
                    self.assertEqual(result.source_audio_bit_depth, 24)
                    self.assertEqual(result.audio_sample_rate_hz, 96_000)
                if suffix == "wav":
                    self.assertEqual(result.source_audio_bit_depth, 16)
                self.assertEqual(self.audio_hash(result.file_path), self.audio_hash(source))
                self.assertEqual(self.audio_hash(result.file_path, "pcm_s32le"), self.audio_hash(source, "pcm_s32le"))

    def test_copy_rejects_truncated_flac_with_full_duration_header(self) -> None:
        source = self.make_source("cut.flac", "-c:a", "flac")
        source.write_bytes(source.read_bytes()[:source.stat().st_size // 2])
        with self.assertRaises(DownloadError):
            self.convert(str(source), "truncated", original=True)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_unsupported_original_does_not_silently_produce_an_mp3(self) -> None:
        source = self.make_source("source.ac3", "-c:a", "ac3")
        with self.assertRaises(DownloadError) as raised:
            self.convert(str(source), "unsupported", original=True)
        self.assertEqual(raised.exception.code, ErrorCode.ORIGINAL_UNSUPPORTED)
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(self.convert(str(source), "retry").file_path.suffix, ".mp3")

    def test_embedded_art_survives_when_no_external_cover_is_available(self) -> None:
        source = self.make_source(
            "cover.flac", "-f", "lavfi", "-i", "color=c=blue:s=64x64:d=0.04",
            "-map", "0:a", "-map", "1:v", "-c:a", "flac", "-c:v", "mjpeg", "-disposition:v", "attached_pic",
        )
        for original in (True, False):
            with self.subTest(original=original):
                result = self.convert(str(source), "track", original=original)
                self.assertTrue(result.cover_embedded)
                stream = subprocess.check_output([
                    "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                    "stream_disposition=attached_pic", "-of", "csv=p=0", str(result.file_path),
                ], timeout=20)
                self.assertEqual(stream.strip(), b"1")


if __name__ == "__main__":
    unittest.main()
