"""uptime-koguma entry point: runs the background checker.

The HTTP API will be added in milestone 2.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from .checker import Checker
from .storage import Storage


def main() -> None:
    parser = argparse.ArgumentParser(prog="uptime-koguma")
    parser.add_argument("--config", default="config.yml", help="YAML config file")
    parser.add_argument("--db", default="data/koguma.db", help="SQLite database path")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    config_path = Path(args.config)
    if not config_path.exists():
        raise SystemExit(
            f"Config file not found: {config_path}\n"
            "Copy config.example.yml to config.yml and edit it."
        )

    storage = Storage(args.db)
    checker = Checker(str(config_path), storage)
    logging.getLogger(__name__).info("uptime-koguma starting (db=%s)", args.db)
    try:
        asyncio.run(checker.run())
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Stopped")
    finally:
        storage.close()


if __name__ == "__main__":
    main()
