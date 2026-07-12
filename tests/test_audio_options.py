import unittest

from backend.download import choose_audio_output_options, normalize_audio_output_options
from backend.models import DownloadError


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

    def test_smart_mode_uses_reported_source_quality(self) -> None:
        self.assertEqual(choose_audio_output_options(0, 0, 128, 48_000), (128, 48_000, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, 190, 44_100), (192, 44_100, "smart"))
        self.assertEqual(choose_audio_output_options(0, 0, None, None), (320, 44_100, "smart"))

    def test_manual_mode_can_downsize_high_quality_source(self) -> None:
        self.assertEqual(choose_audio_output_options(128, 44_100, 320, 48_000), (128, 44_100, "manual"))


if __name__ == "__main__":
    unittest.main()
