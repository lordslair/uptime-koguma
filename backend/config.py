"""Loading and validation of the YAML configuration."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

MIN_INTERVAL = 5
DEFAULT_INTERVAL = 60
DEFAULT_TIMEOUT = 10.0
DEFAULT_RETRY = 1
DEFAULT_TITLE = "uptime-koguma"
MAX_TITLE = 100

# check type -> allowed URL schemes
CHECK_TYPES = {
    "http": ("http://", "https://"),
    "ws": ("ws://", "wss://"),
    "tcp": ("tcp://",),
}


class ConfigError(Exception):
    """Invalid configuration."""


@dataclass(frozen=True)
class ServiceConfig:
    name: str
    url: str
    interval: int
    type: str = "http"
    send: str | None = None    # optional TCP probe payload (type tcp only)
    expect: str | None = None  # substring expected in the probe response


@dataclass(frozen=True)
class AppConfig:
    timeout: float
    retry: int
    services: tuple[ServiceConfig, ...]
    title: str = DEFAULT_TITLE


def load_config(path: str | Path) -> AppConfig:
    """Load and validate the YAML config file. Raises ConfigError if invalid."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("Config root must be a mapping")

    settings = raw.get("settings") or {}
    if not isinstance(settings, dict):
        raise ConfigError("'settings' must be a mapping")

    timeout = float(settings.get("timeout", DEFAULT_TIMEOUT))
    if timeout <= 0:
        raise ConfigError("settings.timeout must be > 0")
    retry = int(settings.get("retry", DEFAULT_RETRY))
    if retry < 0:
        raise ConfigError("settings.retry must be >= 0")
    title = str(settings.get("title", DEFAULT_TITLE)).strip()
    if not title or len(title) > MAX_TITLE:
        raise ConfigError(f"settings.title must be 1-{MAX_TITLE} characters")

    services_raw = raw.get("services") or []
    if not isinstance(services_raw, list):
        raise ConfigError("'services' must be a list")

    services: list[ServiceConfig] = []
    seen: set[str] = set()
    for i, entry in enumerate(services_raw):
        if not isinstance(entry, dict):
            raise ConfigError(f"services[{i}] must be a mapping")
        name = str(entry.get("name", "")).strip()
        url = str(entry.get("url", "")).strip()
        interval = int(entry.get("interval", DEFAULT_INTERVAL))
        if not name:
            raise ConfigError(f"services[{i}]: 'name' is required")
        if name in seen:
            raise ConfigError(f"services[{i}]: duplicate name {name!r}")
        seen.add(name)
        service_type = str(entry.get("type", "http")).strip().lower()
        if service_type not in CHECK_TYPES:
            raise ConfigError(
                f"services[{i}] ({name}): type must be one of {', '.join(CHECK_TYPES)}"
            )
        schemes = CHECK_TYPES[service_type]
        if not url.startswith(schemes):
            raise ConfigError(
                f"services[{i}] ({name}): 'url' must start with "
                f"{' or '.join(schemes)} for type {service_type}"
            )
        if service_type == "tcp":
            host, _, port = url[len("tcp://"):].rpartition(":")
            if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
                raise ConfigError(
                    f"services[{i}] ({name}): 'url' must be tcp://host:port"
                )
        send = entry.get("send")
        expect = entry.get("expect")
        if (send is None) != (expect is None):
            raise ConfigError(
                f"services[{i}] ({name}): 'send' and 'expect' must be used together"
            )
        if send is not None and service_type != "tcp":
            raise ConfigError(
                f"services[{i}] ({name}): 'send'/'expect' are only supported with type tcp"
            )
        if interval < MIN_INTERVAL:
            raise ConfigError(f"services[{i}] ({name}): interval must be >= {MIN_INTERVAL}s")
        services.append(ServiceConfig(
            name=name, url=url, interval=interval, type=service_type,
            send=str(send) if send is not None else None,
            expect=str(expect) if expect is not None else None,
        ))

    logger.info("Config loaded: %d service(s)", len(services))
    return AppConfig(timeout=timeout, retry=retry, services=tuple(services), title=title)


def file_digest(path: str | Path) -> str | None:
    """Return a digest of the file content, or None if unreadable."""
    path = Path(path)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
