"""Tests for backend.storage: services, checks, retention, aggregation."""

from __future__ import annotations

import time

import pytest

from backend.storage import WINDOW_BUCKETS, Storage


@pytest.fixture
def storage(tmp_path):
    s = Storage(tmp_path / "test.db")
    yield s
    s.close()


def test_upsert_service_insert_then_update(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    assert storage.upsert_service("A", "http://a2/", 30) == sid
    row = storage.list_services()[0]
    assert row["name"] == "A" and row["url"] == "http://a2/" and row["interval"] == 30
    assert storage.list_services() == [row]


def test_upsert_service_type(storage):
    storage.upsert_service("A", "http://a/", 60)                  # default http
    storage.upsert_service("B", "ws://b/", 30, service_type="ws")
    storage.upsert_service("C", "tcp://c:6379", 30, service_type="tcp")
    storage.upsert_service("D", "tcp://d:6379", 30, service_type="tcp", probe=1)
    rows = {r["name"]: r for r in storage.list_services()}
    assert rows["A"]["type"] == "http" and rows["A"]["probe"] == 0
    assert rows["B"]["type"] == "ws"
    assert rows["C"]["type"] == "tcp" and rows["C"]["probe"] == 0
    assert rows["D"]["probe"] == 1


def test_migrates_old_database_without_type_column(tmp_path):
    """A database created before the type/probe columns existed must be migrated."""
    import sqlite3
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            url TEXT NOT NULL,
            interval INTEGER NOT NULL
        );
        INSERT INTO services (name, url, interval) VALUES ('Legacy', 'http://x/', 60);
        """
    )
    db.commit()
    db.close()

    storage = Storage(path)
    try:
        rows = storage.list_services()
        assert len(rows) == 1
        assert rows[0]["type"] == "http"          # migrated with default
        assert rows[0]["probe"] == 0
        # the migrated database keeps working with typed services
        storage.upsert_service("Legacy", "tcp://x:6379", 60, service_type="tcp", probe=1)
        row = storage.list_services()[0]
        assert row["type"] == "tcp"
        assert row["probe"] == 1
    finally:
        storage.close()


def test_record_and_recent_checks(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    storage.record_check(sid, ts=100.0, up=True, latency_ms=50, error=None)
    storage.record_check(sid, ts=200.0, up=False, latency_ms=80, error="HTTP 500")
    rows = storage.recent_checks(sid)
    assert [r["ts"] for r in rows] == [200.0, 100.0]
    assert rows[0]["status"] == 0 and rows[0]["error"] == "HTTP 500"


def test_remove_service_cascades_checks(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    storage.record_check(sid, time.time(), True, 10, None)
    storage.remove_service("A")
    assert storage.list_services() == []
    assert storage.recent_checks(sid) == []


def test_sync_services_adds_and_removes(storage):
    from backend.config import ServiceConfig
    s1 = ServiceConfig(name="A", url="http://a/", interval=60)
    s2 = ServiceConfig(name="B", url="http://b/", interval=30)
    storage.sync_services([s1])
    storage.sync_services([s1, s2])
    assert {r["name"] for r in storage.list_services()} == {"A", "B"}
    storage.sync_services([s2])
    assert {r["name"] for r in storage.list_services()} == {"B"}


def test_purge_keeps_recent_rows(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    storage.record_check(sid, ts=100.0, up=True, latency_ms=1, error=None)
    storage.record_check(sid, ts=200.0, up=True, latency_ms=1, error=None)
    deleted = storage.purge(before_ts=150.0)
    assert deleted == 1
    assert [r["ts"] for r in storage.recent_checks(sid)] == [200.0]


def test_uptime_percent(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    now = time.time()
    for ts, up in [(now - 30, True), (now - 20, False), (now - 10, True)]:
        storage.record_check(sid, ts, up, 10, None)
    # window covering everything: 2/3 up
    assert storage.uptime_percent(sid, 60, now) == 66.67
    # window covering only the two most recent checks: 1 up / 1 down
    assert storage.uptime_percent(sid, 25, now) == 50.0
    # window covering only the most recent check (up): 100 %
    assert storage.uptime_percent(sid, 15, now) == 100.0
    # window excluding everything
    assert storage.uptime_percent(sid, 5, now) is None


def test_uptime_percent_no_data(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    assert storage.uptime_percent(sid, 3600, time.time()) is None


def test_window_bars_aggregation(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    # bucket size 10, 5 buckets ending at now=1000 -> window [950, 1000)
    now, bucket, n = 1000.0, 10.0, 5
    for ts in (951, 955):        # bucket 0
        storage.record_check(sid, ts, True, 100, None)
    for ts in (961, 963, 965):   # bucket 1: one down
        storage.record_check(sid, ts, ts != 963, 300, None)
    storage.record_check(sid, 940.0, True, 1, None)  # outside window: ignored

    bars = storage.window_bars(sid, bucket, n, now)
    assert len(bars) == n
    assert bars[0] == {"ts": 950.0, "checks": 2, "down": 0, "avg_ms": 100}
    assert bars[1] == {"ts": 960.0, "checks": 3, "down": 1, "avg_ms": 300}
    assert bars[2] is None and bars[3] is None and bars[4] is None


def test_window_bars_empty(storage):
    sid = storage.upsert_service("A", "http://a/", 60)
    bars = storage.window_bars(sid, 10.0, 5, time.time())
    assert bars == [None] * 5


def test_window_bucket_specs():
    # each window should yield a displayable number of bars (~60)
    for bucket_size, n in WINDOW_BUCKETS.values():
        assert 45 <= n <= 61
        assert bucket_size > 0
