"""HTTP API: status payload for the static page, plus static file serving."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .storage import Storage, WINDOW_BUCKETS, WINDOW_SECONDS

WINDOWS = ("1h", "24h", "7d", "30d")


def create_app(storage: Storage, frontend_dir: Path | None = None,
               title_provider=None) -> FastAPI:
    app = FastAPI(title="uptime-koguma", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/api/health")
    async def health() -> dict:
        """Liveness: the process answers, no dependency checked."""
        return {"ok": True}

    @app.get("/api/ready")
    async def ready() -> dict:
        """Readiness: the process can serve, including its SQLite database."""
        try:
            storage.check()
        except Exception:
            raise HTTPException(status_code=503, detail="database unavailable")
        return {"ready": True}

    @app.get("/api/status")
    async def status(window: str = "24h") -> JSONResponse:
        if window not in WINDOW_BUCKETS:
            raise HTTPException(status_code=400, detail=f"window must be one of {', '.join(WINDOWS)}")

        started = time.perf_counter()
        now = time.time()
        bucket_size, n_buckets = WINDOW_BUCKETS[window]
        services = []
        for svc in storage.list_services():
            last = storage.last_check(svc["id"])
            services.append({
                "id": svc["id"],
                "name": svc["name"],
                "url": svc["url"],
                "type": svc["type"] or "http",
                "probe": bool(svc["probe"]),
                "interval": svc["interval"],
                "status": ("up" if last["status"] else "down") if last else "pending",
                "last_check": last["ts"] if last else None,
                "latency_ms": last["latency_ms"] if last else None,
                "error": last["error"] if last else None,
                "uptime": {
                    w: storage.uptime_percent(svc["id"], WINDOW_SECONDS[w], now)
                    for w in WINDOWS
                },
                "bars": storage.window_bars(svc["id"], bucket_size, n_buckets, now),
            })
        query_ms = (time.perf_counter() - started) * 1000
        return JSONResponse(
            content={
                "title": title_provider() if title_provider else "uptime-koguma",
                "generated_at": now,
                "window": window,
                "services": services,
            },
            headers={"X-Query-Ms": f"{query_ms:.1f}"},
        )

    if frontend_dir is not None and frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app
