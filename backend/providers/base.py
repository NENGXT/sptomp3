from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Generic, TypeVar

from ..models import DownloadError


T = TypeVar("T")


@dataclass(frozen=True)
class ProviderAttempt(Generic[T]):
    name: str
    select: Callable[[], T]
    service: str | None = None


def run_provider_attempts(attempts: list[ProviderAttempt[T]]) -> tuple[T | None, dict[str, str]]:
    """Runs providers in declared order and keeps a useful error for every failed source."""
    errors: dict[str, str] = {}
    for attempt in attempts:
        try:
            return attempt.select(), errors
        except DownloadError as exc:
            errors[attempt.name] = str(exc)
    return None, errors

