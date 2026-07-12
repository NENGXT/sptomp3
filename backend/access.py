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


def app_mode() -> str:
    return SHARED_MODE if os.environ.get("DLDL_MODE", "personal").strip().lower() == SHARED_MODE else "personal"


def invite_is_configured() -> bool:
    return bool(os.environ.get("DLDL_INVITE_CODE", "").strip())


def invite_is_valid(value: str | None) -> bool:
    if app_mode() != SHARED_MODE:
        return True
    expected = os.environ.get("DLDL_INVITE_CODE", "").strip()
    supplied = (value or "").strip()
    return bool(expected and supplied and hmac.compare_digest(expected, supplied))


def client_key(request: Request) -> str:
    address = request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else "unknown")
    return hashlib.sha256(address.encode("utf-8", errors="replace")).hexdigest()


@dataclass
class SubmissionLimiter:
    minute_events: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))
    day_events: dict[str, deque[float]] = field(default_factory=lambda: defaultdict(deque))

    def allow(self, key: str, now: float | None = None) -> tuple[bool, str | None]:
        current = now or time.time()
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


SUBMISSION_LIMITER = SubmissionLimiter()
