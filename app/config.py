"""Configuration loading and validation.

All settings come from environment variables. The loader never logs values;
only the resolved shape is printed, and secrets stay out of it.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_STATE_DB = "/data/state.sqlite3"
DEFAULT_INTERVAL_MINUTES = 30
DEFAULT_REQUEST_DELAY_MS = 150
DEFAULT_HTTP_TIMEOUT_SECONDS = 30
DEFAULT_MAX_RETRIES = 4

HARDCOVER_ENDPOINT = "https://api.hardcover.app/v1/graphql"

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Config:
    hardcover_token: str
    bookorbit_base_url: str
    bookorbit_api_key: str
    hardcover_lists: tuple[str, ...]
    bookorbit_collections: tuple[str, ...]
    sync_want_to_read: bool
    dry_run: bool
    interval_minutes: int
    request_delay_ms: int
    http_timeout_seconds: int
    create_missing_collections: bool
    log_level: str
    overrides_file: Path | None
    max_retries: int
    state_db: Path

    @property
    def report_path(self) -> Path:
        """The report lands beside the state database."""
        return self.state_db.parent / "last-report.json"


def parse_bool(name: str, raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be a boolean (true/false), got {raw!r}")


def parse_int(name: str, raw: str | None, default: int, minimum: int = 0, maximum: int | None = None) -> int:
    if raw is None:
        value = default
    else:
        try:
            value = int(raw.strip())
        except ValueError as exc:
            raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be at most {maximum}, got {value}")
    return value


def parse_csv(name: str, raw: str) -> tuple[str, ...]:
    parts = [part.strip() for part in raw.split(",")]
    items = tuple(part for part in parts if part)
    if not items:
        raise ConfigError(f"{name} must contain at least one non-empty value")
    if len(items) != len(set(items)):
        raise ConfigError(f"{name} contains duplicate values: {raw!r}")
    return items


def parse_base_url(name: str, raw: str) -> str:
    value = raw.strip().rstrip("/")
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"{name} must be an http(s) URL, got {raw!r}")
    return value


def load_overrides(path: Path) -> dict[str, int]:
    """Load explicit Hardcover book id to BookOrbit book id mappings.

    The file maps a stringified Hardcover book id to a BookOrbit book id.
    """
    if not path.exists():
        raise ConfigError(f"OVERRIDES_FILE points at a missing file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"OVERRIDES_FILE is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"OVERRIDES_FILE must contain a JSON object: {path}")
    overrides: dict[str, int] = {}
    for key, value in data.items():
        hardcover_id = str(key).strip()
        if not hardcover_id:
            raise ConfigError(f"OVERRIDES_FILE contains an empty key in {path}")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ConfigError(f"OVERRIDES_FILE value for {hardcover_id!r} must be a non-negative integer")
        overrides[hardcover_id] = value
    return overrides


def build_config(env: dict[str, str] | None = None) -> Config:
    env = os.environ if env is None else env

    def required(name: str) -> str:
        value = env.get(name, "").strip()
        if not value:
            raise ConfigError(f"{name} is required")
        return value

    hardcover_token = required("HARDCOVER_TOKEN")
    bookorbit_base_url = parse_base_url("BOOKORBIT_BASE_URL", required("BOOKORBIT_BASE_URL"))
    bookorbit_api_key = required("BOOKORBIT_API_KEY")
    hardcover_lists = parse_csv("HARDCOVER_LISTS", required("HARDCOVER_LISTS"))

    raw_collections = env.get("BOOKORBIT_COLLECTIONS")
    if raw_collections and raw_collections.strip():
        bookorbit_collections = parse_csv("BOOKORBIT_COLLECTIONS", raw_collections)
    else:
        bookorbit_collections = hardcover_lists
    if len(bookorbit_collections) != len(hardcover_lists):
        raise ConfigError(
            "BOOKORBIT_COLLECTIONS must have the same length as HARDCOVER_LISTS "
            f"({len(hardcover_lists)} vs {len(bookorbit_collections)})"
        )

    state_db_raw = env.get("STATE_DB", "").strip() or DEFAULT_STATE_DB
    try:
        state_db = Path(state_db_raw)
    except OSError as exc:
        raise ConfigError(f"STATE_DB is not a usable path: {state_db_raw!r}") from exc

    overrides_raw = env.get("OVERRIDES_FILE", "").strip()
    overrides_file = Path(overrides_raw) if overrides_raw else None
    if overrides_file is not None:
        load_overrides(overrides_file)

    return Config(
        hardcover_token=hardcover_token,
        bookorbit_base_url=bookorbit_base_url,
        bookorbit_api_key=bookorbit_api_key,
        hardcover_lists=hardcover_lists,
        bookorbit_collections=bookorbit_collections,
        sync_want_to_read=parse_bool("SYNC_WANT_TO_READ", env.get("SYNC_WANT_TO_READ"), True),
        dry_run=parse_bool("DRY_RUN", env.get("DRY_RUN"), False),
        interval_minutes=parse_int("INTERVAL_MINUTES", env.get("INTERVAL_MINUTES"), DEFAULT_INTERVAL_MINUTES, 1),
        request_delay_ms=parse_int("REQUEST_DELAY_MS", env.get("REQUEST_DELAY_MS"), DEFAULT_REQUEST_DELAY_MS),
        http_timeout_seconds=parse_int("HTTP_TIMEOUT_SECONDS", env.get("HTTP_TIMEOUT_SECONDS"), DEFAULT_HTTP_TIMEOUT_SECONDS, 1),
        create_missing_collections=parse_bool("CREATE_MISSING_COLLECTIONS", env.get("CREATE_MISSING_COLLECTIONS"), False),
        log_level=env.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        overrides_file=overrides_file,
        max_retries=parse_int("MAX_RETRIES", env.get("MAX_RETRIES"), DEFAULT_MAX_RETRIES, 0, 10),
        state_db=state_db,
    )


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--once", action="store_true", help="run one reconciliation and exit")
    parser.add_argument("--dry-run", action="store_true", help="plan changes without performing writes")
    parser.add_argument("--healthcheck", action="store_true", help="validate config and state DB, then exit")
    parser.add_argument("--report", metavar="PATH", help="write the JSON report to PATH")


