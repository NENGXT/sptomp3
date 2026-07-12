from __future__ import annotations

import argparse
import csv
import json
import random
import signal
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class SpotdlSearchResult:
    index: int
    ok: bool
    track_id: str
    spotify_url: str
    playlist: str
    title: str
    artist: str
    duration_seconds: int | None
    isrc: str | None
    spotdl_url: str | None = None
    elapsed_seconds: float | None = None
    error: str | None = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare spotDL search coverage using an existing SPtoMP3 dry-run CSV.")
    parser.add_argument("--input", required=True, help="SPtoMP3 dry-run CSV containing Spotify metadata.")
    parser.add_argument("--limit", type=int, default=0, help="Limit rows after filtering. 0 means all rows.")
    parser.add_argument("--seed", type=int, default=20260708, help="Random seed when --limit is used.")
    parser.add_argument("--per-track-timeout", type=float, default=60.0, help="Seconds before one spotDL search is marked as timeout.")
    parser.add_argument("--attempts", type=int, default=2, help="Search attempts per track before marking failure.")
    parser.add_argument(
        "--skip-view-ranking",
        action="store_true",
        help="Skip spotDL's slow yt-dlp view-count tie breaker. Search and matching rules still come from spotDL.",
    )
    parser.add_argument("--output", required=True, help="CSV output path.")
    parser.add_argument("--summary", required=True, help="JSON summary output path.")
    return parser.parse_args()


def load_rows(path: Path, limit: int, seed: int) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = [
            row
            for row in csv.DictReader(fh)
            if row.get("title") and row.get("artist") and row.get("duration_seconds")
        ]
    if limit and len(rows) > limit:
        random.Random(seed).shuffle(rows)
        rows = rows[:limit]
    return rows


def int_or_zero(value: str | None) -> int:
    try:
        return int(float(value or 0))
    except ValueError:
        return 0


def optional_int(value: str | None) -> int | None:
    parsed = int_or_zero(value)
    return parsed or None


def split_artists(value: str) -> list[str]:
    artists = [part.strip() for part in value.split(",") if part.strip()]
    return artists or [value.strip()]


def make_spotdl_song(row: dict[str, str]):
    from spotdl.types.song import Song

    return Song.from_missing_data(
        name=row["title"],
        artists=split_artists(row["artist"]),
        artist=row["artist"],
        album_name=row.get("album") or "",
        album_artist=row["artist"],
        duration=int_or_zero(row.get("duration_seconds")),
        url=row.get("spotify_url") or "",
        isrc=row.get("isrc") or None,
        cover_url=None,
    )


class SearchTimeoutError(TimeoutError):
    pass


@contextmanager
def timeout_after(seconds: float):
    def _raise_timeout(_signum, _frame) -> None:
        raise SearchTimeoutError(f"spotDL search exceeded {seconds:.1f} seconds")

    previous_handler = signal.getsignal(signal.SIGALRM)
    signal.signal(signal.SIGALRM, _raise_timeout)
    signal.setitimer(signal.ITIMER_REAL, max(seconds, 1.0))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def search_with_retries(downloader, song, attempts: int, per_track_timeout: float) -> str:
    last_exc: Exception | None = None
    for attempt in range(max(attempts, 1)):
        try:
            with timeout_after(per_track_timeout):
                return downloader.search(song)
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(1.5)
    assert last_exc is not None
    raise last_exc


def disable_spotdl_view_ranking(downloader) -> None:
    for provider in getattr(downloader, "audio_providers", []):
        provider.get_views = lambda _url: 0


def run_search(
    rows: list[dict[str, str]],
    attempts: int,
    per_track_timeout: float,
    skip_view_ranking: bool,
) -> list[SpotdlSearchResult]:
    from spotdl.download.downloader import Downloader

    downloader = Downloader(settings={"lyrics_providers": [], "threads": 1, "simple_tui": True})
    if skip_view_ranking:
        disable_spotdl_view_ranking(downloader)
    results: list[SpotdlSearchResult] = []
    for index, row in enumerate(rows, start=1):
        started = time.perf_counter()
        track_id = row.get("track_id") or ""
        title = row.get("title") or ""
        try:
            song = make_spotdl_song(row)
            url = search_with_retries(downloader, song, attempts, per_track_timeout)
            result = SpotdlSearchResult(
                index=index,
                ok=bool(url),
                track_id=track_id,
                spotify_url=row.get("spotify_url") or "",
                playlist=row.get("playlist") or "",
                title=title,
                artist=row.get("artist") or "",
                duration_seconds=optional_int(row.get("duration_seconds")),
                isrc=row.get("isrc") or None,
                spotdl_url=url or None,
                elapsed_seconds=round(time.perf_counter() - started, 3),
                error=None if url else "spotDL returned no URL",
            )
        except Exception as exc:
            result = SpotdlSearchResult(
                index=index,
                ok=False,
                track_id=track_id,
                spotify_url=row.get("spotify_url") or "",
                playlist=row.get("playlist") or "",
                title=title,
                artist=row.get("artist") or "",
                duration_seconds=optional_int(row.get("duration_seconds")),
                isrc=row.get("isrc") or None,
                elapsed_seconds=round(time.perf_counter() - started, 3),
                error=f"{type(exc).__name__}: {exc}",
            )
        results.append(result)
        status = "OK" if result.ok else "FAIL"
        print(f"[{index}/{len(rows)}] {status} {result.title} ({result.elapsed_seconds}s)", flush=True)
    return results


def write_outputs(results: list[SpotdlSearchResult], output_path: Path, summary_path: Path) -> dict:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(SpotdlSearchResult.__dataclass_fields__))
        writer.writeheader()
        for result in results:
            writer.writerow(asdict(result))

    total = len(results)
    ok = sum(1 for item in results if item.ok)
    by_error: dict[str, int] = {}
    for result in results:
        if not result.ok:
            key = (result.error or "unknown").split("\n", 1)[0][:180]
            by_error[key] = by_error.get(key, 0) + 1
    summary = {
        "total": total,
        "ok": ok,
        "failures": total - ok,
        "success_rate": round(ok / total, 4) if total else 0,
        "top_errors": sorted(by_error.items(), key=lambda item: item[1], reverse=True)[:20],
    }
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main() -> None:
    args = parse_args()
    rows = load_rows(Path(args.input), args.limit, args.seed)
    if not rows:
        raise SystemExit("No rows with title, artist, and duration were found.")
    results = run_search(rows, args.attempts, args.per_track_timeout, args.skip_view_ranking)
    summary = write_outputs(results, Path(args.output), Path(args.summary))
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    sys.exit(main())
