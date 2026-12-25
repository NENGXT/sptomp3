from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
from math import exp
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
import requests
from rapidfuzz import fuzz
from yt_dlp import YoutubeDL
from ytmusicapi import YTMusic

from .download import (
    DEFAULT_AUDIO_BITRATE_KBPS,
    DEFAULT_AUDIO_SAMPLE_RATE_HZ,
    DOWNLOAD_TOTAL_TIMEOUT_SECONDS,
    audio_source,
    download_mp3_from_local_file,
    download_mp3_from_url,
    ensure_runtime_dependencies,
    is_lossless_codec,
    normalize_audio_output_options,
    original_file,
    output_job_tag,
    resolve_local_audio_path,
)
from .errors import ErrorCode
from .models import Candidate, DownloadError, DownloadResult, ProviderMatch, Selection, TrackMetadata
from .providers import ProviderAttempt, run_provider_attempts
from .providers.native import (
    NETEASE_SEARCH_ENDPOINT, netease_download_allowed, same_recording_title, search_personal_library, search_public_originals,
)
from .services.audio_validation import SourceAudioProbes, require_native_quality, validate_downloaded_audio
from .text_matching import artist_matches, normalize_for_match, normalized_tokens, split_artist_names


SPOTIFY_TRACK_RE = re.compile(r"https?://open\.spotify\.com/(?:intl-[a-z]{2}/)?track/[A-Za-z0-9]+")
SPOTIFY_TRACK_ID_RE = re.compile(r"(?:track/|spotify:track:)?([A-Za-z0-9]{22})")
HTTP_URL_RE = re.compile(r"https?://[^\s]+")
NETEASE_TRACK_RE = re.compile(r"https?://(?:y\.)?music\.163\.com/(?:[#m]/)?song\?.*?\bid=(?P<id>[0-9]+)")
TRUSTED_METADATA_SOURCES = {"spotify", "netease", "youtube_music", "songlink"}
SPOTIFY_TOTP_SECRET = "GM3TMMJTGYZTQNZVGM4DINJZHA4TGOBYGMZTCMRTGEYDSMJRHE4TEOBUG4YTCMRUGQ4DQOJUGQYTAMRRGA2TCMJSHE3TCMBY"
SPOTIFY_TOTP_VERSION = "61"
SPOTIFY_BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
NETEASE_SUGGEST_ENDPOINT = "https://music.163.com/api/search/suggest/web"
HTTP_METADATA_TIMEOUT = 8
HTTP_FALLBACK_TIMEOUT = 4
YTMUSIC_SEARCH_TIMEOUT = 4
YTDLP_SEARCH_TIMEOUT = 4
EXACT_TITLE_SCORE = 500
ARTIST_SCORE = 260
ALBUM_SCORE = 80
CLOSE_DURATION_SCORE = 180
MAX_STRUCTURED_SCORE = EXACT_TITLE_SCORE + ARTIST_SCORE + ALBUM_SCORE + CLOSE_DURATION_SCORE
SPOTIFY_TOKEN_CACHE_SECONDS = 30 * 60
_SPOTIFY_TOKEN_CACHE: tuple[str, float] | None = None
SPOTDL_FORBIDDEN_WORDS = (
    "bassboosted",
    "remix",
    "remastered",
    "remaster",
    "reverb",
    "bassboost",
    "live",
    "acoustic",
    "8daudio",
    "concert",
    "acapella",
    "slowed",
    "instrumental",
    "cover",
)

CLASSICAL_TITLE_TOKENS = {
    "act",
    "aria",
    "concerto",
    "fantasia",
    "finale",
    "major",
    "minor",
    "movement",
    "no",
    "op",
    "overture",
    "prelude",
    "sonata",
    "suite",
    "symphony",
}

def validate_music_track_url(url: str) -> str:
    cleaned = url.strip()
    spotify_track_url = validate_spotify_track_url_or_none(cleaned)
    if spotify_track_url:
        return spotify_track_url
    match = HTTP_URL_RE.search(cleaned)
    if not match:
        raise DownloadError("请输入一个音乐平台的 http(s) 歌曲链接。")
    return match.group(0)


def validate_spotify_track_url_or_none(url: str) -> str | None:
    match = SPOTIFY_TRACK_RE.search(url.strip())
    return match.group(0) if match else None


def safe_filename(value: str) -> str:
    normalized = re.sub(r"[\\/:*?\"<>|]+", " ", value)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized[:120] or f"track-{uuid.uuid4().hex[:8]}"


async def fetch_track_metadata(track_url: str) -> TrackMetadata:
    """Fetch track identity from the user's original music-platform link."""
    if validate_spotify_track_url_or_none(track_url):
        return await fetch_spotify_metadata(track_url)

    netease_metadata = await fetch_netease_metadata_from_url(track_url)
    if netease_metadata is not None:
        return netease_metadata

    youtube_metadata = await fetch_youtube_music_metadata_from_url(track_url)
    if youtube_metadata is not None:
        return youtube_metadata

    songlink_metadata = await fetch_songlink_metadata(track_url)
    if songlink_metadata is not None:
        return songlink_metadata

    raise DownloadError(
        "无法从这个音乐平台链接读取足够可靠的歌曲身份信息。"
        "请换一个单曲链接，或使用 Spotify / 网易云 / YouTube Music 这类可识别链接。"
    )


async def fetch_spotify_metadata(spotify_url: str) -> TrackMetadata:
    """Fetch authoritative Spotify metadata for a track.

    Strategy:
      1. Direct spclient metadata is required because the Spotify URL is the
         identity anchor.
      2. song.link / Deezer can only backfill fields or provide a cross-platform
         YouTube Music URL after Spotify itself has identified the track.
    """
    spotify_metadata = await fetch_spotify_direct_metadata(spotify_url)
    if spotify_metadata is None:
        raise DownloadError(
            "无法从 Spotify 原链接读取足够可靠的歌曲身份信息。"
            "为避免下载到名字相同但内容错误的音频，本次不会继续下载。"
        )

    # Only request cross-platform metadata when Spotify lacks a required field.
    if spotify_metadata.title and spotify_metadata.artist and spotify_metadata.duration_seconds:
        return spotify_metadata

    songlink_metadata = await fetch_songlink_metadata(spotify_url)
    if songlink_metadata is not None:
        return _merge_metadata(spotify_metadata, songlink_metadata)
    return spotify_metadata


async def fetch_netease_metadata_from_url(track_url: str) -> TrackMetadata | None:
    match = NETEASE_TRACK_RE.search(track_url)
    if not match:
        return None

    page_url = f"https://music.163.com/#/song?id={match.group('id')}"
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": YTDLP_SEARCH_TIMEOUT,
        "retries": 1,
        "extractor_retries": 1,
    }
    try:
        info = await asyncio_to_thread_extract_info(page_url, ydl_opts)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None

    title = _optional_text(info.get("title"))
    if not title:
        return None
    artist = _join_text_items(info.get("creators") or info.get("artists"))
    if not artist:
        artist = _optional_text(info.get("creator") or info.get("uploader") or info.get("artist"))
    album = _optional_text(info.get("album"))
    duration = _optional_int(info.get("duration"))
    thumbnail = _optional_text(info.get("thumbnail"))

    return TrackMetadata(
        title=title,
        artist=artist,
        album=album,
        duration_seconds=duration,
        isrc=None,
        thumbnail_url=thumbnail,
        spotify_url=track_url,
        metadata_source="netease",
        source_page_url=page_url,
    )


async def fetch_youtube_music_metadata_from_url(track_url: str) -> TrackMetadata | None:
    video_id = extract_youtube_video_id(track_url)
    if not video_id:
        return None

    try:
        song = await asyncio_to_thread_ytmusic_get_song(video_id)
    except Exception:
        return None
    details = song.get("videoDetails") if isinstance(song, dict) else None
    if not isinstance(details, dict):
        return None

    title = _optional_text(details.get("title"))
    if not title:
        return None
    artist = _optional_text(details.get("author"))
    duration = _optional_int(details.get("lengthSeconds"))
    thumbnail = _extract_ytmusic_song_thumbnail(song)

    return TrackMetadata(
        title=title,
        artist=artist,
        album=None,
        duration_seconds=duration,
        isrc=None,
        thumbnail_url=thumbnail,
        spotify_url=track_url,
        metadata_source="youtube_music",
        source_page_url=track_url,
        direct_audio_page_url=track_url,
    )


async def asyncio_to_thread_extract_info(url: str, ydl_opts: dict[str, Any]) -> dict[str, Any] | None:
    import asyncio

    def _extract() -> dict[str, Any] | None:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return info if isinstance(info, dict) else None

    return await asyncio.to_thread(_extract)


async def asyncio_to_thread_ytmusic_get_song(video_id: str) -> dict[str, Any]:
    import asyncio

    return await asyncio.to_thread(make_ytmusic(timeout=YTMUSIC_SEARCH_TIMEOUT).get_song, video_id)


def _merge_metadata(primary: TrackMetadata, secondary: TrackMetadata) -> TrackMetadata:
    """Merge two TrackMetadata; primary wins for non-empty fields, secondary fills gaps."""
    return TrackMetadata(
        title=primary.title or secondary.title,
        artist=primary.artist or secondary.artist,
        album=primary.album or secondary.album,
        duration_seconds=primary.duration_seconds or secondary.duration_seconds,
        isrc=primary.isrc or secondary.isrc,
        thumbnail_url=primary.thumbnail_url or secondary.thumbnail_url,
        spotify_url=primary.spotify_url,
        metadata_source=primary.metadata_source,
        source_page_url=primary.source_page_url or secondary.source_page_url,
        direct_audio_page_url=primary.direct_audio_page_url or secondary.direct_audio_page_url,
    )


async def fetch_spotify_direct_metadata(spotify_url: str) -> TrackMetadata | None:
    track_id = extract_spotify_track_id(spotify_url)
    if not track_id:
        return None

    try:
        token = await request_spotify_anonymous_token()
        gid = spotify_track_id_to_gid(track_id)
    except DownloadError as exc:
        if exc.retryable:
            raise
        return None
    except (httpx.HTTPError, TimeoutError) as exc:
        raise DownloadError(
            "Spotify 元数据服务连接暂时不可用。",
            code=ErrorCode.METADATA_FAILED,
            retryable=True,
        ) from exc
    except Exception:
        return None

    endpoint = f"https://spclient.wg.spotify.com/metadata/4/track/{gid}"
    headers = {
        "authorization": f"Bearer {token}",
        "accept": "application/json",
        "user-agent": "Mozilla/5.0",
    }
    try:
        async with httpx.AsyncClient(
            timeout=HTTP_METADATA_TIMEOUT,
            follow_redirects=True,
            headers=headers,
        ) as client:
            response = await client.get(endpoint, params={"market": "from_token"})
            if response.status_code >= 500:
                raise DownloadError(
                    "Spotify 元数据服务暂时不可用。",
                    code=ErrorCode.METADATA_FAILED,
                    retryable=True,
                )
            if response.status_code >= 400:
                return None
            parsed = response.json()
    except DownloadError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise DownloadError(
            "Spotify 元数据服务连接暂时不可用。",
            code=ErrorCode.METADATA_FAILED,
            retryable=True,
        ) from exc
    if not isinstance(parsed, dict):
        return None
    data = parsed

    title = _optional_text(data.get("name"))
    if not title:
        return None

    artists = data.get("artist")
    artist = _join_spotify_artists(artists)
    album_data = data.get("album")
    album = _extract_spotify_album(album_data)
    duration_ms = _optional_int(data.get("duration"))
    duration_seconds = round(duration_ms / 1000) if duration_ms else None
    isrc = _extract_spotify_external_id(data, "isrc")
    thumbnail_url = _extract_spotify_cover(album_data)

    return TrackMetadata(
        title=title,
        artist=artist,
        album=album,
        duration_seconds=duration_seconds,
        isrc=isrc,
        thumbnail_url=thumbnail_url,
        spotify_url=spotify_url,
        metadata_source="spotify",
    )


async def request_spotify_anonymous_token() -> str:
    global _SPOTIFY_TOKEN_CACHE
    now = time.monotonic()
    if _SPOTIFY_TOKEN_CACHE is not None:
        token, cached_at = _SPOTIFY_TOKEN_CACHE
        if now - cached_at < SPOTIFY_TOKEN_CACHE_SECONDS:
            return token

    code = generate_spotify_totp()
    params = {
        "reason": "init",
        "productType": "web-player",
        "totp": code,
        "totpServer": code,
        "totpVer": SPOTIFY_TOTP_VERSION,
    }
    headers = {"accept": "application/json", "user-agent": "Mozilla/5.0"}
    async with httpx.AsyncClient(timeout=HTTP_METADATA_TIMEOUT, follow_redirects=True, headers=headers) as client:
        response = await client.get("https://open.spotify.com/api/token", params=params)
        if response.status_code >= 400:
            raise DownloadError("无法获取 Spotify 匿名访问令牌。")
        data: dict[str, Any] = response.json()
    token = _optional_text(data.get("accessToken"))
    if not token:
        raise DownloadError("Spotify 没有返回匿名访问令牌。")
    _SPOTIFY_TOKEN_CACHE = (token, now)
    return token


def generate_spotify_totp(now: int | None = None) -> str:
    timestamp = int(time.time() if now is None else now)
    key = base64.b32decode(SPOTIFY_TOTP_SECRET, casefold=True)
    counter = int(timestamp // 30).to_bytes(8, "big")
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{value % 1_000_000:06d}"


def extract_spotify_track_id(value: str) -> str | None:
    match = SPOTIFY_TRACK_ID_RE.search(value.strip())
    return match.group(1) if match else None


def spotify_track_id_to_gid(track_id: str) -> str:
    value = 0
    for char in track_id:
        index = SPOTIFY_BASE62_ALPHABET.find(char)
        if index < 0:
            raise DownloadError(f"Spotify track id 包含无效字符：{char}")
        value = value * 62 + index
    return f"{value:032x}"


async def fetch_songlink_metadata(spotify_url: str) -> TrackMetadata | None:
    try:
        return await _resolve_songlink_metadata(spotify_url)
    except httpx.HTTPError as exc:
        raise DownloadError(
            "song.link 或 Deezer 元数据服务连接失败。", code=ErrorCode.METADATA_FAILED, retryable=True,
        ) from exc
    except ValueError as exc:
        raise DownloadError("song.link 或 Deezer 元数据响应格式错误。", code=ErrorCode.METADATA_FAILED) from exc


async def _resolve_songlink_metadata(spotify_url: str) -> TrackMetadata | None:
    endpoint = "https://api.song.link/v1-alpha.1/links"
    headers = {"user-agent": "Mozilla/5.0"}
    async with httpx.AsyncClient(timeout=HTTP_FALLBACK_TIMEOUT, follow_redirects=True, headers=headers) as client:
        response = await client.get(endpoint, params={"url": spotify_url, "userCountry": "US"})
        try:
            data = response.json()
        except ValueError:
            if response.status_code < 400:
                raise
            data = None
        if response.status_code >= 400:
            deprecated = isinstance(data, dict) and data.get("code") == "PUBLIC_API_ACCESS_DEPRECATED"
            detail = " PUBLIC_API_ACCESS_DEPRECATED" if deprecated else ""
            raise DownloadError(
                f"song.link 元数据请求失败：HTTP {response.status_code}{detail}",
                code=ErrorCode.METADATA_FAILED,
                retryable=response.status_code == 429 or response.status_code >= 500,
            )
        if not isinstance(data, dict):
            return None

        entity_id = str(data.get("entityUniqueId") or "")
        entities = data.get("entitiesByUniqueId")
        links = data.get("linksByPlatform")
        if not isinstance(entities, dict) or not isinstance(links, dict):
            return None

        entity = entities.get(entity_id)
        if not isinstance(entity, dict):
            return None

        title = str(entity.get("title") or "").strip()
        if not title:
            return None

        artist = _optional_text(entity.get("artistName"))
        thumbnail_url = _optional_text(entity.get("thumbnailUrl"))
        direct_audio_page_url = _pick_direct_audio_page_url(links)

        album = None
        duration_seconds = None
        isrc = None
        deezer_url = _platform_url(links, "deezer")
        deezer_id = _extract_deezer_track_id(deezer_url)
        if deezer_id:
            deezer_data = await fetch_deezer_track(client, deezer_id)
            if deezer_data:
                title = _optional_text(deezer_data.get("title")) or title
                artist = _extract_deezer_artist(deezer_data) or artist
                album = _extract_deezer_album(deezer_data)
                duration_seconds = _optional_int(deezer_data.get("duration"))
                isrc = _optional_text(deezer_data.get("isrc"))
                thumbnail_url = _extract_deezer_cover(deezer_data) or thumbnail_url

        return TrackMetadata(
            title=title,
            artist=artist,
            album=album,
            duration_seconds=duration_seconds,
            isrc=isrc,
            thumbnail_url=thumbnail_url,
            spotify_url=spotify_url,
            metadata_source="songlink",
            source_page_url=_optional_text(data.get("pageUrl")),
            direct_audio_page_url=direct_audio_page_url,
        )


async def fetch_deezer_track(client: httpx.AsyncClient, deezer_id: str) -> dict[str, Any] | None:
    response = await client.get(f"https://api.deezer.com/track/{deezer_id}")
    if response.status_code >= 400:
        return None
    data: dict[str, Any] = response.json()
    if not isinstance(data, dict) or data.get("error"):
        return None
    return data


def download_mp3_for_track(
    metadata: TrackMetadata,
    output_dir: Path,
    override_query: str | None = None,
    output_id: str | None = None,
    audio_bitrate_kbps: int = DEFAULT_AUDIO_BITRATE_KBPS,
    audio_sample_rate_hz: int = DEFAULT_AUDIO_SAMPLE_RATE_HZ,
    keep_original: bool = False,
    quality_mode: str = "standard",
) -> DownloadResult:
    ensure_runtime_dependencies()
    ensure_strict_metadata(metadata)
    audio_bitrate_kbps, audio_sample_rate_hz = normalize_audio_output_options(
        audio_bitrate_kbps,
        audio_sample_rate_hz,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    query = (override_query or build_search_query(metadata)).strip()
    base_name = build_unique_base_name(metadata, query, output_id)

    if quality_mode in {"auto", "strict"}:
        return _download_native(metadata, output_dir, base_name, query, strict=quality_mode == "strict")

    selection = select_best_audio_candidate(metadata, query)
    selected = selection.candidate

    result = download_mp3_from_url(
        selected.url,
        output_dir=output_dir,
        base_name=base_name,
        display_title=metadata.title,
        artist=metadata.artist,
        album=metadata.album,
        duration_seconds=metadata.duration_seconds,
        thumbnail_url=metadata.thumbnail_url,
        isrc=metadata.isrc,
        metadata_source=metadata.metadata_source,
        match_score=selected.score,
        matched_candidate=selected,
        audio_bitrate_kbps=audio_bitrate_kbps,
        audio_sample_rate_hz=audio_sample_rate_hz,
        keep_original=keep_original,
    )

    return _with_selection(result, selection)


def _with_selection(result: DownloadResult, selection: Selection) -> DownloadResult:
    return replace(
        result,
        source_title=selection.candidate.title,
        preview_only=selection.preview_only,
        isrc_verified=selection.isrc_verified,
        preview_seconds=selection.preview_seconds,
        provider_matches=tuple(provider_match_to_dict(item) for item in selection.provider_matches),
    )


def _native_identity_matches(metadata: TrackMetadata, item: ProviderMatch, *, pending_duration: bool = False) -> bool:
    if not item.download_allowed or not item.audio_url or not item.artist or item.preview_seconds is not None:
        return False
    artists = {name.casefold() for name in split_artist_names(metadata.artist or "")}
    actual = {name.casefold() for name in split_artist_names(item.artist)}
    if not artists & actual or not same_recording_title(
        metadata.title, item.title, verified=_isrc_matches(metadata.isrc, item.isrc),
    ):
        return False
    if pending_duration and item.provider == "scott_buckley" and item.duration_seconds is None:
        # This source only publishes a title and artist. Recheck after measuring the complete track.
        return item.title.casefold() == metadata.title.casefold() and actual == artists == {"scott buckley"}
    return bool(item.duration_seconds
                and abs((metadata.duration_seconds or 0) - item.duration_seconds) <= 2
                and provider_match_is_strict_match(metadata, item))


def _download_native(
    metadata: TrackMetadata, output_dir: Path, base_name: str, query: str, *, strict: bool,
) -> DownloadResult:
    failures: list[DownloadError] = []
    alternatives: list[tuple[int, Selection, Path, str]] = []
    probes = SourceAudioProbes()
    # Leave time for a lower-rate original if a large master stalls.
    deadline = time.monotonic() + DOWNLOAD_TOTAL_TIMEOUT_SECONDS - (0 if strict else 60)

    def save(selection: Selection, source: Path, url: str, native: bool) -> DownloadResult:
        result = download_mp3_from_local_file(
            source, output_dir, base_name, metadata.title, metadata.artist, metadata.album,
            metadata.duration_seconds, metadata.thumbnail_url, metadata.isrc, metadata.metadata_source,
            selection.candidate.score, selection.candidate, source_url=url, native_only=native, keep_original=True,
            source_probes=probes,
        )
        return replace(_with_selection(result, selection), quality_search_incomplete=bool(failures) and not native)

    def consider(selection: Selection, source: Path, url: str) -> DownloadResult | None:
        profile = probes.measure(source)
        embedded = profile["tag_isrc"]
        verified = _isrc_matches(metadata.isrc, embedded)
        if metadata.isrc and embedded and not verified:
            return None
        title = profile["tag_title"]
        if title and not same_recording_title(metadata.title, str(title), verified=verified):
            if selection.provider_matches or version_markers(metadata.title) or not title_matches(metadata.title, str(title)):
                return None
        artist = profile["tag_artist"]
        if artist and not any_artist_pair_matches(metadata.artist or "", str(artist)):
            return None
        try:
            require_native_quality(profile, metadata.duration_seconds)
        except DownloadError as exc:
            if exc.code != ErrorCode.NATIVE_UNAVAILABLE:
                raise
            if not strict:
                alternatives.append((int(profile["bitrate_kbps"] or 0), selection, source, url))
            return None
        return save(selection, source, url, native=True)

    with ExitStack() as files:
        for public in (False, True):
            if public:
                matches, errors = search_public_originals(metadata)
                failures.extend(errors)
            else:
                matches = load_authorized_provider_manifest_matches(metadata)
                try:
                    matches.extend(search_personal_library(metadata, probes))
                except DownloadError as exc:
                    failures.append(exc)
            candidates = [item for item in matches if _native_identity_matches(metadata, item, pending_duration=public)]
            if len(candidates) > 1:
                candidates.sort(key=lambda item: (item.isrc_verified, _authorized_audio_quality(item, probes)), reverse=True)
            for item in candidates:
                try:
                    if public and item.provider == "netease":
                        source, _, _ = files.enter_context(audio_source(item.audio_url, output_dir, base_name, deadline=deadline))
                    else:
                        source = files.enter_context(original_file(item.audio_url, output_dir, base_name, deadline=deadline))
                    if item.duration_seconds is None:
                        item = replace(item, duration_seconds=probes.measure(source)["duration_seconds"])
                        if not _native_identity_matches(metadata, item):
                            continue
                    score = score_provider_match(metadata, item.title, item.artist, item.album, item.duration_seconds, item.isrc)
                    item = replace(item, score=score, isrc_verified=_isrc_matches(metadata.isrc, item.isrc))
                    selection = _provider_selection(item, (item,))
                    result = consider(selection, source, item.page_url or item.audio_url)
                    if result:
                        return result
                except DownloadError as exc:
                    if exc.code == ErrorCode.CANCELLED:
                        raise
                    logging.getLogger(__name__).warning("原文件未通过检查 %s (%s)", item.provider, exc.code.value)
                    if exc.code != ErrorCode.NO_MATCH:
                        failures.append(exc)

        if not strict:
            attempts = _stream_attempts(metadata, query, downloads_only=True)
            # Overlap independent searches, but keep downloads sequential and isolated.
            searches = files.enter_context(ThreadPoolExecutor(max_workers=3))
            pending = {}
            for attempt in attempts:
                if attempt.service and attempt.service not in pending:
                    pending[attempt.service] = searches.submit(attempt.select)
            attempted: set[str] = set()
            available: set[str] = set()
            for attempt in attempts:
                # Compare independent services. Alternate searches on the same service are for recovery only.
                if attempt.service in available:
                    continue
                if alternatives and time.monotonic() >= deadline:
                    failures.append(DownloadError("音源比选超时。", code=ErrorCode.SOURCE_UNAVAILABLE))
                    break
                try:
                    search = pending.pop(attempt.service, None)
                    try:
                        selection = search.result() if search is not None else attempt.select()
                    except (KeyError, ValueError, TypeError, OverflowError, requests.RequestException, httpx.HTTPError) as exc:
                        reason = f"{attempt.name} 检索失败 ({type(exc).__name__})"
                        logging.getLogger(__name__).warning("%s", reason)
                        failures.append(DownloadError(reason, code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True))
                        continue
                    if version_markers(metadata.title) and not same_recording_title(metadata.title, selection.candidate.title):
                        continue
                    address = selection.candidate.url
                    if address in attempted:
                        continue
                    attempted.add(address)
                    path, _, url = files.enter_context(audio_source(
                        address, output_dir, base_name, deadline=deadline if alternatives else None,
                    ))
                    previous = len(alternatives)
                    result = consider(selection, path, url)
                    if result:
                        return result
                    if attempt.service and len(alternatives) > previous:
                        available.add(attempt.service)
                except DownloadError as exc:
                    if exc.code == ErrorCode.CANCELLED:
                        raise
                    if exc.code != ErrorCode.NO_MATCH:
                        failures.append(exc)
            # On a tie prefer a verified recording ID, then preserve the original provider order.
            alternatives.sort(key=lambda item: (item[0], item[1].isrc_verified), reverse=True)
            for _, selection, source, url in alternatives:
                try:
                    return save(selection, source, url, native=False)
                except DownloadError as exc:
                    if exc.code == ErrorCode.CANCELLED:
                        raise
                    failures.append(exc)
    if failures:
        raise max(failures, key=lambda exc: exc.retryable)
    if not strict:
        raise DownloadError("没有找到能严格确认的同一录音。", code=ErrorCode.NO_MATCH)
    raise DownloadError("没有找到符合原生音质要求的同一录音。", code=ErrorCode.NATIVE_UNAVAILABLE, retryable=False)


def ensure_strict_metadata(metadata: TrackMetadata) -> None:
    """Require a trusted title, artist and duration before matching."""
    if metadata.metadata_source not in TRUSTED_METADATA_SOURCES:
        raise DownloadError(
            "无法进行严格匹配：歌曲身份信息不是来自可信的原始音乐链接。"
            "为避免下载到错误的歌，本次不会继续下载。"
        )

    missing = []
    if not metadata.title:
        missing.append("歌名")
    if not metadata.artist:
        missing.append("歌手")
    if not metadata.duration_seconds:
        missing.append("时长")
    if missing:
        raise DownloadError(
            "无法进行严格匹配，缺少关键歌曲信息："
            + "、".join(missing)
            + "。为避免下载错歌，本次不会继续下载。"
        )


def select_best_audio_candidate(metadata: TrackMetadata, query: str) -> Selection:
    """Try authorized sources first. Catalog previews can verify identity but cannot supply a file."""
    provider_matches = collect_provider_matches(metadata)
    attempts: list[ProviderAttempt[Selection]] = [
        ProviderAttempt(
            "正式音源 provider",
            lambda: select_authorized_provider_candidate(metadata, provider_matches),
        )
    ]
    attempts.extend(_stream_attempts(metadata, query, provider_matches))
    selection, errors = run_provider_attempts(attempts)
    if selection is not None:
        return selection
    details = "\n".join(f"{name}: {message}" for name, message in errors.items())
    raise DownloadError(f"没有找到能严格确认的同一首歌。\n{details}")


def _stream_attempts(
    metadata: TrackMetadata, query: str, provider_matches: tuple[ProviderMatch, ...] = (),
    *, downloads_only: bool = False,
) -> list[ProviderAttempt[Selection]]:
    def attempt(service: str, name: str, select: Callable[[], Candidate]) -> ProviderAttempt[Selection]:
        return ProviderAttempt(name, lambda: Selection(select(), provider_matches=provider_matches), service=service)

    attempts = []
    if metadata.direct_audio_page_url:
        attempts.append(attempt(
            "youtube", "song.link YouTube Music", lambda: select_songlink_youtube_music_candidate(metadata),
        ))
    attempts.extend([
        attempt("youtube", "YouTube Music 搜索", lambda: select_best_youtube_music_candidate(metadata, query)),
        attempt("youtube", "spotDL-like YouTube Music", lambda: select_spotdl_like_youtube_music_candidate(metadata, query)),
        attempt("netease", "网易云音乐兜底",
                lambda: select_netease_candidate(metadata, query, downloads_only=downloads_only)),
        attempt("youtube", "官方 YouTube 兜底", lambda: select_official_youtube_candidate(metadata)),
        attempt("soundcloud", "SoundCloud 公开音源兜底", lambda: select_soundcloud_candidate(metadata, query)),
    ])
    return attempts


def _isrc_matches(expected: str | None, actual: str | None) -> bool:
    if not expected or not actual:
        return False
    return expected.strip().upper() == actual.strip().upper()


def collect_provider_matches(metadata: TrackMetadata) -> tuple[ProviderMatch, ...]:
    matches: list[ProviderMatch] = []
    matches.extend(load_authorized_provider_manifest_matches(metadata))
    matches.extend(fetch_deezer_provider_matches(metadata))
    return tuple(matches)


def _authorized_audio_quality(
    item: ProviderMatch, probes: SourceAudioProbes | None = None,
) -> tuple[int, int, int, int]:
    url = item.audio_url or ""
    if url.lower().startswith(("https://", "http://")):
        # Don't download multiple files to rank them. Verify the chosen stream after download.
        extension = Path(urlparse(url).path).suffix[1:].lower()
        return int(is_lossless_codec(extension)), 0, 0, 0
    local = resolve_local_audio_path(url)
    if local is None:
        return -1, 0, 0, 0
    try:
        audio = validate_downloaded_audio(local, item.duration_seconds, measure_bitrate=True, source_probes=probes)
    except DownloadError as exc:
        logging.getLogger(__name__).warning("授权音源检查失败，降低该候选优先级 (%s)", exc.code.value)
        return -1, 0, 0, 0
    if is_lossless_codec(str(audio["codec"])):
        return 1, int(audio["bit_depth"] or 0), int(audio["sample_rate_hz"] or 0), 0
    return 0, 0, 0, int(audio["bitrate_kbps"] or 0)


def select_authorized_provider_candidate(metadata: TrackMetadata, matches: tuple[ProviderMatch, ...]) -> Selection:
    candidates = [
        item
        for item in matches
        if item.download_allowed
        and item.audio_url
        and item.preview_seconds is None
        and provider_match_is_strict_match(metadata, item)
    ]
    if not candidates:
        summary = summarize_provider_matches(matches)
        raise DownloadError(summary or "没有配置已授权的完整音频 provider。")

    best_identity = max((item.score, item.isrc_verified) for item in candidates)
    tied = [item for item in candidates if (item.score, item.isrc_verified) == best_identity]
    selected = max(tied, key=_authorized_audio_quality) if len(tied) > 1 else tied[0]
    return _provider_selection(selected, matches)


def _provider_selection(selected: ProviderMatch, matches: tuple[ProviderMatch, ...]) -> Selection:
    candidate = Candidate(
        title=selected.title,
        url=selected.audio_url or "",
        duration_seconds=selected.duration_seconds,
        score=selected.score + 300,
        artist=selected.artist,
        album=selected.album,
        source=f"provider_{selected.provider}",
        isrc=selected.isrc,
        preview_seconds=selected.preview_seconds,
    )
    return Selection(
        candidate=candidate,
        isrc_verified=selected.isrc_verified,
        preview_only=False,
        provider_matches=matches,
    )


def load_authorized_provider_manifest_matches(metadata: TrackMetadata) -> list[ProviderMatch]:
    manifest_path = os.environ.get("SPTOMP3_AUTHORIZED_PROVIDER_MANIFEST")
    if not manifest_path:
        return []

    path = Path(manifest_path).expanduser()
    if not path.exists():
        return [
            ProviderMatch(
                provider="manifest",
                title=metadata.title,
                artist=metadata.artist,
                album=metadata.album,
                duration_seconds=metadata.duration_seconds,
                isrc=metadata.isrc,
                page_url=None,
                audio_url=None,
                score=0,
                reason="授权 provider manifest 不存在。",
            )
        ]

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [
            ProviderMatch(
                provider="manifest",
                title=metadata.title,
                artist=metadata.artist,
                album=metadata.album,
                duration_seconds=metadata.duration_seconds,
                isrc=metadata.isrc,
                page_url=None,
                audio_url=None,
                score=0,
                reason="授权 provider manifest 无法读取。",
            )
        ]

    raw_tracks = data.get("tracks") if isinstance(data, dict) else data
    if not isinstance(raw_tracks, list):
        return []

    matches: list[ProviderMatch] = []
    for raw in raw_tracks:
        if not isinstance(raw, dict):
            continue
        match = provider_match_from_manifest_item(raw, metadata)
        if match and provider_match_is_relevant(metadata, match):
            matches.append(match)
    return matches


def provider_match_from_manifest_item(raw: dict[str, Any], metadata: TrackMetadata) -> ProviderMatch | None:
    title = _optional_text(raw.get("title"))
    provider = normalize_provider_name(_optional_text(raw.get("provider")) or "authorized")
    if not title or not provider:
        return None
    duration = _optional_int(raw.get("duration_seconds") or raw.get("duration"))
    isrc = _optional_text(raw.get("isrc"))
    artist = _optional_text(raw.get("artist"))
    album = _optional_text(raw.get("album"))
    audio_url = _optional_text(
        raw.get("audio_url")
        or raw.get("download_url")
        or raw.get("file_path")
        or raw.get("audio_path")
    )
    page_url = _optional_text(raw.get("page_url") or raw.get("url"))
    preview_seconds = _optional_int(raw.get("preview_seconds"))
    download_allowed = raw.get("download_authorized", raw.get("download_allowed")) is True
    score = score_provider_match(metadata, title, artist, album, duration, isrc)
    return ProviderMatch(
        provider=provider,
        title=title,
        artist=artist,
        album=album,
        duration_seconds=duration,
        isrc=isrc,
        page_url=page_url,
        audio_url=audio_url,
        score=score,
        isrc_verified=_isrc_matches(metadata.isrc, isrc),
        download_allowed=download_allowed,
        preview_seconds=preview_seconds,
        reason=None if download_allowed else "manifest 没有声明 download_authorized=true",
    )


def fetch_deezer_provider_matches(metadata: TrackMetadata) -> list[ProviderMatch]:
    if not metadata.isrc:
        return []
    try:
        with httpx.Client(timeout=HTTP_FALLBACK_TIMEOUT, follow_redirects=True, headers={"user-agent": "Mozilla/5.0"}) as client:
            response = client.get(f"https://api.deezer.com/track/isrc:{metadata.isrc}")
            if response.status_code >= 400:
                return []
            data: dict[str, Any] = response.json()
    except Exception:
        return []

    if not isinstance(data, dict) or data.get("error"):
        return []
    match = deezer_data_to_provider_match(data, metadata)
    if not match or not provider_match_is_relevant(metadata, match):
        return []
    return [match]


def deezer_data_to_provider_match(data: dict[str, Any], metadata: TrackMetadata) -> ProviderMatch | None:
    title = _optional_text(data.get("title"))
    if not title:
        return None
    artist = _extract_deezer_artist(data)
    album = _extract_deezer_album(data)
    duration = _optional_int(data.get("duration"))
    isrc = _optional_text(data.get("isrc"))
    preview = _optional_text(data.get("preview"))
    link = _optional_text(data.get("link"))
    preview_seconds = 30 if preview else None
    return ProviderMatch(
        provider="deezer",
        title=title,
        artist=artist,
        album=album,
        duration_seconds=duration,
        isrc=isrc,
        page_url=link,
        audio_url=preview,
        score=score_provider_match(metadata, title, artist, album, duration, isrc),
        isrc_verified=_isrc_matches(metadata.isrc, isrc),
        download_allowed=False,
        preview_seconds=preview_seconds,
        reason="Deezer API 只提供 30 秒 preview，不提供完整音频下载直链。",
    )


def provider_match_is_relevant(metadata: TrackMetadata, match: ProviderMatch) -> bool:
    if metadata.isrc and match.isrc and _isrc_matches(metadata.isrc, match.isrc):
        return True
    return provider_match_is_strict_match(metadata, match)


def provider_match_is_strict_match(metadata: TrackMetadata, match: ProviderMatch) -> bool:
    if match.preview_seconds is not None:
        return False
    if metadata.isrc and match.isrc and not _isrc_matches(metadata.isrc, match.isrc):
        return False
    candidate = Candidate(
        title=match.title,
        url=match.audio_url or match.page_url or "",
        duration_seconds=match.duration_seconds,
        score=match.score,
        artist=match.artist,
        album=match.album,
        source=f"provider_{match.provider}",
        isrc=match.isrc,
        preview_seconds=match.preview_seconds,
    )
    return provider_candidate_is_match(metadata, candidate)


def provider_candidate_is_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if not candidate.source.startswith("provider_"):
        return False
    if candidate.preview_seconds is not None:
        return False
    if (
        not candidate_title_matches(metadata, candidate)
        and not is_exact_title_duration_with_any_artist_match(metadata, candidate)
        and not is_high_confidence_title_duration_match(metadata, candidate)
    ):
        return False
    if metadata.artist and candidate.artist and not artist_matches(metadata.artist, candidate.artist):
        if not is_exact_album_title_duration_match(metadata, candidate):
            return False
    if metadata.duration_seconds:
        if not candidate.duration_seconds:
            return False
        if abs(metadata.duration_seconds - candidate.duration_seconds) > 5:
            return False
    return True


def score_provider_match(
    metadata: TrackMetadata,
    title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
    isrc: str | None,
) -> int:
    score = score_structured_candidate(metadata, title, artist, album, duration_seconds)
    if _isrc_matches(metadata.isrc, isrc):
        score += 600
    return score


def normalize_provider_name(value: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")


def summarize_provider_matches(matches: tuple[ProviderMatch, ...]) -> str:
    if not matches:
        return "没有配置已授权的完整音频 provider。"
    parts = []
    for match in matches[:5]:
        status = "可下载" if match.download_allowed and match.audio_url and match.preview_seconds is None else "不可作为完整 MP3 下载源"
        reason = f"，原因：{match.reason}" if match.reason else ""
        parts.append(f"{match.provider}: {status}，{match.title}{reason}")
    return "；".join(parts)


def provider_match_to_dict(match: ProviderMatch) -> dict[str, Any]:
    return {
        "provider": match.provider,
        "title": match.title,
        "artist": match.artist,
        "album": match.album,
        "duration_seconds": match.duration_seconds,
        "isrc": match.isrc,
        "page_url": match.page_url,
        "audio_url": match.audio_url,
        "score": match.score,
        "isrc_verified": match.isrc_verified,
        "download_allowed": match.download_allowed,
        "preview_seconds": match.preview_seconds,
        "reason": match.reason,
    }


def select_best_youtube_music_candidate(metadata: TrackMetadata, query: str) -> Candidate:
    candidates: list[Candidate] = []
    ytmusic = make_ytmusic(timeout=YTMUSIC_SEARCH_TIMEOUT)
    for search_query in build_youtube_music_search_queries(metadata, query):
        try:
            results = ytmusic_search_with_retries(ytmusic, search_query, filter="songs", limit=10)
        except (requests.Timeout, requests.ConnectionError) as exc:
            # A failed refinement must not discard an earlier strict match.
            if not any(candidate_is_strict_match(metadata, item) for item in candidates):
                raise DownloadError(f"搜索失败：{exc}") from exc
            logging.getLogger(__name__).warning(
                "YouTube Music 补充搜索连接失败 (%s)，保留已通过严格校验的候选。", type(exc).__name__
            )
            break
        except Exception as exc:
            raise DownloadError(f"搜索失败：{exc}") from exc

        for item in results:
            if not isinstance(item, dict) or item.get("resultType") != "song":
                continue
            title = str(item.get("title") or "").strip()
            video_id = str(item.get("videoId") or "").strip()
            if not title or not video_id:
                continue

            artist = _join_ytmusic_artists(item.get("artists"))
            album = _extract_ytmusic_album(item)
            duration = _optional_int(item.get("duration_seconds"))
            video_type = _optional_text(item.get("videoType"))
            score = score_structured_candidate(metadata, title, artist, album, duration)
            candidate = Candidate(
                title=title,
                url=f"https://music.youtube.com/watch?v={video_id}",
                duration_seconds=duration,
                score=score,
                artist=artist,
                album=album,
                source="youtube_music",
                video_type=video_type,
            )
            # max() keeps the first tie, so no later query can improve this choice.
            if score == MAX_STRUCTURED_SCORE and candidate_is_strict_match(metadata, candidate):
                return candidate
            candidates.append(candidate)

    return require_strict_best_candidate(metadata, candidates, "YouTube Music")


def select_spotdl_like_youtube_music_candidate(metadata: TrackMetadata, query: str) -> Candidate:
    candidates: list[Candidate] = []
    ytmusic = make_ytmusic(language="de", timeout=YTMUSIC_SEARCH_TIMEOUT)
    for search_query in build_spotdl_like_search_queries(metadata, query):
        for search_filter in ("songs", "videos"):
            try:
                results = ytmusic_search_with_retries(
                    ytmusic,
                    search_query,
                    filter=search_filter,
                    ignore_spelling=True,
                    limit=25,
                )
            except Exception as exc:
                raise DownloadError(f"spotDL-like 搜索失败：{exc}") from exc
            candidates.extend(ytmusic_items_to_candidates(metadata, results, search_filter))
            scored = spotdl_like_strict_candidates(metadata, candidates)
            if scored:
                return max(scored, key=lambda item: (item.fuzzy_score or 0, item.score))

    scored = spotdl_like_strict_candidates(metadata, candidates)
    if not scored:
        details = "; ".join(candidate_debug_line(item) for item in sorted(candidates, key=lambda item: item.score, reverse=True)[:5])
        raise DownloadError(f"spotDL-like 没有候选通过模糊匹配。候选：{details}")

    best = max(scored, key=lambda item: (item.fuzzy_score or 0, item.score))
    return best


def spotdl_like_strict_candidates(metadata: TrackMetadata, candidates: list[Candidate]) -> list[Candidate]:
    return [
        candidate
        for candidate in candidates
        if candidate.fuzzy_score is not None
        and candidate.fuzzy_score >= spotdl_like_score_threshold(candidate)
        and candidate_is_spotdl_like_match(metadata, candidate)
    ]


def make_ytmusic(language: str = "en", timeout: float = YTMUSIC_SEARCH_TIMEOUT) -> YTMusic:
    session = requests.Session()
    session.request = functools.partial(session.request, timeout=timeout)  # type: ignore[method-assign]
    return YTMusic(requests_session=session, language=language)


def ytmusic_search_with_retries(ytmusic: YTMusic, query: str, attempts: int = 1, **kwargs: Any) -> list[dict[str, Any]]:
    last_exc: Exception | None = None
    for attempt in range(max(attempts, 1)):
        try:
            results = ytmusic.search(query, **kwargs)
            return results if isinstance(results, list) else []
        except Exception as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.3)
    assert last_exc is not None
    raise last_exc


def ytmusic_items_to_candidates(metadata: TrackMetadata, results: Any, search_filter: str) -> list[Candidate]:
    candidates: list[Candidate] = []
    if not isinstance(results, list):
        return candidates
    for item in results:
        if not isinstance(item, dict):
            continue
        title = _optional_text(item.get("title"))
        video_id = _optional_text(item.get("videoId"))
        if not title or not video_id:
            continue
        result_type = _optional_text(item.get("resultType")) or search_filter
        artist = _join_ytmusic_artists(item.get("artists"))
        album = _extract_ytmusic_album(item)
        duration = _optional_int(item.get("duration_seconds"))
        if duration is None:
            duration = _optional_int(parse_duration_text(_optional_text(item.get("duration"))))
        verified = result_type == "song"
        fuzzy_score = spotdl_like_match_score(metadata, title, artist, album, duration, verified)
        url_host = "music" if verified else "www"
        candidates.append(
            Candidate(
                title=title,
                url=f"https://{url_host}.youtube.com/watch?v={video_id}",
                duration_seconds=duration,
                score=int(round(fuzzy_score or 0)),
                artist=artist,
                album=album,
                source="youtube_music_spotdl",
                video_type=_optional_text(item.get("videoType")) or result_type,
                fuzzy_score=fuzzy_score,
                verified=verified,
            )
        )
    return candidates


def build_spotdl_like_search_queries(metadata: TrackMetadata, fallback_query: str) -> list[str]:
    title = metadata.title
    artist = metadata.artist or ""
    queries = [
        f"{artist} - {title}".strip(" -"),
        fallback_query,
    ]
    if metadata.isrc:
        queries.insert(0, metadata.isrc)

    seen = set()
    unique = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in seen:
            unique.append(cleaned)
            seen.add(cleaned)
    return unique[:2]


def build_official_youtube_search_queries(metadata: TrackMetadata) -> list[str]:
    queries = [
        " ".join(part for part in [metadata.title, metadata.artist, "official audio"] if part),
        " ".join(part for part in [metadata.title, metadata.artist] if part),
    ]
    if metadata.album:
        queries.append(" ".join(part for part in [metadata.title, metadata.artist, metadata.album] if part))

    seen = set()
    unique = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in seen:
            unique.append(cleaned)
            seen.add(cleaned)
    return unique


def select_songlink_youtube_music_candidate(metadata: TrackMetadata) -> Candidate:
    url = metadata.direct_audio_page_url
    video_id = extract_youtube_video_id(url)
    if not url or not video_id:
        raise DownloadError("song.link 没有返回可用的 YouTube Music 歌曲链接。")

    try:
        song = make_ytmusic(timeout=YTMUSIC_SEARCH_TIMEOUT).get_song(video_id)
    except Exception as exc:
        raise DownloadError(f"读取 song.link 对应的 YouTube Music 歌曲失败：{exc}") from exc

    details = song.get("videoDetails") if isinstance(song, dict) else None
    if not isinstance(details, dict):
        raise DownloadError("YouTube Music 没有返回可校验的歌曲信息。")

    title = _optional_text(details.get("title"))
    duration = _optional_int(details.get("lengthSeconds"))
    artist = _optional_text(details.get("author"))
    video_type = _optional_text(details.get("musicVideoType"))
    if not title:
        raise DownloadError("YouTube Music 没有返回歌曲标题。")

    candidate = Candidate(
        title=title,
        url=f"https://music.youtube.com/watch?v={video_id}",
        duration_seconds=duration,
        score=1200,
        artist=artist,
        album=None,
        source="songlink_youtube_music",
        video_type=video_type,
    )
    if not candidate_is_strict_match(metadata, candidate):
        raise DownloadError(f"song.link 对应的 YouTube Music 链接没有通过严格校验：{candidate_debug_line(candidate)}")
    return candidate


def require_strict_best_candidate(metadata: TrackMetadata, candidates: list[Candidate], source_label: str) -> Candidate:
    if not candidates:
        raise DownloadError(f"{source_label} 没有可用候选。")

    strict_candidates = [candidate for candidate in candidates if candidate_is_strict_match(metadata, candidate)]
    if not strict_candidates:
        details = "; ".join(candidate_debug_line(item) for item in sorted(candidates, key=lambda item: item.score, reverse=True)[:5])
        raise DownloadError(f"{source_label} 没有候选通过严格匹配。候选：{details}")

    return max(strict_candidates, key=lambda item: item.score)


def candidate_is_spotdl_like_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if candidate.source != "youtube_music_spotdl":
        return False
    if candidate.fuzzy_score is None:
        return False
    if has_version_marker_mismatch(f"{metadata.title} {metadata.album or ''}", f"{candidate.title} {candidate.album or ''}"):
        if not is_remaster_metadata_mismatch_with_close_duration(metadata, candidate):
            return False
    if has_extra_forbidden_words(metadata.title, candidate.title):
        return False
    if metadata.duration_seconds:
        if not candidate.duration_seconds:
            return False
        if abs(metadata.duration_seconds - candidate.duration_seconds) > 14:
            return False
    return True


def spotdl_like_score_threshold(candidate: Candidate) -> float:
    return 80.0 if candidate.verified else 84.0


def spotdl_like_match_score(
    metadata: TrackMetadata,
    title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
    verified: bool,
) -> float | None:
    if not has_common_title_word(metadata.title, title):
        return None

    artist_score = spotdl_like_artist_score(metadata, title, artist)
    if artist_score < 70:
        return None

    name_score = spotdl_like_name_score(metadata, title, artist, verified)
    name_score -= 15 * len(extra_forbidden_words(metadata.title, title))
    if name_score <= 60:
        return None

    time_score = spotdl_like_time_score(metadata.duration_seconds, duration_seconds)
    if time_score < 25:
        return None

    average_score = (artist_score + name_score) / 2
    if verified and album and metadata.album:
        album_score = spotdl_like_ratio(metadata.album, album)
        if album_score <= 80:
            average_score = (average_score + album_score) / 2

    if time_score < 50 and average_score < 75:
        return None

    if average_score <= 85:
        average_score = (average_score + time_score) / 2

    return min(average_score, 100.0)


def spotdl_like_artist_score(metadata: TrackMetadata, title: str, artist: str | None) -> float:
    if not metadata.artist:
        return 100.0
    if not artist:
        return 0.0

    expected_artists = split_artist_names(metadata.artist)
    actual_artists = split_artist_names(artist)
    if not expected_artists or not actual_artists:
        return 0.0

    score = max(spotdl_like_ratio(left, right) for left in expected_artists[:2] for right in actual_artists[:2])
    if score > 70:
        return score

    title_norm = normalize_for_match(title).replace(" ", "")
    hits = 0
    for expected in expected_artists:
        expected_norm = normalize_for_match(expected).replace(" ", "")
        if expected_norm and expected_norm in title_norm:
            hits += 1
    if hits:
        score = max(score, hits / len(expected_artists) * 100)

    return score


def spotdl_like_name_score(metadata: TrackMetadata, title: str, artist: str | None, verified: bool) -> float:
    expected_title = normalize_title_for_match(metadata.title)
    actual_title = normalize_title_for_match(title)
    direct_score = spotdl_like_ratio(expected_title, actual_title)

    expected_full = " ".join(split_artist_names(metadata.artist or "")[:1] + [metadata.title])
    actual_full = title
    if artist:
        actual_full = f"{artist} {title}"
    full_score = spotdl_like_ratio(token_sorted_text(expected_full), token_sorted_text(actual_full))

    if verified:
        return max(direct_score, full_score)
    return max(direct_score, full_score * 0.98)


def spotdl_like_time_score(expected: int | None, actual: int | None) -> float:
    if expected is None or actual is None:
        return 0.0
    return exp(-0.1 * abs(expected - actual)) * 100


def spotdl_like_ratio(left: str | None, right: str | None) -> float:
    return float(fuzz.ratio(token_sorted_text(left or ""), token_sorted_text(right or "")))


def token_sorted_text(value: str) -> str:
    tokens = normalize_for_match(value).split()
    tokens.sort()
    return " ".join(tokens)


def has_common_title_word(expected: str, actual: str) -> bool:
    actual_compact = normalize_for_match(actual).replace(" ", "")
    for word in normalize_title_for_match(expected).split():
        if word and word in actual_compact:
            return True
    return False


def extra_forbidden_words(expected_title: str, actual_title: str) -> list[str]:
    expected = normalize_for_match(expected_title).replace(" ", "")
    actual = normalize_for_match(actual_title).replace(" ", "")
    return [word for word in SPOTDL_FORBIDDEN_WORDS if word in actual and word not in expected]


def has_extra_forbidden_words(expected_title: str, actual_title: str) -> bool:
    return bool(extra_forbidden_words(expected_title, actual_title))


def parse_duration_text(value: str | None) -> int | None:
    if not value:
        return None
    parts = value.split(":")
    try:
        total = 0
        for part in parts:
            total = total * 60 + int(part)
        return total
    except ValueError:
        return None


def select_official_youtube_candidate(metadata: TrackMetadata) -> Candidate:
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": YTDLP_SEARCH_TIMEOUT,
        "retries": 0,
        "extractor_retries": 0,
    }

    candidates: list[Candidate] = []
    for search_query in build_official_youtube_search_queries(metadata):
        try:
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"ytsearch5:{search_query}", download=False)
        except Exception as exc:
            raise DownloadError(f"搜索官方 YouTube 兜底失败：{exc}") from exc

        entries = info.get("entries") if isinstance(info, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            title = _optional_text(entry.get("title"))
            url = _optional_text(entry.get("webpage_url") or entry.get("url"))
            duration = _optional_int(entry.get("duration"))
            uploader = _optional_text(entry.get("uploader") or entry.get("channel"))
            if not title or not url:
                continue
            candidate = Candidate(
                title=title,
                url=url,
                duration_seconds=duration,
                score=score_official_youtube_candidate(metadata, title, uploader, duration),
                artist=uploader,
                album=None,
                source="youtube_official",
            )
            if official_youtube_candidate_is_match(metadata, candidate):
                candidates.append(candidate)
        if candidates:
            return max(candidates, key=lambda item: item.score)

    if not candidates:
        raise DownloadError("官方 YouTube 兜底没有候选通过严格匹配。")
    return max(candidates, key=lambda item: item.score)


def select_soundcloud_candidate(metadata: TrackMetadata, query: str) -> Candidate:
    candidates: list[Candidate] = []
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": YTDLP_SEARCH_TIMEOUT,
        "retries": 0,
        "extractor_retries": 0,
    }
    for search_query in build_public_external_search_queries(metadata, query):
        try:
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"scsearch5:{search_query}", download=False)
        except Exception as exc:
            raise DownloadError(f"搜索 SoundCloud 失败：{exc}") from exc

        entries = info.get("entries") if isinstance(info, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            title = _optional_text(entry.get("title"))
            url = _optional_text(entry.get("webpage_url") or entry.get("url"))
            duration = _optional_int(entry.get("duration"))
            uploader = _optional_text(entry.get("uploader") or entry.get("creator") or entry.get("channel"))
            if not title or not url:
                continue
            candidate = Candidate(
                title=title,
                url=url,
                duration_seconds=duration,
                score=score_public_external_candidate(metadata, title, uploader, duration),
                artist=uploader,
                album=_optional_text(entry.get("webpage_url")),
                source="soundcloud",
                video_type=_optional_text(entry.get("ie_key") or entry.get("extractor")),
            )
            if public_external_candidate_is_match(metadata, candidate):
                candidates.append(candidate)
        if candidates:
            return max(candidates, key=lambda item: item.score)

    if not candidates:
        raise DownloadError("SoundCloud 没有候选通过严格匹配。")
    return max(candidates, key=lambda item: item.score)


def select_netease_candidate(metadata: TrackMetadata, query: str, *, downloads_only: bool = False) -> Candidate:
    candidates: list[Candidate] = []
    headers = {
        "user-agent": "Mozilla/5.0",
        "referer": "https://music.163.com/",
    }
    try:
        with httpx.Client(timeout=HTTP_FALLBACK_TIMEOUT, follow_redirects=True, headers=headers) as client:
            for search_query in build_netease_search_queries(metadata, query):
                # Suggestions don't establish download rights.
                if not downloads_only:
                    suggest_response = client.get(
                        NETEASE_SUGGEST_ENDPOINT,
                        params={"s": search_query, "csrf_token": ""},
                    )
                    if suggest_response.status_code < 400:
                        suggest_data: dict[str, Any] = suggest_response.json()
                        candidates.extend(netease_search_data_to_candidates(metadata, suggest_data))

                response = client.get(
                    NETEASE_SEARCH_ENDPOINT,
                    params={"s": search_query, "type": 1, "offset": 0, "limit": 10},
                )
                if response.status_code >= 400:
                    continue
                data: dict[str, Any] = response.json()
                candidates.extend(netease_search_data_to_candidates(metadata, data, downloads_only=downloads_only))
    except Exception as exc:
        raise DownloadError(f"搜索网易云音乐失败：{exc}") from exc

    strict_candidates = [candidate for candidate in candidates if netease_candidate_is_match(metadata, candidate)]
    if not strict_candidates:
        details = "; ".join(candidate_debug_line(item) for item in sorted(candidates, key=lambda item: item.score, reverse=True)[:5])
        raise DownloadError(f"网易云音乐没有候选通过严格匹配。候选：{details}")
    return max(strict_candidates, key=lambda item: item.score)


def build_netease_search_queries(metadata: TrackMetadata, fallback_query: str) -> list[str]:
    queries = [
        " ".join(part for part in [metadata.artist, metadata.title] if part),
        fallback_query,
    ]
    if metadata.album:
        queries.append(" ".join(part for part in [metadata.artist, metadata.title, metadata.album] if part))
    if metadata.isrc:
        queries.append(" ".join(part for part in [metadata.isrc, metadata.title, metadata.artist] if part))

    seen = set()
    unique = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in seen:
            unique.append(cleaned)
            seen.add(cleaned)
    return unique


def netease_search_data_to_candidates(
    metadata: TrackMetadata, data: dict[str, Any], *, downloads_only: bool = False,
) -> list[Candidate]:
    songs = data.get("result", {}).get("songs") if isinstance(data.get("result"), dict) else None
    if not isinstance(songs, list):
        return []

    candidates: list[Candidate] = []
    seen_ids: set[int] = set()
    for song in songs:
        if not isinstance(song, dict):
            continue
        song_id = _optional_int(song.get("id"))
        title = _optional_text(song.get("name"))
        if not song_id or not title or song_id in seen_ids:
            continue
        if not netease_song_is_publicly_playable(song):
            continue
        if downloads_only and not netease_download_allowed(song):
            continue
        seen_ids.add(song_id)

        artist = _join_netease_artists(song.get("ar") or song.get("artists"))
        album = _extract_netease_album(song.get("al") or song.get("album"))
        duration_ms = _optional_int(song.get("dt") or song.get("duration"))
        duration = round(duration_ms / 1000) if duration_ms and duration_ms > 1000 else duration_ms
        url = f"https://music.163.com/#/song?id={song_id}"
        candidates.append(
            Candidate(
                title=title,
                url=url,
                duration_seconds=duration,
                score=score_netease_candidate(metadata, title, artist, album, duration),
                artist=artist,
                album=album,
                source="netease",
                video_type="netease:song",
            )
        )
    return candidates


def netease_song_is_publicly_playable(song: dict[str, Any]) -> bool:
    song_status = _optional_int(song.get("status"))
    if song_status is not None and song_status < 0:
        return False

    privilege = song.get("privilege")
    if not isinstance(privilege, dict):
        return True

    status = _optional_int(privilege.get("st"))
    if status is not None and status < 0:
        return False

    playable_bitrate = _optional_int(privilege.get("pl"))
    free_trial = privilege.get("freeTrialPrivilege")
    has_free_trial = isinstance(free_trial, dict) and bool(free_trial.get("resConsumable"))
    if playable_bitrate is not None and playable_bitrate <= 0 and not has_free_trial:
        return False

    return True


def netease_candidate_is_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if candidate.source != "netease":
        return False
    if candidate.preview_seconds is not None:
        return False
    if not candidate.duration_seconds or not metadata.duration_seconds:
        return False
    if abs(metadata.duration_seconds - candidate.duration_seconds) > 5:
        return False

    candidate_context = f"{candidate.title} {candidate.album or ''}"
    expected_context = f"{metadata.title} {metadata.album or ''}"
    if has_version_marker_mismatch(expected_context, candidate_context):
        if not is_remaster_metadata_mismatch_with_close_duration(metadata, candidate):
            return False
    if has_extra_forbidden_words(metadata.title, candidate_context):
        return False
    if (
        not candidate_title_matches(metadata, candidate)
        and not is_exact_title_duration_with_any_artist_match(metadata, candidate)
        and not is_high_confidence_title_duration_match(metadata, candidate)
    ):
        return False

    if not metadata.artist:
        return False
    if candidate.artist and artist_matches(metadata.artist, candidate.artist):
        return True
    return is_exact_title_duration_with_any_artist_match(metadata, candidate)


def score_netease_candidate(metadata: TrackMetadata, title: str, artist: str | None, album: str | None, duration_seconds: int | None) -> int:
    score = score_structured_candidate(metadata, title, artist, album, duration_seconds) + 260
    if metadata.duration_seconds and duration_seconds:
        diff = abs(metadata.duration_seconds - duration_seconds)
        score += max(0, 100 - diff * 20)
    if has_extra_forbidden_words(metadata.title, f"{title} {album or ''}"):
        score -= 300
    return score


def build_public_external_search_queries(metadata: TrackMetadata, fallback_query: str) -> list[str]:
    queries = [
        " ".join(part for part in [metadata.artist, metadata.title] if part),
        fallback_query,
    ]
    if metadata.album:
        queries.append(" ".join(part for part in [metadata.artist, metadata.title, metadata.album] if part))

    seen = set()
    unique = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in seen:
            unique.append(cleaned)
            seen.add(cleaned)
    return unique


def candidate_debug_line(candidate: Candidate) -> str:
    artist = f" / {candidate.artist}" if candidate.artist else ""
    album = f" / {candidate.album}" if candidate.album else ""
    duration = f" / {candidate.duration_seconds}s" if candidate.duration_seconds else ""
    return f"{candidate.score}: {candidate.title}{artist}{album}{duration}"


def candidate_is_strict_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    """Refuse candidates that aren't convincingly the same recording.

    Hard rejections (instant fail):
      - Not from an enabled strict source
      - YouTube Music result is not the official audio track type (ATV)
      - Title is clearly a different song
      - Artist names don't share a primary artist
      - Duration differs wildly from the original music link
      - Duration differs by more than 5 seconds
    """
    if candidate.source.startswith("provider_"):
        return provider_candidate_is_match(metadata, candidate)

    if candidate.source == "youtube_music_spotdl":
        return candidate_is_spotdl_like_match(metadata, candidate)

    if candidate.source == "youtube_official":
        return official_youtube_candidate_is_match(metadata, candidate)

    if candidate.source == "soundcloud":
        return public_external_candidate_is_match(metadata, candidate)

    if candidate.source == "netease":
        return netease_candidate_is_match(metadata, candidate)

    if candidate.source not in {"youtube_music", "songlink_youtube_music"}:
        return False

    if candidate.video_type != "MUSIC_VIDEO_TYPE_ATV":
        return False

    if (
        not candidate_title_matches(metadata, candidate)
        and not is_exact_title_duration_with_any_artist_match(metadata, candidate)
        and not is_high_confidence_title_duration_match(metadata, candidate)
    ):
        return False

    if metadata.artist:
        if candidate.artist:
            if not artist_matches(metadata.artist, candidate.artist):
                if (
                    not is_cjk_title_with_close_duration(metadata, candidate)
                    and not is_exact_album_title_duration_match(metadata, candidate)
                    and not is_exact_title_duration_with_any_artist_match(metadata, candidate)
                    and not is_high_confidence_title_duration_match(metadata, candidate)
                ):
                    return False
        elif normalize_for_match(metadata.artist) not in normalize_for_match(candidate.title):
            return False

    if metadata.duration_seconds:
        if not candidate.duration_seconds:
            return False
        diff = abs(metadata.duration_seconds - candidate.duration_seconds)
        if diff > 5:
            return False
    return True


def official_youtube_candidate_is_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if candidate.source != "youtube_official":
        return False
    if not candidate.duration_seconds or not metadata.duration_seconds:
        return False
    if abs(metadata.duration_seconds - candidate.duration_seconds) > 3:
        return False

    title_norm = normalize_for_match(candidate.title)
    artist_norm = normalize_for_match(metadata.artist or "")
    title_core = normalize_title_core_for_match(metadata.title)
    if not title_core or not token_sequence_contains(title_norm, title_core):
        return False

    uploader_norm = normalize_for_match(candidate.artist or "")
    if artist_norm and artist_norm not in title_norm and artist_norm not in uploader_norm:
        return False

    official_terms = ("official audio", "official video", "official music video", "official lyric video")
    if not any(term in title_norm for term in official_terms):
        return False

    rejected_terms = ("karaoke", "cover", "tribute", "reaction", "tutorial", "loop", "sped", "slowed", "nightcore")
    if any(term in title_norm for term in rejected_terms):
        return False
    if "lyrics" in title_norm and "official lyric video" not in title_norm:
        return False
    return True


def public_external_candidate_is_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if candidate.source != "soundcloud":
        return False
    if not candidate.duration_seconds or not metadata.duration_seconds:
        return False
    if abs(metadata.duration_seconds - candidate.duration_seconds) > 4:
        return False

    candidate_context = f"{candidate.title} {candidate.artist or ''} {candidate.album or ''}"
    expected_context = f"{metadata.title} {metadata.album or ''}"
    if has_version_marker_mismatch(expected_context, candidate_context):
        return False
    if has_extra_forbidden_words(metadata.title, candidate_context):
        return False
    if not candidate_title_matches(metadata, candidate) and not is_exact_title_duration_with_any_artist_match(metadata, candidate):
        return False

    # A repost can repeat the exact artist and title in its name. Check the uploader independently.
    if not metadata.artist or not candidate.artist:
        return False
    credits = [metadata.artist, *split_artist_names(metadata.artist)]
    return candidate.artist.strip().casefold() in {credit.strip().casefold() for credit in credits}


def score_public_external_candidate(metadata: TrackMetadata, title: str, uploader: str | None, duration_seconds: int | None) -> int:
    score = 420
    if candidate_title_matches(metadata, Candidate(title=title, url="", duration_seconds=duration_seconds, score=0, artist=uploader, source="soundcloud")):
        score += 220
    if metadata.artist and uploader and artist_matches(metadata.artist, uploader):
        score += 180
    if metadata.duration_seconds and duration_seconds:
        diff = abs(metadata.duration_seconds - duration_seconds)
        score += max(0, 120 - diff * 30)
    if has_extra_forbidden_words(metadata.title, f"{title} {uploader or ''}"):
        score -= 300
    return score


def score_official_youtube_candidate(metadata: TrackMetadata, title: str, uploader: str | None, duration_seconds: int | None) -> int:
    score = 500
    title_norm = normalize_for_match(title)
    uploader_norm = normalize_for_match(uploader or "")
    artist_norm = normalize_for_match(metadata.artist or "")
    if artist_norm and (artist_norm in title_norm or artist_norm in uploader_norm):
        score += 200
    if metadata.duration_seconds and duration_seconds:
        diff = abs(metadata.duration_seconds - duration_seconds)
        score += max(0, 120 - diff * 30)
    if "official audio" in title_norm:
        score += 80
    elif "official lyric video" in title_norm:
        score += 50
    elif "official video" in title_norm or "official music video" in title_norm:
        score += 30
    return score


def score_structured_candidate(
    metadata: TrackMetadata,
    title: str,
    artist: str | None,
    album: str | None,
    duration_seconds: int | None,
) -> int:
    score = 0
    if normalize_title_for_match(metadata.title) == normalize_title_for_match(title):
        score += EXACT_TITLE_SCORE
    elif title_matches(metadata.title, title):
        score += 320

    if metadata.artist and artist and artist_matches(metadata.artist, artist):
        score += ARTIST_SCORE

    if metadata.album and album and loose_text_matches(metadata.album, album):
        score += ALBUM_SCORE

    if metadata.duration_seconds and duration_seconds:
        diff = abs(metadata.duration_seconds - duration_seconds)
        if diff <= 2:
            score += CLOSE_DURATION_SCORE
        elif diff <= 5:
            score += 120

    return score


def build_search_query(metadata: TrackMetadata) -> str:
    parts = [metadata.title]
    if metadata.artist:
        parts.append(metadata.artist)
    parts.append("official audio")
    return " ".join(part for part in parts if part)


def build_youtube_music_search_queries(metadata: TrackMetadata, fallback_query: str) -> list[str]:
    queries = [fallback_query]
    if metadata.album:
        album_query = " ".join(part for part in [metadata.title, metadata.artist, metadata.album] if part)
        queries.append(album_query)
    compact_title = re.sub(r"['’]", "", metadata.title)
    if compact_title != metadata.title:
        queries.append(" ".join(part for part in [compact_title, metadata.artist, metadata.album] if part))

    seen = set()
    unique = []
    for query in queries:
        cleaned = " ".join(query.split())
        if cleaned and cleaned not in seen:
            unique.append(cleaned)
            seen.add(cleaned)
    return unique


def build_output_name(metadata: TrackMetadata, fallback: str) -> str:
    if metadata.artist:
        return f"{metadata.artist} - {metadata.title}"
    return metadata.title or fallback


def build_unique_base_name(metadata: TrackMetadata, fallback: str, output_id: str | None = None) -> str:
    unique_id = output_job_tag(output_id or "") or uuid.uuid4().hex
    readable_name = safe_filename(build_output_name(metadata, fallback))[:100].rstrip()
    return f"{readable_name}-{unique_id}"


def normalize_title_for_match(value: str) -> str:
    value = re.sub(
        r"\s*[\(\[]\s*(?:feat\.?|featuring|ft\.?|with)\b[^\(\)\[\]]*?[\)\]]",
        " ",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(r"\s+(?:feat\.?|featuring|ft\.?)\s+.*$", " ", value, flags=re.IGNORECASE)
    return normalize_for_match(value)


def title_matches(expected: str, actual: str) -> bool:
    """True if `actual` represents the same title/version as `expected`."""
    if has_version_marker_mismatch(expected, actual):
        return False
    return title_cores_match(expected, actual)


def candidate_title_matches(metadata: TrackMetadata, candidate: Candidate) -> bool:
    expected_context = f"{metadata.title} {metadata.album or ''}"
    actual_context = f"{candidate.title} {candidate.album or ''}"
    if has_version_marker_mismatch(expected_context, actual_context):
        if is_remaster_metadata_mismatch_with_close_duration(metadata, candidate):
            return title_cores_match(metadata.title, candidate.title)
        return False
    return title_cores_match(metadata.title, candidate.title)


def title_cores_match(expected: str, actual: str) -> bool:
    expected_norm = normalize_title_core_for_match(expected)
    actual_norm = normalize_title_core_for_match(actual)
    if not expected_norm or not actual_norm:
        return False
    if expected_norm == actual_norm:
        return True
    if actual_norm.startswith(expected_norm + " ") and len(actual_norm.split()) <= len(expected_norm.split()) + 6:
        return True
    return token_sequence_contains(actual_norm, expected_norm) and len(actual_norm.split()) <= len(expected_norm.split()) + 6


def title_cores_match_with_catalog_prefix(expected: str, actual: str) -> bool:
    if title_cores_match(expected, actual):
        return True
    expected_suffix = expected.split(":", 1)[1].strip() if ":" in expected else ""
    actual_suffix = actual.split(":", 1)[1].strip() if ":" in actual else ""
    if expected_suffix and title_cores_match(expected_suffix, actual):
        return True
    if actual_suffix and title_cores_match(expected, actual_suffix):
        return True
    if expected_suffix and actual_suffix and title_cores_match(expected_suffix, actual_suffix):
        return True
    return False


def token_sequence_contains(haystack: str, needle: str) -> bool:
    haystack_tokens = haystack.split()
    needle_tokens = needle.split()
    if not haystack_tokens or not needle_tokens or len(needle_tokens) > len(haystack_tokens):
        return False
    width = len(needle_tokens)
    return any(haystack_tokens[index : index + width] == needle_tokens for index in range(len(haystack_tokens) - width + 1))


def is_cjk_title_with_close_duration(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if not has_cjk(metadata.title):
        return False
    if not title_cores_match(metadata.title, candidate.title):
        return False
    if not metadata.duration_seconds or not candidate.duration_seconds:
        return False
    return abs(metadata.duration_seconds - candidate.duration_seconds) <= 2


def is_exact_album_title_duration_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if not title_cores_match(metadata.title, candidate.title):
        return False
    if not metadata.album or not candidate.album or not loose_text_matches(metadata.album, candidate.album):
        return False
    if not metadata.duration_seconds or not candidate.duration_seconds:
        return False
    return abs(metadata.duration_seconds - candidate.duration_seconds) <= 2


def is_exact_title_duration_with_any_artist_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    if has_version_marker_mismatch(f"{metadata.title} {metadata.album or ''}", f"{candidate.title} {candidate.album or ''}"):
        return False
    if not title_cores_match_with_catalog_prefix(metadata.title, candidate.title):
        return False
    if not metadata.duration_seconds or not candidate.duration_seconds:
        return False
    if abs(metadata.duration_seconds - candidate.duration_seconds) > 2:
        return False
    if not metadata.artist or not candidate.artist:
        return False
    expected_artists = split_artist_names(metadata.artist)
    actual_artists = split_artist_names(candidate.artist)
    if not expected_artists or not actual_artists:
        return False
    return any(
        artist_matches(expected, actual)
        for expected in expected_artists
        for actual in actual_artists
    )


def is_high_confidence_title_duration_match(metadata: TrackMetadata, candidate: Candidate) -> bool:
    """Accept reordered long titles only when duration and artist evidence are strong."""
    expected_context = f"{metadata.title} {metadata.album or ''}"
    actual_context = f"{candidate.title} {candidate.album or ''}"
    if has_version_marker_mismatch(expected_context, actual_context):
        if not is_remaster_metadata_mismatch_with_close_duration(metadata, candidate):
            return False
    if has_extra_forbidden_words(metadata.title, actual_context):
        return False
    if not metadata.duration_seconds or not candidate.duration_seconds:
        return False
    if abs(metadata.duration_seconds - candidate.duration_seconds) > 2:
        return False
    if not metadata.artist or not candidate.artist:
        return False
    if not any_artist_pair_matches(metadata.artist, candidate.artist):
        return False

    if raw_titles_equivalent(metadata.title, candidate.title):
        return True

    expected_tokens = significant_title_tokens(metadata.title)
    actual_tokens = significant_title_tokens(candidate.title)
    if not expected_tokens or not actual_tokens:
        return False
    overlap = len(expected_tokens & actual_tokens)
    shorter = min(len(expected_tokens), len(actual_tokens))
    longer = max(len(expected_tokens), len(actual_tokens))
    if overlap < min(3, shorter):
        return False
    if overlap / shorter >= 0.78 and overlap / longer >= 0.46:
        return True
    return False


def any_artist_pair_matches(expected: str, actual: str) -> bool:
    expected_artists = split_artist_names(expected)
    actual_artists = split_artist_names(actual)
    if not expected_artists or not actual_artists:
        return False
    return any(
        artist_matches(left, right)
        for left in expected_artists
        for right in actual_artists
    )


def raw_titles_equivalent(expected: str, actual: str) -> bool:
    left = re.sub(r"\s+", "", expected.casefold())
    right = re.sub(r"\s+", "", actual.casefold())
    return bool(left and right and left == right)


def significant_title_tokens(value: str) -> set[str]:
    tokens = normalized_tokens(normalize_title_core_for_match(value))
    if tokens:
        return {token for token in tokens if token not in CLASSICAL_TITLE_TOKENS}
    compact = re.sub(r"\s+", "", value.casefold())
    return {compact} if compact else set()


def is_remaster_metadata_mismatch_with_close_duration(metadata: TrackMetadata, candidate: Candidate) -> bool:
    expected_context = f"{metadata.title} {metadata.album or ''}"
    actual_context = f"{candidate.title} {candidate.album or ''}"
    expected_markers = version_markers(expected_context)
    actual_markers = version_markers(actual_context)
    if expected_markers == actual_markers:
        return False
    if expected_markers != {"remaster"} or actual_markers:
        return False
    if not metadata.duration_seconds or not candidate.duration_seconds:
        return False
    return abs(metadata.duration_seconds - candidate.duration_seconds) <= 2


def has_cjk(value: str) -> bool:
    return bool(re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", value))


def normalize_title_core_for_match(value: str) -> str:
    value = re.sub(
        r"\s*[\(\[][^\(\)\[\]]*?(?:remix|remaster|remastered|edit|mix|remake|rework|"
        r"acoustic|live|instrumental|karaoke|sped|slowed|nightcore|extended|radio)"
        r"[^\(\)\[\]]*?[\)\]]",
        " ",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\s*-\s+(?:[^-]*?(?:remix|remaster|remastered|edit|mix|remake|rework|"
        r"acoustic|live|instrumental|karaoke|sped|slowed|nightcore|extended|radio)\b).*$",
        " ",
        value,
        flags=re.IGNORECASE,
    )
    return normalize_title_for_match(value)


def has_version_marker_mismatch(expected: str, actual: str) -> bool:
    expected_markers = version_markers(expected)
    actual_markers = version_markers(actual)
    return expected_markers != actual_markers


def version_markers(value: str) -> set[str]:
    words = set(normalize_for_match(value).split())
    aliases = {
        "remastered": "remaster",
        "feat": "feat",
        "featuring": "feat",
        "ft": "feat",
    }
    markers = {
        "remix", "mix", "remake", "rework", "edit", "extended",
        "remaster", "remastered", "live", "acoustic",
        "instrumental", "karaoke", "sped", "slowed", "nightcore", "cover",
        "demo",
    }
    return {aliases.get(word, word) for word in words if word in markers}


def loose_text_matches(expected: str, actual: str) -> bool:
    expected_norm = normalize_for_match(expected)
    actual_norm = normalize_for_match(actual)
    if not expected_norm or not actual_norm:
        return False
    return expected_norm == actual_norm or expected_norm in actual_norm or actual_norm in expected_norm


def _join_ytmusic_artists(value: Any) -> str | None:
    if not isinstance(value, list):
        return None
    names = []
    for item in value:
        if isinstance(item, dict):
            name = _optional_text(item.get("name"))
            if not name:
                continue
            # A nonbreaking space can make ytmusicapi treat a play count as an unlinked artist.
            if not item.get("id") and re.fullmatch(
                r"\d[\d.,\s]*(?:[KMB]|Tsd\.?|Mio\.?|Mrd\.?)?\s+(?:views?|plays?|Wiedergaben?|Aufrufe?)",
                name, re.IGNORECASE,
            ):
                continue
            names.append(name)
    return ", ".join(names) if names else None


def _join_netease_artists(value: Any) -> str | None:
    if not isinstance(value, list):
        return None
    names = []
    for item in value:
        if isinstance(item, dict):
            name = _optional_text(item.get("name"))
            if name:
                names.append(name)
    return ", ".join(names) if names else None


def _join_text_items(value: Any) -> str | None:
    if not isinstance(value, list):
        return None
    names = [_optional_text(item) for item in value]
    names = [item for item in names if item]
    return ", ".join(names) if names else None


def _extract_netease_album(value: Any) -> str | None:
    if isinstance(value, dict):
        return _optional_text(value.get("name"))
    return None


def _join_spotify_artists(value: Any) -> str | None:
    if not isinstance(value, list):
        return None
    names = []
    for item in value:
        if isinstance(item, dict):
            name = _optional_text(item.get("name"))
            if name:
                names.append(name)
    return ", ".join(names) if names else None


def _extract_spotify_album(value: Any) -> str | None:
    if isinstance(value, dict):
        return _optional_text(value.get("name"))
    return None


def _extract_spotify_external_id(data: dict[str, Any], external_type: str) -> str | None:
    external_ids = data.get("external_id")
    if not isinstance(external_ids, list):
        return None
    for item in external_ids:
        if not isinstance(item, dict):
            continue
        item_type = _optional_text(item.get("type"))
        if item_type and item_type.lower() == external_type.lower():
            return _optional_text(item.get("id"))
    return None


def _extract_spotify_cover(album_data: Any) -> str | None:
    if not isinstance(album_data, dict):
        return None
    cover_group = album_data.get("cover_group")
    if not isinstance(cover_group, dict):
        return None
    images = cover_group.get("image")
    if not isinstance(images, list):
        return None
    best_url = None
    best_width = -1
    for image in images:
        if not isinstance(image, dict):
            continue
        file_id = _optional_text(image.get("file_id"))
        width = _optional_int(image.get("width")) or 0
        if file_id and width >= best_width:
            best_width = width
            best_url = f"https://i.scdn.co/image/{file_id}"
    return best_url


def _extract_ytmusic_album(value: dict[str, Any]) -> str | None:
    album = value.get("album")
    if isinstance(album, dict):
        return _optional_text(album.get("name"))
    return None


def _extract_ytmusic_song_thumbnail(value: dict[str, Any]) -> str | None:
    thumbnails = value.get("videoDetails", {}).get("thumbnail", {}).get("thumbnails")
    if not isinstance(thumbnails, list):
        return None
    best_url = None
    best_width = -1
    for item in thumbnails:
        if not isinstance(item, dict):
            continue
        url = _optional_text(item.get("url"))
        width = _optional_int(item.get("width")) or 0
        if url and width >= best_width:
            best_url = url
            best_width = width
    return best_url


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any) -> int | None:
    try:
        if value is None:
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _platform_url(links: Any, platform: str) -> str | None:
    if not isinstance(links, dict):
        return None
    item = links.get(platform)
    if not isinstance(item, dict):
        return None
    return _optional_text(item.get("url"))


def _pick_direct_audio_page_url(links: dict[str, Any]) -> str | None:
    for platform in ("youtubeMusic", "youtube"):
        url = _platform_url(links, platform)
        if url:
            return url
    return None


def _extract_deezer_track_id(url: str | None) -> str | None:
    if not url:
        return None
    match = re.search(r"deezer\.com/(?:[a-z]{2}/)?track/(\d+)", url)
    return match.group(1) if match else None


def extract_youtube_video_id(url: str | None) -> str | None:
    if not url:
        return None
    patterns = [
        r"[?&]v=([A-Za-z0-9_-]{6,})",
        r"youtu\.be/([A-Za-z0-9_-]{6,})",
        r"/embed/([A-Za-z0-9_-]{6,})",
        r"/watch/([A-Za-z0-9_-]{6,})",
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def _extract_deezer_artist(data: dict[str, Any]) -> str | None:
    artist = data.get("artist")
    if isinstance(artist, dict):
        return _optional_text(artist.get("name"))
    return None


def _extract_deezer_album(data: dict[str, Any]) -> str | None:
    album = data.get("album")
    if isinstance(album, dict):
        return _optional_text(album.get("title"))
    return None


def _extract_deezer_cover(data: dict[str, Any]) -> str | None:
    album = data.get("album")
    if not isinstance(album, dict):
        return None
    for key in ("cover_xl", "cover_big", "cover_medium"):
        value = _optional_text(album.get(key))
        if value:
            if "d41d8cd98f00b204e9800998ecf8427e" in value:
                continue
            return value
    return None


def _first_entry(info: dict[str, Any] | None) -> dict[str, Any]:
    if not info:
        return {}
    entries = info.get("entries")
    if isinstance(entries, list) and entries:
        first = entries[0]
        return first if isinstance(first, dict) else {}
    return info
