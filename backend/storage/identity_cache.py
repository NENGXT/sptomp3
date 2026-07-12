from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from ..models import TrackMetadata


DEFAULT_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60


def default_database_path() -> Path:
    configured = os.environ.get("SPTOMP3_DATA_DIR")
    data_dir = Path(configured).expanduser() if configured else Path(__file__).resolve().parents[2] / "data"
    return data_dir / "identity_cache.sqlite3"


class TrackIdentityCache:
    """Caches resolved track identities; it never stores audio or download URLs."""

    def __init__(self, database_path: Path | None = None, ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS) -> None:
        self.database_path = database_path or default_database_path()
        self.ttl_seconds = max(int(ttl_seconds), 0)

    def get(self, track_url: str, now: float | None = None) -> TrackMetadata | None:
        if not self.database_path.exists():
            return None
        current = int(now or time.time())
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT metadata_json, updated_at FROM track_identity WHERE track_url = ?",
                (track_url,),
            ).fetchone()
        if row is None or current - int(row[1]) > self.ttl_seconds:
            return None
        try:
            payload = json.loads(row[0])
            return TrackMetadata(**payload)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def put(self, track_url: str, metadata: TrackMetadata, now: float | None = None) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        updated_at = int(now or time.time())
        with closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO track_identity(track_url, isrc, metadata_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(track_url) DO UPDATE SET
                        isrc = excluded.isrc,
                        metadata_json = excluded.metadata_json,
                        updated_at = excluded.updated_at
                    """,
                    (track_url, metadata.isrc, json.dumps(asdict(metadata), ensure_ascii=False), updated_at),
                )

    def purge_expired(self, now: float | None = None) -> int:
        if not self.database_path.exists():
            return 0
        cutoff = int(now or time.time()) - self.ttl_seconds
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute("DELETE FROM track_identity WHERE updated_at < ?", (cutoff,))
                return max(cursor.rowcount, 0)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=2)
        self._ensure_schema(connection)
        return connection

    @staticmethod
    def _ensure_schema(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS track_identity(
                track_url TEXT PRIMARY KEY,
                isrc TEXT,
                metadata_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS track_identity_isrc ON track_identity(isrc)")
