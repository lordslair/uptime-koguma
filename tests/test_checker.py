"""Tests for backend.checker: HTTP check logic (mocked HTTP client)."""

from __future__ import annotations

import asyncio

import httpx
import websockets
import pytest

from backend import checker
from backend.config import ServiceConfig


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


def test_check_label_distinguishes_probe():
    plain = ServiceConfig(name="A", url="tcp://db:6379", interval=60, type="tcp")
    probe = ServiceConfig(name="A", url="tcp://db:6379", interval=60, type="tcp",
                          send="PING\r\n", expect="+PONG")
    assert checker.check_label(plain) == "tcp"
    assert checker.check_label(probe) == "tcp+probe"


def test_checkers_share_worker_signature():
    """Every checker must accept the exact call the worker makes:
    (client, url, timeout, retry, send, expect) — regression guard."""
    import inspect

    worker_call = ["client", "url", "timeout", "retry", "send", "expect"]
    for check_type, fn in checker.CHECKERS.items():
        params = list(inspect.signature(fn).parameters)
        assert params == worker_call, f"checker {check_type!r} signature drifted: {params}"


# ---- TCP checks (mocked asyncio.open_connection) ----

class FakeWriter:
    def close(self):
        pass

    async def wait_closed(self):
        return None


class FakeReader:
    def __init__(self, payload: bytes):
        self.payload = payload

    async def read(self, n: int) -> bytes:
        data, self.payload = self.payload, b""
        return data


class FakeProbingWriter(FakeWriter):
    def __init__(self):
        super().__init__()
        self.sent: list[bytes] = []

    def write(self, data):
        self.sent.append(data)

    async def drain(self):
        pass


@pytest.fixture
def install_tcp_connection(monkeypatch):
    """install(outcome=None, payload=b"") -> state dict with the fake writer."""
    def install(outcome=None, payload=b""):
        writer = FakeProbingWriter()
        reader = FakeReader(payload)

        async def fake_open_connection(host, port):
            if isinstance(outcome, Exception):
                raise outcome
            return reader, writer

        monkeypatch.setattr(checker.asyncio, "open_connection", fake_open_connection)
        return {"writer": writer, "reader": reader}
    return install


def run_tcp_probe(install, send, expect, outcome=None, payload=b""):
    state = install(outcome, payload)
    result = asyncio.run(
        checker.check_tcp_once(None, "tcp://db:6379", 5.0, 0, send=send, expect=expect))
    return result, state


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


# ---- TCP probe (send/expect, e.g. Redis PING -> +PONG) ----

def test_tcp_probe_up(install_tcp_connection):
    result, state = run_tcp_probe(
        install_tcp_connection, send="PING\r\n", expect="+PONG", payload=b"+PONG\r\n")
    assert result.up is True
    assert state["writer"].sent == [b"PING\r\n"]


def test_tcp_probe_expectation_failed(install_tcp_connection):
    result, _ = run_tcp_probe(
        install_tcp_connection, send="PING\r\n", expect="+PONG", payload=b"+ERR unknown\r\n")
    assert result.up is False
    assert result.error == "expectation failed"


def test_tcp_probe_empty_response(install_tcp_connection):
    result, _ = run_tcp_probe(install_tcp_connection, send="PING\r\n", expect="+PONG")
    assert result.up is False
    assert result.error == "expectation failed"


def test_tcp_probe_response_timeout(install_tcp_connection, monkeypatch):
    async def hang(reader_self, n):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(FakeReader, "read", hang)
    result, _ = run_tcp_probe(install_tcp_connection, send="PING\r\n", expect="+PONG")
    assert result.up is False
    assert result.error == "Response timeout"


def test_tcp_probe_auth_pipeline(install_tcp_connection):
    """Pipelined AUTH + PING against a Redis-like server."""
    result, state = run_tcp_probe(
        install_tcp_connection,
        send="AUTH secret\r\nPING\r\n", expect="+PONG",
        payload=b"+OK\r\n+PONG\r\n")
    assert result.up is True
    assert state["writer"].sent == [b"AUTH secret\r\nPING\r\n"]
