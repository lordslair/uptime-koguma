"""Background HTTP checking: one asyncio task per configured service."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

import httpx
import websockets

from .config import AppConfig, ConfigError, DEFAULT_TITLE, ServiceConfig, file_digest, load_config  # noqa: F401 (ServiceConfig re-exported for check_label)
from .storage import Storage

logger = logging.getLogger(__name__)

RETRY_DELAY = 2.0        # seconds between attempts
RELOAD_INTERVAL = 10.0   # seconds between config file checks
PURGE_INTERVAL = 3600.0  # seconds between retention purges
RETENTION = 30 * 24 * 3600.0  # keep 30 days of checks


class CheckResult:
    __slots__ = ("up", "latency_ms", "error")

    def __init__(self, up: bool, latency_ms: int | None = None, error: str | None = None):
        self.up = up
        self.latency_ms = latency_ms
        self.error = error


async def check_once(client: httpx.AsyncClient, url: str,
                     timeout: float, retry: int,
                     send: str | None = None, expect: str | None = None) -> CheckResult:
    """Run one HTTP check with optional extra attempts.

    `send`/`expect` are accepted but unused, kept for uniform dispatch.
    """
    attempts = 1 + max(0, retry)
    error: str | None = None
    latency_ms: int | None = None
    for attempt in range(attempts):
        start = time.perf_counter()
        try:
            resp = await client.get(url)
            latency_ms = round((time.perf_counter() - start) * 1000)
            if 200 <= resp.status_code < 400:
                return CheckResult(up=True, latency_ms=latency_ms)
            error = f"HTTP {resp.status_code}"
        except httpx.HTTPError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000)
            error = type(exc).__name__
        if attempt < attempts - 1:
            await asyncio.sleep(RETRY_DELAY)
    return CheckResult(up=False, latency_ms=latency_ms, error=error)


async def check_ws_once(client, url: str, timeout: float, retry: int,
                        send: str | None = None, expect: str | None = None) -> CheckResult:
    """WebSocket check: up when the handshake completes within timeout.

    `client` is unused but kept for uniform dispatch with check_once,
    as are `send`/`expect`.
    """
    attempts = 1 + max(0, retry)
    error: str | None = None
    latency_ms: int | None = None
    for attempt in range(attempts):
        start = time.perf_counter()
        try:
            async with websockets.connect(url, open_timeout=timeout, close_timeout=2):
                latency_ms = round((time.perf_counter() - start) * 1000)
                return CheckResult(up=True, latency_ms=latency_ms)
        except asyncio.TimeoutError:
            latency_ms = round((time.perf_counter() - start) * 1000)
            error = "Handshake timeout"
        except (websockets.exceptions.WebSocketException, OSError) as exc:
            latency_ms = round((time.perf_counter() - start) * 1000)
            error = type(exc).__name__
        if attempt < attempts - 1:
            await asyncio.sleep(RETRY_DELAY)
    return CheckResult(up=False, latency_ms=latency_ms, error=error)


async def check_tcp_once(client, url: str, timeout: float, retry: int,
                         send: str | None = None, expect: str | None = None) -> CheckResult:
    """TCP check: up when a connection (and optional probe) succeeds.

    With `send`/`expect`, a probe is written and the response must contain
    `expect` (e.g. Redis PING -> +PONG). `client` is unused, kept for
    uniform dispatch with check_once.
    """
    host, port = url.removeprefix("tcp://").rsplit(":", 1)
    if host.startswith("[") and host.endswith("]"):  # IPv6 literal
        host = host[1:-1]
    port = int(port)
    attempts = 1 + max(0, retry)
    error: str | None = None
    latency_ms: int | None = None
    for attempt in range(attempts):
        start = time.perf_counter()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), timeout=timeout
            )
            try:
                if send is not None:
                    writer.write(send.encode())
                    await writer.drain()
                    response = await asyncio.wait_for(reader.read(4096), timeout=timeout)
                latency_ms = round((time.perf_counter() - start) * 1000)
            finally:
                writer.close()
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(writer.wait_closed(), 2)
            if send is None or expect is None or expect.encode() in response:
                return CheckResult(up=True, latency_ms=latency_ms)
            error = "expectation failed"
        except asyncio.TimeoutError:
            latency_ms = round((time.perf_counter() - start) * 1000)
            error = "Response timeout" if send is not None else "Connection timeout"
        except OSError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000)
            error = type(exc).__name__
        if attempt < attempts - 1:
            await asyncio.sleep(RETRY_DELAY)
    return CheckResult(up=False, latency_ms=latency_ms, error=error)


CHECKERS = {"http": check_once, "ws": check_ws_once, "tcp": check_tcp_once}


def check_label(svc: ServiceConfig) -> str:
    """Type label for logs: 'tcp' vs 'tcp+probe' when send/expect are set."""
    return svc.type if svc.send is None else f"{svc.type}+probe"


class Checker:
    """Runs check tasks for every configured service and reloads the config on change."""

    def __init__(self, config_path: str, storage: Storage):
        self._config_path = config_path
        self._storage = storage
        self._config: AppConfig | None = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._client: httpx.AsyncClient | None = None

    @property
    def title(self) -> str:
        """Current page title from the config; default until first load."""
        return self._config.title if self._config else DEFAULT_TITLE

    async def run(self) -> None:
        self._config = load_config(self._config_path)
        self._storage.sync_services(self._config.services)
        last_digest = file_digest(self._config_path)
        last_purge = time.monotonic()

        timeout = httpx.Timeout(self._config.timeout)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            self._client = client
            self._apply_config(self._config)
            logger.info("Checker running: %d task(s)", len(self._tasks))
            try:
                while True:
                    await asyncio.sleep(RELOAD_INTERVAL)
                    digest = file_digest(self._config_path)
                    if digest is not None and digest != last_digest:
                        last_digest = digest
                        try:
                            self._config = load_config(self._config_path)
                        except ConfigError as exc:
                            logger.error("Ignoring invalid config: %s", exc)
                            continue
                        self._storage.sync_services(self._config.services)
                        self._apply_config(self._config)
                        logger.info("Config reloaded: %d task(s)", len(self._tasks))
                    if time.monotonic() - last_purge >= PURGE_INTERVAL:
                        cutoff = time.time() - RETENTION
                        deleted = self._storage.purge(cutoff)
                        if deleted:
                            logger.info("Purged %d check(s) older than 30 days", deleted)
                        last_purge = time.monotonic()
            finally:
                self._client = None
                await self._stop_tasks()

    def _apply_config(self, config: AppConfig) -> None:
        """Restart one worker task per service; simple and predictable."""
        pending_stop = list(self._tasks.values())
        self._tasks.clear()
        for svc in config.services:
            self._tasks[svc.name] = asyncio.create_task(
                self._worker(svc, config), name=f"check:{svc.name}"
            )
        for task in pending_stop:
            self._cancel(task)
        for svc in config.services:
            self._tasks[svc.name].add_done_callback(self._on_task_done)

    @staticmethod
    def _cancel(task: asyncio.Task) -> None:
        if not task.done():
            task.cancel()

    async def _stop_tasks(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            self._cancel(task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _on_task_done(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            name = task.get_name().removeprefix("check:")
            logger.error("Task for %r crashed: %r", name, task.exception())
            self._tasks.pop(name, None)

    async def _worker(self, svc: ServiceConfig, config: AppConfig) -> None:
        assert self._client is not None
        logger.info("Checking %s [%s] (%s) every %ds",
                    svc.name, check_label(svc), svc.url, svc.interval)
        while True:
            result = await CHECKERS[svc.type](
                self._client, svc.url, config.timeout, config.retry,
                svc.send, svc.expect,
            )
            ts = time.time()
            self._storage.record_check(
                self._storage.upsert_service(
                    svc.name, svc.url, svc.interval, svc.type,
                    1 if svc.send is not None else 0,
                ),
                ts, result.up, result.latency_ms, result.error,
            )
            if result.up:
                logger.info("%s: UP (%d ms)", svc.name, result.latency_ms or 0)
            else:
                logger.warning("%s: DOWN (%s)", svc.name, result.error)
            await asyncio.sleep(svc.interval)
