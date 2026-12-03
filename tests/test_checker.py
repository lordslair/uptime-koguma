"""Tests for backend.checker: HTTP check logic (mocked HTTP client)."""

from __future__ import annotations

import asyncio

import httpx
import websockets
import pytest

from backend import checker


class FakeResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code


class FakeClient:
    """Returns the scripted responses in order, repeating the last one."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    async def get(self, url):
        response = self.script[self.calls] if self.calls < len(self.script) else self.script[-1]
        self.calls += 1
        if isinstance(response, Exception):
            raise response
        return response


def run_check(script, retry=0):
    client = FakeClient(script)
    result = asyncio.run(checker.check_once(client, "http://x/", 5.0, retry))
    return result, client


def test_up_on_2xx():
    result, _ = run_check([FakeResponse(200)])
    assert result.up is True
    assert isinstance(result.latency_ms, int)


@pytest.mark.parametrize("status", [301, 302, 307])
def test_up_on_3xx_redirect(status):
    result, _ = run_check([FakeResponse(status)])
    assert result.up is True


@pytest.mark.parametrize("status", [404, 500, 503])
def test_down_on_http_error(status):
    result, _ = run_check([FakeResponse(status)])
    assert result.up is False
    assert result.error == f"HTTP {status}"


def test_down_on_connection_error():
    result, _ = run_check([httpx.ConnectError("boom")])
    assert result.up is False
    assert result.error == "ConnectError"


def test_retry_recovers(monkeypatch):
    monkeypatch.setattr(checker, "RETRY_DELAY", 0)
    result, client = run_check([FakeResponse(500), FakeResponse(200)], retry=1)
    assert result.up is True
    assert client.calls == 2


def test_retry_exhausted(monkeypatch):
    monkeypatch.setattr(checker, "RETRY_DELAY", 0)
    result, client = run_check([FakeResponse(500)], retry=2)
    assert result.up is False
    assert client.calls == 3
    assert result.error == "HTTP 500"


def test_no_retry_single_call():
    result, client = run_check([FakeResponse(500)], retry=0)
    assert result.up is False
    assert client.calls == 1


# ---- WebSocket checks (mocked websockets.connect) ----

class FakeConnect:
    """Scripted replacement for websockets.connect: each call walks the script."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def __call__(self, url, open_timeout=None, close_timeout=None):
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1

        class CM:
            async def __aenter__(self):
                if isinstance(outcome, Exception):
                    raise outcome
                return self

            async def __aexit__(self, *args):
                return False

        return CM()


@pytest.fixture
def install_ws_connect(monkeypatch):
    def install(outcomes):
        fake = FakeConnect(outcomes)
        monkeypatch.setattr(checker.websockets, "connect", fake)
        return fake
    return install


def run_ws_check(install, outcomes, retry=0):
    fake = install(outcomes)
    result = asyncio.run(checker.check_ws_once(None, "ws://x/", 5.0, retry))
    return result, fake


def test_ws_up_on_handshake(install_ws_connect):
    result, _ = run_ws_check(install_ws_connect, [None])
    assert result.up is True
    assert isinstance(result.latency_ms, int)


def test_ws_down_on_handshake_refused(install_ws_connect):
    result, _ = run_ws_check(install_ws_connect,
                             [websockets.exceptions.InvalidHandshake("no")])
    assert result.up is False
    assert result.error == "InvalidHandshake"


def test_ws_down_on_connection_error(install_ws_connect):
    result, _ = run_ws_check(install_ws_connect, [OSError("refused")])
    assert result.up is False
    assert result.error == "OSError"


def test_ws_down_on_timeout(install_ws_connect):
    result, _ = run_ws_check(install_ws_connect, [asyncio.TimeoutError()])
    assert result.up is False
    assert result.error == "Handshake timeout"


def test_ws_retry_recovers(monkeypatch, install_ws_connect):
    monkeypatch.setattr(checker, "RETRY_DELAY", 0)
    result, fake = run_ws_check(
        install_ws_connect, [websockets.exceptions.InvalidHandshake("no"), None], retry=1)
    assert result.up is True
    assert fake.calls == 2


def test_ws_retry_exhausted(monkeypatch, install_ws_connect):
    monkeypatch.setattr(checker, "RETRY_DELAY", 0)
    result, fake = run_ws_check(install_ws_connect, [OSError("refused")], retry=2)
    assert result.up is False
    assert fake.calls == 3


def test_dispatch_registered():
    assert set(checker.CHECKERS) == {"http", "ws", "tcp"}


# ---- TCP checks (mocked asyncio.open_connection) ----

class FakeWriter:
    def close(self):
        pass

    async def wait_closed(self):
        return None


@pytest.fixture
def install_open_connection(monkeypatch):
    def install(outcomes):
        calls = []

        async def fake_open_connection(host, port):
            outcome = outcomes[min(len(calls), len(outcomes) - 1)]
            calls.append((host, port))
            if isinstance(outcome, Exception):
                raise outcome
            return None, FakeWriter()

        monkeypatch.setattr(checker.asyncio, "open_connection", fake_open_connection)
        return calls
    return install


def run_tcp_check(install, outcomes, retry=0):
    calls = install(outcomes)
    result = asyncio.run(checker.check_tcp_once(None, "tcp://db:6379", 5.0, retry))
    return result, calls


def test_tcp_up_on_connect(install_open_connection):
    result, calls = run_tcp_check(install_open_connection, [None])
    assert result.up is True
    assert isinstance(result.latency_ms, int)
    assert calls == [("db", 6379)]


def test_tcp_down_on_refused(install_open_connection):
    result, _ = run_tcp_check(install_open_connection, [ConnectionRefusedError()])
    assert result.up is False
    assert result.error == "ConnectionRefusedError"


def test_tcp_down_on_timeout(install_open_connection):
    result, _ = run_tcp_check(install_open_connection, [asyncio.TimeoutError()])
    assert result.up is False
    assert result.error == "Connection timeout"


def test_tcp_retry_recovers(monkeypatch, install_open_connection):
    monkeypatch.setattr(checker, "RETRY_DELAY", 0)
    result, calls = run_tcp_check(
        install_open_connection, [ConnectionRefusedError(), None], retry=1)
    assert result.up is True
    assert len(calls) == 2
