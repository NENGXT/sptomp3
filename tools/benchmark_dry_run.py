from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
import sys
from typing import Iterable

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.downloader import (
    DownloadError,
    artist_matches,
    build_search_query,
    ensure_strict_metadata,
    fetch_spotify_metadata,
    normalize_title_for_match,
    request_spotify_anonymous_token,
    select_best_audio_candidate,
)


SPOTIFY_TRACK_RE = re.compile(r"(?:open\.spotify\.com/track/|spotify:track:)([A-Za-z0-9]{22})")

DEFAULT_PLAYLISTS = {
    "todays_top_hits": "37i9dQZF1DXcBWIGoYBM5M",
    "global_top_50": "37i9dQZEVXbMDoHDwVN2tF",
    "usa_top_50": "37i9dQZEVXbLRQDuF5jeBp",
    "rap_caviar": "37i9dQZF1DX0XUsuxWHRQd",
    "viva_latino": "37i9dQZF1DX10zKzsJ2jva",
    "mint": "37i9dQZF1DX4dyzvuaRJ0n",
    "hot_country": "37i9dQZF1DX1lVhptIYRda",
    "rock_this": "37i9dQZF1DXcF6B6QPhFDv",
    "all_out_80s": "37i9dQZF1DX4UtSsGT1Sbe",
    "jazz_classics": "37i9dQZF1DXbITWG1ZJKYt",
    "lofi_beats": "37i9dQZF1DWWQRwui0ExPn",
    "k_pop_on": "37i9dQZF1DX9tPFwDMOaN1",
    "j_pop": "37i9dQZF1DXdbRLJPSmnyq",
}


@dataclass
class TrialResult:
    index: int
    ok: bool
    track_id: str
    spotify_url: str
    playlist: str
    title: str | None = None
    artist: str | None = None
    duration_seconds: int | None = None
    isrc: str | None = None
    metadata_source: str | None = None
    matched_source: str | None = None
    matched_title: str | None = None
    matched_artist: str | None = None
    matched_duration_seconds: int | None = None
    matched_video_type: str | None = None
    confidence: str | None = None
    confidence_reason: str | None = None
    duration_delta_seconds: int | None = None
    provider_matches: str | None = None
    downloadable_provider_matches: str | None = None
    source_url: str | None = None
    elapsed_seconds: float | None = None
    error: str | None = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dry-run SPtoMP3 matching across Spotify playlist samples.")
    parser.add_argument("--limit", type=int, default=300, help="Number of tracks to test after de-duplication.")
    parser.add_argument("--seed", type=int, default=20260708, help="Random seed for reproducible sampling.")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent dry-run workers.")
    parser.add_argument("--per-track-timeout", type=float, default=75.0, help="Seconds before one track is marked as timeout.")
    parser.add_argument("--output", default="reports/spotify_dry_run_results.csv", help="CSV output path.")
    parser.add_argument("--summary", default="reports/spotify_dry_run_summary.json", help="JSON summary output path.")
    parser.add_argument(
        "--discover-spotify-profile",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Automatically discover public playlists from Spotify's official profile (default: enabled).",
    )
    parser.add_argument(
        "--sampling-mode",
        choices=("balanced", "random"),
        default="balanced",
        help="balanced takes turns across playlists so large mainstream playlists do not dominate.",
    )
    parser.add_argument(
        "--max-discovered-playlists",
        type=int,
        default=250,
        help="Maximum playlists to read from the Spotify official profile when discovery is enabled.",
    )
    parser.add_argument(
        "--playlist",
        action="append",
        default=[],
        help="Extra playlist id or URL. Can be passed multiple times.",
    )
    return parser.parse_args()


def select_sample(
    pool: list[tuple[str, str]],
    limit: int,
    seed: int,
    sampling_mode: str = "balanced",
) -> list[tuple[str, str]]:
    wanted = max(limit, 0)
    if wanted == 0:
        return []
    rng = random.Random(seed)
    if sampling_mode == "random":
        shuffled = list(pool)
        rng.shuffle(shuffled)
        return shuffled[:wanted]

    by_playlist: dict[str, list[tuple[str, str]]] = {}
    for item in pool:
        by_playlist.setdefault(item[1], []).append(item)
    playlist_names = list(by_playlist)
    rng.shuffle(playlist_names)
    for items in by_playlist.values():
        rng.shuffle(items)

    selected: list[tuple[str, str]] = []
    while playlist_names and len(selected) < wanted:
        next_round = []
        for playlist in playlist_names:
            items = by_playlist[playlist]
            if items:
                selected.append(items.pop())
                if len(selected) >= wanted:
                    break
            if items:
                next_round.append(playlist)
        playlist_names = next_round
    return selected


def classify_match_confidence(metadata, selection) -> tuple[str, str, int | None]:
    candidate = selection.candidate
    duration_delta = None
    if metadata.duration_seconds is not None and candidate.duration_seconds is not None:
        duration_delta = abs(metadata.duration_seconds - candidate.duration_seconds)

    if selection.isrc_verified:
        return "high", "ISRC verified", duration_delta
    if candidate.source == "songlink_youtube_music":
        return "high", "song.link exact YouTube Music mapping", duration_delta
    if candidate.source.startswith("provider_"):
        return "high", "authorized provider strict metadata match", duration_delta
    if candidate.source == "youtube_music" and candidate.video_type == "MUSIC_VIDEO_TYPE_ATV":
        title_exact = normalize_title_for_match(metadata.title) == normalize_title_for_match(candidate.title)
        artist_exact = bool(metadata.artist and candidate.artist and artist_matches(metadata.artist, candidate.artist))
        if title_exact and artist_exact and duration_delta is not None and duration_delta <= 2:
            return "high", "official music entry with exact title, artist and duration", duration_delta
        return "medium", "official music entry accepted by strict matcher", duration_delta
    if candidate.source == "netease":
        return "medium", "structured NetEase catalog match", duration_delta
    return "fallback", f"strict fallback source: {candidate.source}", duration_delta


async def fetch_playlist_track_ids(client: httpx.AsyncClient, playlist_id: str) -> list[str]:
    url = f"https://open.spotify.com/playlist/{playlist_id}"
    response = await client.get(url)
    response.raise_for_status()
    return sorted(set(SPOTIFY_TRACK_RE.findall(response.text)))


async def fetch_spclient_playlist_track_ids(client: httpx.AsyncClient, playlist_id: str) -> list[str]:
    url = f"https://spclient.wg.spotify.com/playlist/v2/playlist/{playlist_id}"
    response = await client.get(url)
    response.raise_for_status()
    data: dict = response.json()
    items = data.get("contents", {}).get("items") if isinstance(data.get("contents"), dict) else None
    if not isinstance(items, list):
        return []
    track_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        uri = str(item.get("uri") or "")
        match = re.search(r"spotify:track:([A-Za-z0-9]{22})", uri)
        if match:
            track_ids.add(match.group(1))
    return sorted(track_ids)


async def discover_spotify_profile_playlists(client: httpx.AsyncClient, max_playlists: int) -> dict[str, str]:
    discovered: dict[str, str] = {}
    limit = 100
    for offset in range(0, max(max_playlists, 0), limit):
        response = await client.get(
            "https://spclient.wg.spotify.com/user-profile-view/v3/profile/spotify/playlists",
            params={"offset": offset, "limit": min(limit, max_playlists - offset)},
        )
        response.raise_for_status()
        data: dict = response.json()
        playlists = data.get("public_playlists")
        if not isinstance(playlists, list) or not playlists:
            break
        for item in playlists:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "")
            match = re.search(r"spotify:playlist:([A-Za-z0-9]+)", uri)
            if not match:
                continue
            name = str(item.get("name") or match.group(1))
            key = "spotify_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]
            if key in discovered:
                key = f"{key}_{len(discovered) + 1}"
            discovered[key] = match.group(1)
        if len(discovered) >= max_playlists:
            break
    return dict(list(discovered.items())[:max_playlists])


def normalize_playlist_id(value: str) -> str:
    match = re.search(r"playlist/([A-Za-z0-9]+)", value)
    if match:
        return match.group(1)
    return value.strip()


async def collect_track_pool(
    extra_playlists: Iterable[str],
    discover_spotify_profile: bool = False,
    max_discovered_playlists: int = 250,
) -> list[tuple[str, str]]:
    playlists = dict(DEFAULT_PLAYLISTS)
    for idx, value in enumerate(extra_playlists, start=1):
        playlist_id = normalize_playlist_id(value)
        if playlist_id:
            playlists[f"extra_{idx}"] = playlist_id

    headers = {"user-agent": "Mozilla/5.0", "accept": "application/json", "accept-encoding": "identity"}
    try:
        token = await request_spotify_anonymous_token()
    except Exception:
        token = None
    if token:
        headers["authorization"] = f"Bearer {token}"

    pool: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers=headers) as client:
        if discover_spotify_profile and token:
            try:
                discovered = await discover_spotify_profile_playlists(client, max_discovered_playlists)
                print(f"[discover] spotify profile playlists={len(discovered)}")
                playlists.update(discovered)
            except Exception as exc:
                print(f"[discover] spotify profile failed: {exc}")
        for name, playlist_id in playlists.items():
            try:
                track_ids = await fetch_spclient_playlist_track_ids(client, playlist_id) if token else []
                if not track_ids:
                    track_ids = await fetch_playlist_track_ids(client, playlist_id)
            except Exception as exc:
                print(f"[playlist] {name}: failed: {exc}")
                continue
            print(f"[playlist] {name}: {len(track_ids)} tracks")
            for track_id in track_ids:
                pool.setdefault(track_id, name)

    return [(track_id, playlist) for track_id, playlist in pool.items()]


async def dry_run_one(index: int, track_id: str, playlist: str) -> TrialResult:
    started = time.perf_counter()
    spotify_url = f"https://open.spotify.com/track/{track_id}"
    metadata = None
    try:
        metadata = await fetch_spotify_metadata(spotify_url)
        ensure_strict_metadata(metadata)
        query = build_search_query(metadata)
        selection = await asyncio.to_thread(select_best_audio_candidate, metadata, query)
        candidate = selection.candidate
        confidence, confidence_reason, duration_delta = classify_match_confidence(metadata, selection)
        provider_matches = ";".join(item.provider for item in selection.provider_matches) or None
        downloadable_provider_matches = ";".join(
            item.provider for item in selection.provider_matches if item.download_allowed and item.audio_url and item.preview_seconds is None
        ) or None
        return TrialResult(
            index=index,
            ok=True,
            track_id=track_id,
            spotify_url=spotify_url,
            playlist=playlist,
            title=metadata.title,
            artist=metadata.artist,
            duration_seconds=metadata.duration_seconds,
            isrc=metadata.isrc,
            metadata_source=metadata.metadata_source,
            matched_source=candidate.source,
            matched_title=candidate.title,
            matched_artist=candidate.artist,
            matched_duration_seconds=candidate.duration_seconds,
            matched_video_type=candidate.video_type,
            confidence=confidence,
            confidence_reason=confidence_reason,
            duration_delta_seconds=duration_delta,
            provider_matches=provider_matches,
            downloadable_provider_matches=downloadable_provider_matches,
            source_url=candidate.url,
            elapsed_seconds=round(time.perf_counter() - started, 3),
        )
    except Exception as exc:
        error = str(exc)
        if not isinstance(exc, DownloadError):
            error = f"{type(exc).__name__}: {error}"
        return TrialResult(
            index=index,
            ok=False,
            track_id=track_id,
            spotify_url=spotify_url,
            playlist=playlist,
            title=metadata.title if metadata else None,
            artist=metadata.artist if metadata else None,
            duration_seconds=metadata.duration_seconds if metadata else None,
            isrc=metadata.isrc if metadata else None,
            metadata_source=metadata.metadata_source if metadata else None,
            elapsed_seconds=round(time.perf_counter() - started, 3),
            error=error,
        )


async def run_trials(sample: list[tuple[str, str]], workers: int, per_track_timeout: float) -> list[TrialResult]:
    queue: asyncio.Queue[tuple[int, str, str] | None] = asyncio.Queue()
    for index, (track_id, playlist) in enumerate(sample, start=1):
        queue.put_nowait((index, track_id, playlist))
    for _ in range(workers):
        queue.put_nowait(None)

    results: list[TrialResult] = []
    lock = asyncio.Lock()

    async def worker() -> None:
        while True:
            item = await queue.get()
            if item is None:
                return
            index, track_id, playlist = item
            try:
                result = await asyncio.wait_for(
                    dry_run_one(index, track_id, playlist),
                    timeout=max(per_track_timeout, 1.0),
                )
            except TimeoutError:
                result = TrialResult(
                    index=index,
                    ok=False,
                    track_id=track_id,
                    spotify_url=f"https://open.spotify.com/track/{track_id}",
                    playlist=playlist,
                    elapsed_seconds=round(per_track_timeout, 3),
                    error=f"TimeoutError: 单首测试超过 {per_track_timeout:.1f} 秒",
                )
            async with lock:
                results.append(result)
                status = "OK" if result.ok else "FAIL"
                label = result.title or track_id
                print(f"[{index}/{len(sample)}] {status} {label} ({result.elapsed_seconds}s)", flush=True)

    await asyncio.gather(*(worker() for _ in range(max(workers, 1))))
    return sorted(results, key=lambda item: item.index)


def write_outputs(results: list[TrialResult], output_path: Path, summary_path: Path) -> dict:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(asdict(results[0]).keys()) if results else list(TrialResult.__dataclass_fields__))
        writer.writeheader()
        for result in results:
            writer.writerow(asdict(result))

    total = len(results)
    ok_count = sum(1 for item in results if item.ok)
    failures = total - ok_count
    by_source: dict[str, int] = {}
    by_confidence: dict[str, int] = {}
    by_error: dict[str, int] = {}
    for item in results:
        if item.ok:
            by_source[item.matched_source or "unknown"] = by_source.get(item.matched_source or "unknown", 0) + 1
            by_confidence[item.confidence or "unknown"] = by_confidence.get(item.confidence or "unknown", 0) + 1
        else:
            key = (item.error or "unknown").split("\n", 1)[0][:180]
            by_error[key] = by_error.get(key, 0) + 1

    summary = {
        "total": total,
        "ok": ok_count,
        "failures": failures,
        "success_rate": round(ok_count / total, 4) if total else 0,
        "coverage_rate": round(ok_count / total, 4) if total else 0,
        "high_confidence_count": by_confidence.get("high", 0),
        "high_confidence_rate": round(by_confidence.get("high", 0) / total, 4) if total else 0,
        "high_confidence_share_of_matches": round(by_confidence.get("high", 0) / ok_count, 4) if ok_count else 0,
        "by_matched_source": by_source,
        "by_confidence": by_confidence,
        "top_errors": sorted(by_error.items(), key=lambda item: item[1], reverse=True)[:20],
    }
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


async def main() -> None:
    args = parse_args()
    pool = await collect_track_pool(args.playlist, args.discover_spotify_profile, args.max_discovered_playlists)
    sample = select_sample(pool, args.limit, args.seed, args.sampling_mode)
    if not sample:
        raise SystemExit("No Spotify tracks collected.")

    playlist_count = len({playlist for _, playlist in sample})
    print(
        f"[sample] pool={len(pool)} limit={args.limit} selected={len(sample)} "
        f"playlists={playlist_count} mode={args.sampling_mode} seed={args.seed}",
        flush=True,
    )
    results = await run_trials(sample, args.workers, args.per_track_timeout)
    summary = write_outputs(results, Path(args.output), Path(args.summary))
    print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
