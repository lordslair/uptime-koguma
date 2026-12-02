"""Tests for backend.checker: HTTP check logic (mocked HTTP client)."""

from __future__ import annotations

import asyncio

import httpx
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
