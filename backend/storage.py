"""SQLite storage: services registry, check results, retention."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    interval INTEGER NOT NULL,
    type TEXT NOT NULL DEFAULT 'http',
    probe INTEGER NOT NULL DEFAULT 0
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

# window name -> (bucket size in seconds, number of buckets)
# calibrated for ~60 bars displayed on the status page
WINDOW_BUCKETS = {
    "1h": (60.0, 60),            # 1 min
    "24h": (1800.0, 48),         # 30 min
    "7d": (3 * 3600.0, 56),      # 3 h
    "30d": (12 * 3600.0, 60),    # 12 h
}
WINDOW_SECONDS = {
    "1h": 3600.0,
    "24h": 24 * 3600.0,
    "7d": 7 * 24 * 3600.0,
    "30d": 30 * 24 * 3600.0,
}


class Storage:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        # NORMAL + WAL: fsync only on checkpoints, avoids multi-second commit
        # stalls on slow storage (e.g. network PVCs) while staying crash-safe
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        # migrations for databases created before these columns existed
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(services)")}
        for column, definition in (
            ("type", "TEXT NOT NULL DEFAULT 'http'"),
            ("probe", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in columns:
                self._db.execute(f"ALTER TABLE services ADD COLUMN {column} {definition}")
        self._db.commit()
        self._db.commit()

    def upsert_service(self, name: str, url: str, interval: int, service_type: str = "http",
                       probe: int = 0) -> int:
        """Insert or update a service by name; returns its id."""
        self._db.execute(
            """
            INSERT INTO services (name, url, interval, type, probe) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                url = excluded.url,
                interval = excluded.interval,
                type = excluded.type,
                probe = excluded.probe
            """,
            (name, url, interval, service_type, probe),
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
            self.upsert_service(s.name, s.url, s.interval, s.type,
                                1 if s.send is not None else 0)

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

    # ---- aggregation (for the API) ----

    def list_services(self) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT id, name, url, interval, type, probe FROM services ORDER BY name"
        ).fetchall()

    def last_check(self, service_id: int) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT ts, status, latency_ms, error FROM checks "
            "WHERE service_id = ? ORDER BY ts DESC LIMIT 1",
            (service_id,),
        ).fetchone()

    def uptime_percent(self, service_id: int, window_seconds: float,
                       now: float) -> float | None:
        """Percentage of successful checks over the window; None if no data."""
        row = self._db.execute(
            "SELECT COUNT(*) AS n, SUM(status) AS up FROM checks "
            "WHERE service_id = ? AND ts > ?",
            (service_id, now - window_seconds),
        ).fetchone()
        if row["n"] == 0:
            return None
        return round(100.0 * row["up"] / row["n"], 2)

    def window_bars(self, service_id: int, bucket_size: float, n_buckets: int,
                    now: float) -> list[dict | None]:
        """Aggregate checks into n_buckets buckets ending at now.

        Returns a list of length n_buckets; empty buckets are None.
        Each bar: {ts, checks, down, avg_ms}.
        """
        start = now - n_buckets * bucket_size
        rows = self._db.execute(
            """
            SELECT CAST((ts - ?) / ? AS INTEGER) AS b,
                   COUNT(*) AS n, SUM(status) AS up, AVG(latency_ms) AS avg_ms
            FROM checks
            WHERE service_id = ? AND ts >= ?
            GROUP BY b
            """,
            (start, bucket_size, service_id, start),
        ).fetchall()
        bars: list[dict | None] = [None] * n_buckets
        for row in rows:
            b = min(max(row["b"], 0), n_buckets - 1)
            bars[b] = {
                "ts": start + b * bucket_size,
                "checks": row["n"],
                "down": row["n"] - row["up"],
                "avg_ms": round(row["avg_ms"]) if row["avg_ms"] is not None else None,
            }
        return bars

    def close(self) -> None:
        self._db.close()

    def check(self) -> None:
        """Raise if the database is unreachable."""
        self._db.execute("SELECT 1")
