"""SQLite storage: services registry, check results, retention."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    interval INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    status INTEGER NOT NULL,          -- 1 = up, 0 = down
    latency_ms INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_checks_service_ts ON checks(service_id, ts);
"""


class Storage:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        self._db.commit()

    def upsert_service(self, name: str, url: str, interval: int) -> int:
        """Insert or update a service by name; returns its id."""
        self._db.execute(
            """
            INSERT INTO services (name, url, interval) VALUES (?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET url = excluded.url, interval = excluded.interval
            """,
            (name, url, interval),
        )
        self._db.commit()
        # lastrowid is stale after ON CONFLICT DO UPDATE, so read the id back
        row = self._db.execute("SELECT id FROM services WHERE name = ?", (name,)).fetchone()
        service_id = row["id"]
        assert service_id is not None
        return service_id

    def remove_service(self, name: str) -> None:
        """Delete a service (and its checks) that is no longer in the config."""
        self._db.execute("DELETE FROM services WHERE name = ?", (name,))
        self._db.commit()

    def sync_services(self, services) -> None:
        """Make the services table match the config exactly."""
        wanted = {s.name for s in services}
        for row in self._db.execute("SELECT name FROM services").fetchall():
            if row["name"] not in wanted:
                self.remove_service(row["name"])
        for s in services:
            self.upsert_service(s.name, s.url, s.interval)

    def record_check(self, service_id: int, ts: float, up: bool,
                     latency_ms: int | None, error: str | None) -> None:
        self._db.execute(
            "INSERT INTO checks (service_id, ts, status, latency_ms, error) VALUES (?, ?, ?, ?, ?)",
            (service_id, ts, 1 if up else 0, latency_ms, error),
        )
        self._db.commit()

    def purge(self, before_ts: float) -> int:
        """Delete check results older than before_ts. Returns rows deleted."""
        cur = self._db.execute("DELETE FROM checks WHERE ts < ?", (before_ts,))
        self._db.commit()
        return cur.rowcount

    def recent_checks(self, service_id: int, limit: int = 10) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT ts, status, latency_ms, error FROM checks "
            "WHERE service_id = ? ORDER BY ts DESC LIMIT ?",
            (service_id, limit),
        ).fetchall()

    def close(self) -> None:
        self._db.close()
