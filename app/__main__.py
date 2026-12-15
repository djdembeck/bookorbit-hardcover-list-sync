"""Command-line entrypoint for the sync service.

Modes:
- ``--once``: one reconciliation, then exit.
- ``--once --dry-run``: plan only, zero mutation requests.
- no flag: loop every INTERVAL_MINUTES until SIGTERM.
- ``--healthcheck``: validate config and state DB, then exit.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from dataclasses import replace
from pathlib import Path

from app import http as http_module
from app.bookorbit import BookOrbitClient
from app.config import Config, ConfigError, add_arguments, build_config
from app.hardcover import HardcoverClient
from app.state import LockError, StateStore
from app.sync import SyncEngine

logger = logging.getLogger(__name__)


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )


def write_report(report: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    logger.info("wrote report to %s", path)


def healthcheck(config: Config) -> int:
    """Validate configuration and state DB readability.

    Does not take the run lock: a run in progress must not make the
    container report unhealthy. The actual run keeps its own lock.
    """
    errors: list[str] = []
    try:
        state = StateStore(config.state_db)
        connection = state.open()
        connection.close()
    except (OSError, RuntimeError) as exc:
        errors.append(f"state DB: {exc}")
    if errors:
        for error in errors:
            logger.error("healthcheck failed: %s", error)
        return 1
    logger.info("healthcheck passed")
    return 0


def _install_signal_handlers(stop_event: threading.Event) -> None:
    def handle_signal(signum: int, _frame: object) -> None:
        logger.info("received signal %s; stopping between operations", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)


def run_once(config: Config, report_path: Path | None) -> int:
    """Run one reconciliation under the instance lock."""
    state = StateStore(config.state_db)
    try:
        state.acquire_lock()
    except LockError as exc:
        logger.error("%s", exc)
        return 1

    stop_event = threading.Event()
    client = http_module.HttpClient(
        secrets=[config.hardcover_token, config.bookorbit_api_key],
        max_retries=config.max_retries,
        timeout_seconds=config.http_timeout_seconds,
        request_delay_ms=config.request_delay_ms,
    )
    hardcover = HardcoverClient(client, config.hardcover_token)
    bookorbit = BookOrbitClient(client, config.bookorbit_base_url, config.bookorbit_api_key)

    _install_signal_handlers(stop_event)

    try:
        bookorbit.whoami()
        engine = SyncEngine(config, hardcover, bookorbit, state, stop_event)
        report = engine.run()
        target = report_path or config.report_path
        write_report(report.as_dict(), target)
        for error in report.errors:
            logger.error("run error: %s", error)
        return 0 if report.ok else 1
    except ConfigError as exc:
        logger.error("configuration error: %s", exc)
        return 1
    except Exception as exc:  # noqa: BLE001 - top-level guard keeps the lock released
        logger.error("run failed: %s", exc)
        return 1
    finally:
        state.release_lock()


def run_loop(config: Config, report_path: Path | None) -> int:
    """Run reconciliations on an interval until stopped."""
    stop_event = threading.Event()
    _install_signal_handlers(stop_event)

    while not stop_event.is_set():
        run_once(config, report_path)
        if stop_event.is_set():
            break
        logger.info("sleeping %s minutes until the next run", config.interval_minutes)
        if stop_event.wait(config.interval_minutes * 60):
            break
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bookorbit-hardcover-list-sync", description=__doc__)
    add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        config = build_config()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 1

    setup_logging(config.log_level)

    if args.healthcheck:
        return healthcheck(config)

    if args.dry_run:
        config = replace(config, dry_run=True)

    report_path = Path(args.report) if args.report else None
    if args.once:
        return run_once(config, report_path)
    return run_loop(config, report_path)


if __name__ == "__main__":
    sys.exit(main())
