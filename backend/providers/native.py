"""Public original downloads. Search results and stream/preview URLs do not confer permission."""
from __future__ import annotations

import html
import logging
import os
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from ..access import app_mode
from ..errors import ErrorCode
from ..models import DownloadError, ProviderMatch, TrackMetadata
from ..services.audio_validation import SourceAudioProbes, probe_downloaded_audio
from ..text_matching import split_artist_names


USER_AGENT = "SPtoMP3/1.0 (https://github.com/NENGXT/sptomp3; public music lookup)"
INCOMPETECH = "https://incompetech.com/music/royalty-free/"
BUCKLEY = "https://www.scottbuckley.com.au/library/"
AUDIUS = "https://api.audius.co/v1/tracks/"
COMMONS = "https://commons.wikimedia.org/"
FREE_TO_USE = "https://api.freetouse.com/v3/music/tracks/search"
NETEASE_SEARCH_ENDPOINT = "https://music.163.com/api/cloudsearch/pc"


def _get(client: httpx.Client, url: str, **params: Any) -> Any:
    host = httpx.URL(url).host
    try:
        response = client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        raise DownloadError(f"{host} HTTP {status}", code=ErrorCode.SOURCE_UNAVAILABLE,
                            retryable=status in {408, 429} or status >= 500) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise DownloadError(f"{host} 请求失败 ({type(exc).__name__})",
                            code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True) from exc
    if isinstance(payload, dict) and payload.get("error"):
        code = _dict(payload["error"]).get("code")
        reason = code if isinstance(code, str) and re.fullmatch(r"[\w-]{1,60}", code) else "API error"
        raise DownloadError(f"{host} {reason}", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    return payload


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict]:
    if not isinstance(value, list):
        raise DownloadError("音源目录返回的数据格式异常。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    return [row for row in value if isinstance(row, dict)]


def _key(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", value).casefold()))


def same_recording_title(expected: str, actual: str, *, verified: bool = False) -> bool:
    # Preserve the whole version name, including the remixer. Ignore only separators and case.
    def title_key(value: str) -> str:
        if verified:
            # Some scores identify the same numbered movement as "No. 1" or "1".
            value = re.sub(r"\bNo\.?\s+(?=\d)", "", value, flags=re.I)
        return _key(value)

    key = title_key(expected)
    return bool(key and key == title_key(actual))


def _same_id(metadata: TrackMetadata, value: str | None) -> bool:
    return bool(metadata.isrc and isinstance(value, str) and metadata.isrc.upper() == value.upper())


def _close(metadata: TrackMetadata, seconds: int) -> bool:
    return bool(metadata.duration_seconds and seconds > 0 and abs(seconds - metadata.duration_seconds) <= 2)


def search_personal_library(metadata: TrackMetadata, probes: SourceAudioProbes | None = None) -> list[ProviderMatch]:
    """Only inspect an explicitly designated music library. Filenames are a prefilter, never proof."""
    configured = os.environ.get("SPTOMP3_AUTHORIZED_AUDIO_DIR")
    if not configured or app_mode() != "personal":
        return []
    root = Path(configured).expanduser()
    if not root.is_dir() or root.is_symlink():
        raise DownloadError("授权音频目录不存在或为符号链接。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=False)
    matches = []
    title_key = _key(metadata.title)
    for path in root.absolute().rglob("*"):
        if path.suffix.lower() not in {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".alac", ".ogg", ".opus", ".webm"}:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if not ((title_key and title_key in _key(path.stem))
                or (metadata.isrc and metadata.isrc.upper() in path.stem.upper())):
            continue
        try:
            if probes is not None:
                probes.check_unchanged(path)
            info = probe_downloaded_audio(path)
        except DownloadError as exc:
            logging.getLogger(__name__).warning("授权目录中的候选文件不可读 (%s)", exc.code.value)
            continue
        title, artist, album = info["tag_title"], info["tag_artist"], info["tag_album"]
        isrc, duration = info["tag_isrc"], info["duration_seconds"]
        verified = _same_id(metadata, isrc)
        if not title or not artist or not duration or not _close(metadata, duration):
            continue
        if not verified and (isrc or not album or _key(album) != _key(metadata.album or "")
                             or _key(artist) != _key(metadata.artist or "")):
            continue
        if not same_recording_title(metadata.title, title, verified=verified):
            continue
        if not set(map(_key, split_artist_names(artist))) & set(map(_key, split_artist_names(metadata.artist or ""))):
            continue
        matches.append(ProviderMatch("library", title, artist, album, duration, isrc, None, str(path), 0,
                                     isrc_verified=verified, download_allowed=True))
    return matches


def search_incompetech(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    artist = "Kevin MacLeod"
    if not metadata.isrc or artist not in split_artist_names(metadata.artist or ""):
        return []
    for row in _rows(_get(client, INCOMPETECH + "pieces.json")):
        if not _same_id(metadata, row.get("isrc")) or _key(str(row.get("title"))) != _key(metadata.title):
            continue
        name = str(row.get("filename"))
        length = re.fullmatch(r"(\d{1,2}):([0-5]\d):([0-5]\d)", str(row.get("length")))
        if not length or not re.fullmatch(r"[^/\\?#%]+\.mp3", name, re.I):
            continue
        hours, minutes, seconds = map(int, length.groups())
        duration = hours * 3600 + minutes * 60 + seconds
        if _close(metadata, duration):
            return [ProviderMatch(
                "incompetech", row["title"], artist, None, duration, row["isrc"],
                INCOMPETECH + "index.html?isrc=" + quote(row["isrc"], safe=""),
                INCOMPETECH + "mp3-royaltyfree/" + quote(name, safe=""), 0,
                isrc_verified=True, download_allowed=True,
            )]
    return []


def search_scott_buckley(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    artist = "Scott Buckley"
    if _key(metadata.artist or "") != _key(artist):
        return []
    posts = _get(client, BUCKLEY + "wp-json/wp/v2/posts", search=metadata.title,
                 per_page=5, _fields="title,link,content", **{"search_columns[]": "post_title"})
    for post in _rows(posts):
        title = html.unescape(str(_dict(post.get("title")).get("rendered", "")))
        page = str(post.get("link"))
        content = str(_dict(post.get("content")).get("rendered", ""))
        if _key(title) != _key(metadata.title) or not page.startswith(BUCKLEY):
            continue
        if not re.search(r'href="https?://creativecommons\.org/licenses/by/4\.0/"', content):
            continue
        links = re.findall(r'<a [^>]*href="([^"]+\.mp3)"[^>]*>\s*MP3(?: \(Full Mix\))?\s*</a>', content, re.I)
        if len(links) != 1:
            continue
        # Older posts used http for the same library. Only fetch from its HTTPS origin.
        url = re.sub(r"^http://", "https://", links[0])
        if url.startswith(BUCKLEY + "wp-content/uploads/"):
            # WordPress has no duration. Only the measured full file can establish it.
            return [ProviderMatch("scott_buckley", title, artist, None, None, None,
                                  page, url, 0, download_allowed=True)]
    return []


def _audius_title(metadata: TrackMetadata, title: str, artist: str) -> str | None:
    # Accept "Artist - Song (Name Remix)" only when the entire prefix is credited on Spotify.
    names = {_key(name) for name in split_artist_names(metadata.artist or "")}
    if not artist or _key(artist) not in names:
        return None
    if _key(title) != _key(metadata.title):
        parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
        if len(parts) != 2 or _key(parts[1]) != _key(metadata.title):
            return None
        credited = {_key(name) for name in split_artist_names(parts[0])}
        if not credited or not credited.issubset(names):
            return None
        title = parts[1]
    return title


def search_audius(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    query = f"{metadata.title} {(metadata.artist or '').split(',')[0]}"
    payload = _get(client, AUDIUS + "search", query=query, only_downloadable="true", limit=15, app_name="SPtoMP3")
    matches = []
    for row in _rows(_dict(payload).get("data")):
        if (row.get("is_downloadable") is not True or row.get("is_original_available") is not True
                or row.get("is_download_gated") is not False or row.get("download_conditions")
                or _dict(row.get("access")).get("download") is not True or row.get("is_available") is not True
                or row.get("stem_of") or row.get("is_unlisted") or row.get("is_delete")):
            continue
        user = _dict(row.get("user"))
        artist = str(user.get("name") or "")
        title = _audius_title(metadata, str(row.get("title") or ""), artist)
        isrc = str(row.get("isrc") or "").strip() or None
        verified = _same_id(metadata, isrc)
        if not title or (metadata.isrc and isrc and not verified) or (not verified and user.get("is_verified") is not True):
            continue
        track_id, path, duration = str(row.get("id") or ""), str(row.get("permalink") or ""), row.get("duration")
        if not re.fullmatch(r"[a-zA-Z0-9]{3,24}", track_id) or not re.fullmatch(r"/[\w.-]+/[^/?#\\]+", path):
            continue
        if not isinstance(duration, int) or not _close(metadata, duration):
            continue
        # Use the documented download endpoint. Never use stream, preview, or signed node URLs from search.
        matches.append(ProviderMatch(
            "audius", title, artist, None, duration, isrc, "https://audius.co" + path,
            AUDIUS + track_id + "/download", 0, isrc_verified=verified, download_allowed=True,
        ))
    return matches


def _fields(rows: Any) -> dict:
    if not isinstance(rows, list):
        return {}
    return {row["name"]: row.get("value") for row in rows if isinstance(row, dict)
            and isinstance(row.get("name"), (str, int))}


def search_free_to_use(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    # Non-premium downloads are for the creator, not for redistribution to other users.
    if app_mode() != "personal" or not metadata.artist:
        return []
    artists = {_key(name) for name in metadata.artist.split(", ")}
    query = f"{metadata.title} {metadata.artist.split(', ')[0]}"
    payload = _get(client, FREE_TO_USE, query=query, limit=10)
    if _dict(payload).get("ok") is not True:
        raise DownloadError("Free To Use 检索响应异常。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    matches = []
    for row in _rows(payload.get("data")):
        if (row.get("status") != 1 or row.get("is_premium") is not False
                or _key(str(row.get("title") or "")) != _key(metadata.title)):
            continue
        credits = row.get("artists")
        if not isinstance(credits, list):
            continue
        names = [str(_dict(item[1] if isinstance(item, list) and len(item) == 2 else item).get("name") or "")
                 for item in credits]
        duration = row.get("duration")
        if not names or {_key(name) for name in names} != artists or not isinstance(duration, (int, float)):
            continue
        identifier = str(row.get("id") or "")
        url = str(_dict(row.get("files")).get("mp3") or "")
        if (not _close(metadata, round(duration)) or not re.fullmatch(r"[0-9a-f-]{36}", identifier)
                or not re.fullmatch(r"https://[a-z]+\.data\.freetouse\.com/music/tracks/" + identifier + r"/file/mp3/file\.mp3", url)):
            continue
        slug = "/".join(quote(_key(text).replace(" ", "-"), safe="") for text in (names[0], row["title"]))
        matches.append(ProviderMatch(
            "free_to_use", row["title"], ", ".join(names), None, round(duration), None,
            "https://freetouse.com/music/" + slug, url, 0, download_allowed=True,
        ))
    return matches


def netease_download_allowed(row: dict, *, minimum_bps: int = 1) -> bool:
    # Catalog maxima do not describe current access. Require a full free download, never a trial.
    rights = _dict(row.get("privilege"))
    return (
        row.get("fee") == rights.get("fee") == 0 and rights.get("st") == 0
        and isinstance(row.get("status", 0), int) and row.get("status", 0) >= 0
        and rights.get("dlLevel") != "none" and not _dict(rights.get("freeTrialPrivilege")).get("resConsumable")
        and all(type(rights.get(k)) is int and rights[k] >= minimum_bps for k in ("dl", "pl", "fl"))
    )


def search_netease_downloads(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    if app_mode() != "personal" or metadata.metadata_source != "spotify" or not metadata.artist or not metadata.album:
        return []
    artists = metadata.artist.split(", ")
    data = _get(client, NETEASE_SEARCH_ENDPOINT, s=f"{metadata.title} {artists[0]}", type=1, offset=0, limit=10)
    code = _dict(data).get("code")
    if code != 200 or not isinstance(data.get("result"), dict):
        status = code if isinstance(code, int) else "invalid response"
        raise DownloadError(f"网易云音乐检索失败 ({status})", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    matches = []
    for row in _rows(data["result"].get("songs", [])):
        if not netease_download_allowed(row, minimum_bps=320_000):
            continue
        title, album, duration, song_id = row.get("name"), _dict(row.get("al")).get("name"), row.get("dt"), row.get("id")
        if (not isinstance(song_id, int) or song_id <= 0 or not isinstance(duration, int)
                or not isinstance(title, str) or not isinstance(album, str)
                or _key(title) != _key(metadata.title) or _key(album) != _key(metadata.album)
                or abs(duration / 1000 - (metadata.duration_seconds or 0)) > 2):
            continue
        names = [artist.get("name") for artist in _rows(row.get("ar", []))]
        if not all(isinstance(name, str) for name in names) or sorted(map(_key, names)) != sorted(map(_key, artists)):
            continue
        isrc = row.get("isrc") or None
        if isrc and not _same_id(metadata, isrc):
            continue
        page = f"https://music.163.com/song?id={song_id}"
        matches.append(ProviderMatch(
            "netease", title, ", ".join(names), album, round(duration / 1000), isrc, page, page, 0,
            isrc_verified=_same_id(metadata, isrc), download_allowed=True,
        ))
    return matches


def search_commons(client: httpx.Client, metadata: TrackMetadata) -> list[ProviderMatch]:
    # File names alone are not recording identities. Commons exposes the FLAC's own Vorbis tags.
    if not metadata.isrc or not metadata.artist:
        return []
    catalog = re.search(r"\b(?:BWV|KV|RV|Hob|Op)\.?\s*\d+\b", metadata.title, re.I)
    names = metadata.artist.split(", ")
    artist = _key(names[-1] if catalog else names[0])
    title = _key(catalog.group() if catalog else metadata.title)
    if not artist or not title:
        return []
    payload = _get(
        client, COMMONS + "w/api.php", action="query", generator="search", gsrnamespace=6, gsrlimit=3,
        gsrsearch=f'intitle:"{artist}" intitle:"{title}" intitle:flac',
        prop="imageinfo", iiprop="url|mime|metadata|extmetadata", iiextmetadatafilter="License",
        format="json", formatversion=2,
    )
    if not isinstance(payload, dict) or ("query" not in payload and not payload.get("batchcomplete")):
        raise DownloadError("Wikimedia 检索响应异常。", code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True)
    matches = []
    for page in _rows(_dict(payload.get("query")).get("pages", [])):
        for info in _rows(page.get("imageinfo", [])):
            license_id = str(_dict(_dict(info.get("extmetadata")).get("License")).get("value"))
            if not re.fullmatch(r"pd|cc-zero|cc0|cc-by(?:-sa)?-[1-4]\.0", license_id):
                continue
            url = str(info.get("url")).split("?", 1)[0]
            link = str(info.get("descriptionurl"))
            if (info.get("mime") not in {"audio/flac", "audio/x-flac"} or not url.lower().endswith(".flac")
                    or not url.startswith("https://upload.wikimedia.org/wikipedia/commons/")
                    or not link.startswith(COMMONS + "wiki/File:")):
                continue
            fields = _fields(info.get("metadata"))
            comments = _fields(_fields(fields.get("flac")).get("comments"))
            tags = {k: next(iter(_fields(comments.get(k)).values()), None) for k in ("isrc", "title", "artist", "album")}
            seconds = fields.get("playtime_seconds")
            if (not _same_id(metadata, tags["isrc"]) or not isinstance(seconds, (int, float))
                    or not _close(metadata, round(seconds)) or not isinstance(tags["title"], str)
                    or not isinstance(tags["artist"], str) or _key(tags["artist"]) not in {_key(n) for n in names}):
                continue
            album = tags["album"] if isinstance(tags["album"], str) else None
            matches.append(ProviderMatch(
                "commons", tags["title"], tags["artist"], album, round(seconds), tags["isrc"],
                link, url, 0, isrc_verified=True, download_allowed=True,
            ))
    return matches


def search_public_originals(metadata: TrackMetadata) -> tuple[list[ProviderMatch], list[DownloadError]]:
    matches, errors = [], []
    with httpx.Client(timeout=6, headers={"User-Agent": USER_AGENT}) as client, ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            pool.submit(provider, client, metadata): getattr(provider, "__name__", "catalog")
            for provider in (search_incompetech, search_scott_buckley, search_commons, search_audius,
                             search_free_to_use, search_netease_downloads)
        }
        for future, name in futures.items():
            try:
                matches.extend(future.result())
            except DownloadError as exc:
                logging.getLogger(__name__).warning("原始音源检索失败 %s (%s)", name, exc)
                errors.append(exc)
            except (KeyError, ValueError, TypeError, OverflowError) as exc:
                # An invalid catalog response must not discard independent, verified sources.
                reason = f"{name} 目录响应异常 ({type(exc).__name__})"
                logging.getLogger(__name__).warning("%s", reason)
                errors.append(DownloadError(reason, code=ErrorCode.SOURCE_UNAVAILABLE, retryable=True))
    return matches, errors
