"""Tests for backend.api: endpoints, validation, static file serving.

Uses httpx.ASGITransport instead of TestClient so the app runs in the test
thread — SQLite objects are bound to their creating thread (same constraint
as in production, where uvicorn serves from the main asyncio thread).
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from backend.api import create_app
from backend.storage import Storage


@pytest.fixture
def transport(tmp_path):
    storage = Storage(tmp_path / "api.db")
    app = create_app(storage)
    yield httpx.ASGITransport(app=app), storage
    storage.close()


def call(transport, path: str, method: str = "GET") -> httpx.Response:
    async def _call() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path)
    return asyncio.run(_call())


def add_service_with_checks(storage, name, checks, interval=60, service_type="http"):
    sid = storage.upsert_service(name, f"http://{name.lower()}/", interval, service_type)
    for ts, up in checks:
        storage.record_check(sid, ts, up, 100, None if up else "HTTP 500")
    return sid


def test_health(transport):
    r = call(transport[0], "/api/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True}


def test_ready(transport):
    r = call(transport[0], "/api/ready")
    assert r.status_code == 200
    assert r.json() == {"ready": True}


def test_status_empty(transport):
    r = call(transport[0], "/api/status")
    assert r.status_code == 200
    body = r.json()
    assert body["services"] == []
    assert body["window"] == "24h"


def test_status_pending_service(transport):
    _, storage = transport
    storage.upsert_service("New", "http://new/", 60)
    body = call(transport[0], "/api/status").json()
    svc = body["services"][0]
    assert svc["status"] == "pending"
    assert svc["latency_ms"] is None
    assert all(v is None for v in svc["uptime"].values())
    assert all(b is None for b in svc["bars"])


def test_status_with_data(transport):
    _, storage = transport
    now = time.time()
    add_service_with_checks(storage, "OK", [(now - 20, True), (now - 10, False)])
    body = call(transport[0], "/api/status?window=1h").json()
    svc = body["services"][0]
    assert svc["type"] == "http"
    assert svc["status"] == "down"           # last check was down
    assert svc["error"] == "HTTP 500"
    assert svc["uptime"]["1h"] == 50.0
    assert len(svc["bars"]) == 60


def test_status_title(transport):
    r = call(transport[0], "/api/status")
    assert r.json()["title"] == "uptime-koguma"  # default when no provider


def test_status_title_custom(transport):
    _, storage = transport
    app = create_app(storage, title_provider=lambda: "My Status")
    r = call(httpx.ASGITransport(app=app), "/api/status")
    assert r.json()["title"] == "My Status"


def test_status_type_badge_data(transport):
    _, storage = transport
    storage.upsert_service("Feed", "ws://feed/", 60, service_type="ws")
    storage.upsert_service("Redis", "tcp://r:6379", 60, service_type="tcp", probe=1)
    body = call(transport[0], "/api/status").json()
    by_name = {s["name"]: s for s in body["services"]}
    assert by_name["Feed"]["type"] == "ws" and by_name["Feed"]["probe"] is False
    assert by_name["Redis"]["probe"] is True


def test_status_timing_header(transport):
    r = call(transport[0], "/api/status")
    assert float(r.headers["x-query-ms"]) >= 0


def test_status_invalid_window(transport):
    r = call(transport[0], "/api/status?window=15m")
    assert r.status_code == 400
    assert "window" in r.json()["detail"]


@pytest.mark.parametrize("window,expected_bars", [("1h", 60), ("24h", 48), ("7d", 56), ("30d", 60)])
def test_status_bar_count_per_window(transport, window, expected_bars):
    _, storage = transport
    add_service_with_checks(storage, "A", [(time.time(), True)])
    body = call(transport[0], f"/api/status?window={window}").json()
    assert len(body["services"][0]["bars"]) == expected_bars


def test_static_frontend_served(tmp_path):
    (tmp_path / "index.html").write_text("<h1>koguma</h1>")
    storage = Storage(tmp_path / "s.db")
    try:
        r = call(httpx.ASGITransport(app=create_app(storage, tmp_path)), "/")
        assert r.status_code == 200
        assert "koguma" in r.text
    finally:
        storage.close()
