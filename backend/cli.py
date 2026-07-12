from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .downloader import download_mp3_for_track, fetch_track_metadata, validate_music_track_url


async def main() -> None:
    parser = argparse.ArgumentParser(description="Download an MP3 by using a music-platform track URL as metadata.")
    parser.add_argument("track_url", help="Music track URL, for example Spotify / NetEase / YouTube Music / Deezer.")
    parser.add_argument("--query", help="Override the search query sent to yt-dlp.")
    parser.add_argument("--out", default="downloads", help="Output directory. Default: downloads")
    args = parser.parse_args()

    track_url = validate_music_track_url(args.track_url)
    metadata = await fetch_track_metadata(track_url)
    result = download_mp3_for_track(metadata, Path(args.out), args.query)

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
    print(f"Saved: {result.file_path}")


if __name__ == "__main__":
    asyncio.run(main())
