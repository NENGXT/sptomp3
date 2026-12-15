from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .downloader import download_mp3_for_track, fetch_track_metadata, validate_music_track_url, validate_spotify_track_url_or_none
from .errors import public_error_message
from .models import DownloadError


async def main() -> None:
    parser = argparse.ArgumentParser(description="Match a track link and save an MP3 or the original audio stream.")
    parser.add_argument("track_url", help="Music track URL, for example Spotify / NetEase / YouTube Music / Deezer.")
    parser.add_argument("--query", help="Override the search query sent to yt-dlp.")
    parser.add_argument("--out", default="downloads", help="Output directory. Default: downloads")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--original", action="store_true", help="Keep the matched audio codec at any bitrate.")
    mode.add_argument("--native", action="store_true", help="Require a 320 kbps MP3 or lossless original, with no fallback.")
    mode.add_argument("--mp3", action="store_true", help="Allow MP3 conversion (default for other platforms).")
    args = parser.parse_args()

    track_url = validate_music_track_url(args.track_url)
    metadata = await fetch_track_metadata(track_url)
    automatic = validate_spotify_track_url_or_none(track_url) and not args.mp3
    quality_mode = "strict" if args.native else "auto" if automatic else "standard"
    result = download_mp3_for_track(metadata, Path(args.out), args.query, keep_original=args.original, quality_mode=quality_mode)

    print(f"Title: {result.title}")
    if result.artist:
        print(f"Artist: {result.artist}")
    if result.isrc:
        print(f"ISRC: {result.isrc}")
    if result.match_score is not None:
        print(f"Match score: {result.match_score}")
    if result.provider_matches:
        print("Provider matches:")
        for item in result.provider_matches:
            status = "downloadable" if item.get("download_allowed") and not item.get("preview_seconds") else "verification-only"
            print(f"  - {item.get('provider')}: {status} / {item.get('title')}")
    print(f"Matched source: {result.source_title}")
    source = [result.source_audio_codec or "unknown codec"]
    if result.source_audio_bit_depth:
        source.append(f"{result.source_audio_bit_depth} bit")
    if result.source_audio_channels:
        source.append(f"{result.source_audio_channels} channels")
    if result.source_audio_bitrate_kbps:
        source.append(f"{result.source_audio_bitrate_kbps} kbps")
    if result.source_audio_sample_rate_hz:
        source.append(f"{result.source_audio_sample_rate_hz} Hz")
    print(f"Source audio: {', '.join(source)}")
    if result.audio_output_mode == "native":
        print("Original file verified by SHA-256 and full decode.")
    elif quality_mode == "auto":
        if result.quality_search_incomplete:
            print("Some sources were unavailable. Kept the matching audio stream.")
        else:
            print("No matching 320 kbps MP3 or lossless original found. Kept the matching audio stream.")
    if result.audio_output_mode in {"original", "copy", "native"}:
        print(f"Output: {result.file_path.suffix[1:].upper()}, no re-encoding")
    else:
        print(f"Output: MP3, {result.audio_bitrate_kbps} kbps, {result.audio_sample_rate_hz} Hz")
    print(f"Saved: {result.file_path}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except DownloadError as exc:
        raise SystemExit(f"{exc.code.value} - {public_error_message(exc.code)}") from None
