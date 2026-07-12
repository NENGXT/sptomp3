from __future__ import annotations

import re


ARTIST_GENERIC_TOKENS = {
    "the",
    "dj",
    "mc",
    "lil",
    "young",
    "official",
    "music",
    "records",
    "record",
}


def normalize_for_match(value: str) -> str:
    value = value.lower()
    value = re.sub(r"\b(feat|ft|featuring)\.?\b", " ", value)
    value = re.sub(r"[^a-z0-9\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+", " ", value)
    return " ".join(value.split())


def normalized_tokens(value: str) -> set[str]:
    return {token for token in normalize_for_match(value).split() if len(token) > 1}


def split_artist_names(value: str) -> list[str]:
    if not value:
        return []
    primary = re.split(r"\s+(?:feat\.?|featuring|ft\.?|with)\s+", value, flags=re.IGNORECASE)[0]
    return [piece.strip() for piece in re.split(r"\s*,\s*|\s*&\s*|\sand\s|\sx\s", primary) if piece.strip()]


def artist_matches(expected: str, actual: str) -> bool:
    """Match complete artist names without accepting generic shared words."""
    for expected_name in _artist_name_variants(expected):
        for actual_name in _artist_name_variants(actual):
            expected_norm = normalize_for_match(expected_name)
            actual_norm = normalize_for_match(actual_name)
            if expected_norm and expected_norm == actual_norm:
                return True

            expected_tokens = _distinctive_artist_tokens(expected_name)
            actual_tokens = _distinctive_artist_tokens(actual_name)
            if not expected_tokens or not actual_tokens:
                continue
            shorter, longer = sorted((expected_tokens, actual_tokens), key=len)
            if shorter.issubset(longer) and len(shorter) / len(longer) >= 0.5:
                return True
    return False


def _artist_name_variants(value: str) -> list[str]:
    if not value:
        return []
    primary = re.split(r"\s+(?:feat\.?|featuring|ft\.?|with)\s+", value, maxsplit=1, flags=re.IGNORECASE)[0]
    variants = [primary, *split_artist_names(primary)]
    return list(dict.fromkeys(item for item in variants if item))


def _distinctive_artist_tokens(value: str) -> set[str]:
    return normalized_tokens(value) - ARTIST_GENERIC_TOKENS
