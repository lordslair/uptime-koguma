# 🐻 uptime-koguma

A minimal, self-hosted status page — a tiny homage to [Uptime Kuma](https://github.com/louislam/uptime-kuma) ("koguma" is Japanese for a small bear cub).

One Python process runs HTTP(S) checks in the background, stores results in SQLite, and serves a static status page (vanilla JS). Hot-reloaded YAML config, 30-day retention, aggregate-on-read design. No broker, no build step, no framework.

## Quick start

```bash
cp config.example.yml config.yml   # then edit it
docker compose up -d               # open http://localhost:8000
```

Or locally:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m backend.main   # open http://127.0.0.1:8000
```

The database lives in `./data/` (bind-mounted, survives restarts); `config.yml` is mounted read-only and reloaded within ~10 s when edited.

## Configuration

```yaml
settings:
  timeout: 10        # seconds per HTTP request
  retry: 1           # extra attempts before declaring "down"
  title: uptime-koguma   # page title (browser tab + header)

services:
  - name: My website
    url: https://example.com
    interval: 60     # seconds between checks (minimum 5)
```

- `name` must be unique; `url` scheme must match `type`: `http` (default) → `http://`/`https://`, `ws` → `ws://`/`wss://` (up = WebSocket handshake completes within timeout), `tcp` → `tcp://host:port` (up = port reachable, or probe response contains `expect` when `send`/`expect` are set, e.g. Redis/Valkey `send: "PING\r\n"` / `expect: "+PONG"`)
- A check is **up** on any 2xx–3xx response, **down** on 4xx–5xx, timeout or connection error
- Invalid YAML is ignored: the last known-good config keeps running

## Status page

Per service: status badge, response time, latency sparkline, uptime bars, and uptime % over 1 h / 24 h / 7 d / 30 d. The window selector re-queries the API; the page polls every 30 s.

## HTTP API

- `GET /api/status?window=1h|24h|7d|30d` — everything the page renders
- `GET /api/health` — liveness (process answers)
- `GET /api/ready` — readiness (database reachable)

The Docker image ships a `HEALTHCHECK` (liveness on `/api/health`). For Kubernetes:

```yaml
livenessProbe:
  httpGet: { path: /api/health, port: 8000 }
  periodSeconds: 30
readinessProbe:
  httpGet: { path: /api/ready, port: 8000 }
  periodSeconds: 10
```

## Project structure

```
backend/
├── main.py           # entry point: checker + HTTP server, one asyncio loop
├── config.py         # YAML loading, validation, hot-reload detection
├── checker.py        # one asyncio task per service
├── storage.py        # SQLite: checks, retention, bucket aggregation
└── api.py            # FastAPI: /api/status, /api/health, static files
frontend/
├── index.html        # page skeleton
├── app.js            # rendering + polling
└── style.css
```

## Development

```bash
make test          # run the test suite with the local venv
make test-docker   # run it with Python 3.12 in a throwaway container
```

## Roadmap (v2)

TCP port checks · notifications (webhooks) · admin UI · ICMP ping

## Kubernetes

Manifests and instructions live in [`docs/k8s/`](docs/k8s/).
