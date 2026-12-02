"""uptime-koguma entry point: background checker + HTTP API in one process."""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

import uvicorn

from .api import create_app
from .checker import Checker
from .storage import Storage

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


def main() -> None:
    parser = argparse.ArgumentParser(prog="uptime-koguma")
    parser.add_argument("--config", default="config.yml", help="YAML config file")
    parser.add_argument("--db", default="data/koguma.db", help="SQLite database path")
    parser.add_argument("--host", default="127.0.0.1", help="API bind address")
    parser.add_argument("--port", type=int, default=8000, help="API port")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    log = logging.getLogger(__name__)

    config_path = Path(args.config)
    if not config_path.exists():
        raise SystemExit(
            f"Config file not found: {config_path}\n"
            "Copy config.example.yml to config.yml and edit it."
        )

    storage = Storage(args.db)
    checker = Checker(str(config_path), storage)
    app = create_app(storage, FRONTEND_DIR, title_provider=lambda: checker.title)
    server = uvicorn.Config(app, host=args.host, port=args.port, log_level="info", access_log=False)
    log.info("uptime-koguma starting (db=%s, api=http://%s:%d)", args.db, args.host, args.port)

    async def amain() -> None:
        checker_task = asyncio.create_task(checker.run(), name="checker")
        server_task = asyncio.create_task(uvicorn.Server(server).serve(), name="http")
        done, pending = await asyncio.wait({checker_task, server_task},
                                          return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, asyncio.CancelledError):
                log.error("Task %s failed: %r", task.get_name(), exc)

    try:
        asyncio.run(amain())
    except KeyboardInterrupt:
        log.info("Stopped")
    finally:
        storage.close()


if __name__ == "__main__":
    main()
