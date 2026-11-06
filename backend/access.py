from __future__ import annotations

import hashlib
import hmac
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

from fastapi import Request


SHARED_MODE = "shared"
PER_MINUTE_LIMIT = 2
PER_DAY_LIMIT = 20
LIMITER_CLEANUP_INTERVAL_SECONDS = 10 * 60


def app_mode() -> str:
    return SHARED_MODE if os.environ.get("DLDL_MODE", "personal").strip().lower() == SHARED_MODE else "personal"


def invite_is_configured() -> bool:
    return bool(os.environ.get("DLDL_INVITE_CODE", "").strip())


def token_matches(expected: str, supplied: str | None) -> bool:
    return bool(expected and supplied) and hmac.compare_digest(
        expected.encode("utf-8"), (supplied or "").encode("utf-8")
    )


def invite_is_valid(value: str | None) -> bool:
    if app_mode() != SHARED_MODE:
        return True
    expected = os.environ.get("DLDL_INVITE_CODE", "").strip()
    supplied = (value or "").strip()
    return token_matches(expected, supplied)


def client_key(request: Request) -> str:
    address = request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else "unknown")
    return hashlib.sha256(address.encode("utf-8", errors="replace")).hexdigest()


@dataclass
class SubmissionLimiter:
    minute_events: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))
    day_events: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))
    last_cleanup_at: float = 0.0

    def allow(self, key: str, now: float | None = None) -> tuple[bool, str | None]:
        current = time.time() if now is None else now
        self._cleanup_stale_clients(current)
        minute = self.minute_events[key]
        day = self.day_events[key]
        self._discard_before(minute, current - 60)
        self._discard_before(day, current - 24 * 60 * 60)
        if len(minute) >= PER_MINUTE_LIMIT:
            return False, "提交太快了，请等待一分钟后再试。"
        if len(day) >= PER_DAY_LIMIT:
            return False, f"今天已经使用了 {PER_DAY_LIMIT} 次，请明天再试。"
        minute.append(current)
        day.append(current)
        return True, None

    @staticmethod
    def _discard_before(events: deque[float], cutoff: float) -> None:
        while events and events[0] <= cutoff:
            events.popleft()

    def _cleanup_stale_clients(self, current: float) -> None:
        if current - self.last_cleanup_at < LIMITER_CLEANUP_INTERVAL_SECONDS:
            return
        self.last_cleanup_at = current
        day_cutoff = current - 24 * 60 * 60
        minute_cutoff = current - 60
        for key in list(self.day_events):
            self._discard_before(self.day_events[key], day_cutoff)
            self._discard_before(self.minute_events[key], minute_cutoff)
            if self.day_events[key]:
                continue
            self.day_events.pop(key, None)
            self.minute_events.pop(key, None)


SUBMISSION_LIMITER = SubmissionLimiter()
