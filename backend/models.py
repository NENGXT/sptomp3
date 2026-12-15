from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ErrorCode, classify_error_message


class DownloadError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: ErrorCode | str | None = None,
        retryable: bool | None = None,
        stage: str | None = None,
    ) -> None:
        super().__init__(message)
        inferred_code, inferred_retryable = classify_error_message(message, stage=stage)
        try:
            self.code = ErrorCode(code) if code is not None else inferred_code
        except ValueError:
            self.code = ErrorCode.INTERNAL_ERROR
        self.retryable = inferred_retryable if retryable is None else retryable


@dataclass(frozen=True)
class TrackMetadata:
    title: str
    artist: str | None
    album: str | None
    duration_seconds: int | None
    isrc: str | None
    thumbnail_url: str | None
    spotify_url: str
    metadata_source: str = "unknown"
    source_page_url: str | None = None
    direct_audio_page_url: str | None = None


@dataclass(frozen=True)
class ProviderMatch:
    provider: str
    title: str
    artist: str | None
    album: str | None
    duration_seconds: int | None
    isrc: str | None
    page_url: str | None
    audio_url: str | None
    score: int
    isrc_verified: bool = False
    download_allowed: bool = False
    preview_seconds: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Candidate:
    title: str
    url: str
    duration_seconds: int | None
    score: int
    artist: str | None = None
    album: str | None = None
    source: str = "youtube"
    video_type: str | None = None
    isrc: str | None = None
    preview_seconds: int | None = None
    fuzzy_score: float | None = None
    verified: bool = False


@dataclass(frozen=True)
class Selection:
    candidate: Candidate
    isrc_verified: bool = False
    preview_only: bool = False
    preview_seconds: int | None = None
    provider_matches: tuple[ProviderMatch, ...] = ()


@dataclass(frozen=True)
class DownloadResult:
    title: str
    artist: str | None
    album: str | None
    duration_seconds: int | None
    source_title: str
    source_url: str
    file_name: str
    file_path: Path
    thumbnail_url: str | None
    match_score: int | None = None
    isrc: str | None = None
    metadata_source: str | None = None
    matched_artist: str | None = None
    matched_album: str | None = None
    matched_duration_seconds: int | None = None
    matched_source: str | None = None
    matched_video_type: str | None = None
    cover_embedded: bool = False
    audio_bitrate_kbps: int | None = None
    audio_sample_rate_hz: int | None = None
    audio_output_mode: str = "manual"
    source_audio_codec: str | None = None
    source_audio_format: str | None = None
    source_audio_bitrate_kbps: int | None = None
    source_audio_sample_rate_hz: int | None = None
    isrc_verified: bool = False
    preview_only: bool = False
    preview_seconds: int | None = None
    provider_matches: tuple[dict[str, Any], ...] = ()
    source_audio_channels: int | None = None
    source_audio_bit_depth: int | None = None
    quality_search_incomplete: bool = False
