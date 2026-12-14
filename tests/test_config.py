"""Tests for backend.config: loading, validation, hot-reload digest."""

from __future__ import annotations

import pytest

from backend.config import ConfigError, file_digest, load_config

VALID = """
settings:
  timeout: 5
  retry: 0

services:
  - name: A
    url: http://a.example.com/
    interval: 10
"""


def write(tmp_path, content: str):
    path = tmp_path / "config.yml"
    path.write_text(content)
    return path


def test_load_valid(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert cfg.timeout == 5.0
    assert cfg.retry == 0
    assert len(cfg.services) == 1
    assert cfg.services[0].name == "A"
    assert cfg.services[0].url == "http://a.example.com/"
    assert cfg.services[0].interval == 10


def test_defaults(tmp_path):
    cfg = load_config(write(tmp_path, "services: []\n"))
    assert cfg.timeout == 10.0
    assert cfg.retry == 1
    assert cfg.services == ()


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yml")


def test_invalid_yaml(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "services: [unclosed"))


def test_root_must_be_mapping(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "- a\n- b\n"))


@pytest.mark.parametrize("content", [
    "services:\n  - name: A\n    url: ftp://x/\n",           # bad scheme
    "services:\n  - name: A\n    url: http://x/\n  - name: A\n    url: http://y/\n",  # duplicate
    "services:\n  - name: A\n    url: http://x/\n    interval: 2\n",                  # below minimum
    "services:\n  - url: http://x/\n",                       # missing name
    "services:\n  - name: A\n    url: ws://x/\n",            # ws:// URL with default type http
    "services:\n  - name: A\n    type: ws\n    url: http://x/\n",  # http:// URL with type ws
    "services:\n  - name: A\n    type: icmp\n    url: http://x/\n",  # unknown type
    "services:\n  - name: A\n    type: tcp\n    url: tcp://db/\n",        # tcp without port
    "services:\n  - name: A\n    type: tcp\n    url: tcp://db:99999/\n",  # tcp port out of range
    "services:\n  - name: A\n    type: tcp\n    url: tcp://db:abc/\n",    # tcp port not a number
    "services:\n  - name: A\n    type: tcp\n    url: tcp://db:6379\n    send: \"PING\\r\\n\"\n",  # send without expect
    "services:\n  - name: A\n    type: tcp\n    url: tcp://db:6379\n    expect: \"+PONG\"\n",     # expect without send
    "services:\n  - name: A\n    url: http://x/\n    send: \"PING\\r\\n\"\n    expect: \"+PONG\"\n",  # send/expect on http type
    "services: not-a-list\n",                                # wrong type
    "settings: not-a-mapping\n",                             # wrong type
    "settings:\n  timeout: 0\n",                             # non-positive timeout
    "settings:\n  retry: -1\n",                              # negative retry
])
def test_invalid_entries(tmp_path, content):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, content))


def test_ws_service(tmp_path):
    cfg = load_config(write(
        tmp_path, "services:\n  - name: WS\n    type: ws\n    url: wss://x/ws\n"))
    svc = cfg.services[0]
    assert svc.type == "ws"
    assert svc.url == "wss://x/ws"


def test_tcp_service(tmp_path):
    cfg = load_config(write(
        tmp_path, "services:\n  - name: Redis\n    type: tcp\n    url: tcp://db:6379\n"))
    svc = cfg.services[0]
    assert svc.type == "tcp"
    assert svc.url == "tcp://db:6379"
    assert svc.send is None and svc.expect is None


def test_tcp_service_with_probe(tmp_path):
    cfg = load_config(write(tmp_path, "\n".join([
        "services:",
        "  - name: Redis",
        "    type: tcp",
        "    url: tcp://db:6379",
        '    send: "PING\\r\\n"',
        '    expect: "+PONG"',
    ])))
    svc = cfg.services[0]
    assert svc.send == "PING\r\n"   # YAML unescapes CRLF in double quotes
    assert svc.expect == "+PONG"


def test_title_default(tmp_path):
    assert load_config(write(tmp_path, "services: []\n")).title == "uptime-koguma"


def test_title_custom(tmp_path):
    cfg = load_config(write(tmp_path, "settings:\n  title: My Status\nservices: []\n"))
    assert cfg.title == "My Status"


def test_title_stripped(tmp_path):
    cfg = load_config(write(tmp_path, "settings:\n  title: '  Padded  '\nservices: []\n"))
    assert cfg.title == "Padded"


@pytest.mark.parametrize("title", ["", "   ", "x" * 101])
def test_title_invalid(tmp_path, title):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, f"settings:\n  title: '{title}'\nservices: []\n"))


def test_file_digest_changes_with_content(tmp_path):
    path = write(tmp_path, VALID)
    d1 = file_digest(path)
    path.write_text(VALID + "\n")
    assert file_digest(path) != d1


def test_file_digest_missing_file(tmp_path):
    assert file_digest(tmp_path / "nope.yml") is None
