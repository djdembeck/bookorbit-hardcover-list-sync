"""SQLite state: managed statuses, run history, and the single-instance lock.

The database lives beside the lock file. Both use WAL mode and a busy
timeout so concurrent readers do not block the writer.
"""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


class LockError(RuntimeError):
    """Another run holds the instance lock."""


@dataclass(frozen=True)
class ManagedStatus:
    """A want-to-read status this service applied to a local book."""

    book_id: int
    hardcover_user_book_id: int
    applied_status: str
    applied_at: str


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_managed(row: sqlite3.Row) -> ManagedStatus:
    return ManagedStatus(
        book_id=int(row["book_id"]),
        hardcover_user_book_id=int(row["hardcover_user_book_id"]),
        applied_status=str(row["applied_status"]),
        applied_at=str(row["applied_at"]),
    )


class StateStore:
    """SQLite-backed state with a companion file lock."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._lock_path = Path(str(db_path) + ".lock")
        self._lock_fh: Any = None

    @property
    def db_path(self) -> Path:
        return self._db_path

    def acquire_lock(self) -> None:
        """Take the single-instance lock. Raises LockError when held."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._lock_fh = open(self._lock_path, "a+", encoding="utf-8")
        except OSError as exc:
            raise LockError(f"cannot open lock file {self._lock_path}: {exc}") from exc
        try:
            fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._lock_fh.close()
            self._lock_fh = None
            raise LockError(f"another run holds the lock {self._lock_path}") from exc

    def release_lock(self) -> None:
        if self._lock_fh is not None:
            try:
                fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._lock_fh.close()
                self._lock_fh = None

    @contextmanager
    def locked(self) -> Iterator[StateStore]:
        self.acquire_lock()
        try:
            yield self
        finally:
            self.release_lock()

    def connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._db_path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def init_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS managed_status (
                book_id INTEGER PRIMARY KEY,
                hardcover_user_book_id INTEGER NOT NULL,
                applied_status TEXT NOT NULL,
                applied_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                dry_run INTEGER NOT NULL,
                ok INTEGER,
                counts_json TEXT,
                report_json TEXT,
                error TEXT
            );
            """
        )
        row = connection.execute("SELECT version FROM schema_version ORDER BY rowid DESC LIMIT 1").fetchone()
        if row is None:
            connection.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        elif int(row["version"]) != SCHEMA_VERSION:
            raise RuntimeError(f"unsupported state schema version {row['version']}; expected {SCHEMA_VERSION}")
        connection.commit()

    def open(self) -> sqlite3.Connection:
        connection = self.connect()
        self.init_schema(connection)
        return connection

    def get_managed(self, connection: sqlite3.Connection, book_id: int) -> ManagedStatus | None:
        row = connection.execute("SELECT * FROM managed_status WHERE book_id = ?", (book_id,)).fetchone()
        return _row_to_managed(row) if row else None

    def all_managed(self, connection: sqlite3.Connection) -> tuple[ManagedStatus, ...]:
        rows = connection.execute("SELECT * FROM managed_status ORDER BY book_id").fetchall()
        return tuple(_row_to_managed(row) for row in rows)

    def record_managed(self, connection: sqlite3.Connection, book_id: int, hardcover_user_book_id: int, applied_status: str) -> None:
        now = _utc_now()
        connection.execute(
            """
            INSERT INTO managed_status (book_id, hardcover_user_book_id, applied_status, applied_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(book_id) DO UPDATE SET
                hardcover_user_book_id = excluded.hardcover_user_book_id,
                applied_status = excluded.applied_status,
                updated_at = excluded.updated_at
            """,
            (book_id, hardcover_user_book_id, applied_status, now, now),
        )
        connection.commit()

    def forget_managed(self, connection: sqlite3.Connection, book_id: int) -> None:
        connection.execute("DELETE FROM managed_status WHERE book_id = ?", (book_id,))
        connection.commit()

    def start_run(self, connection: sqlite3.Connection, dry_run: bool) -> int:
        cursor = connection.execute(
            "INSERT INTO run_history (started_at, dry_run) VALUES (?, ?)",
            (_utc_now(), 1 if dry_run else 0),
        )
        connection.commit()
        return int(cursor.lastrowid)

    def finish_run(
        self,
        connection: sqlite3.Connection,
        run_id: int,
        ok: bool,
        counts: dict[str, Any] | None = None,
        report: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        connection.execute(
            "UPDATE run_history SET ended_at = ?, ok = ?, counts_json = ?, report_json = ?, error = ? WHERE id = ?",
            (_utc_now(), 1 if ok else 0, json.dumps(counts or {}), json.dumps(report or {}), error, run_id),
        )
        connection.commit()

    def recent_runs(self, connection: sqlite3.Connection, limit: int = 10) -> tuple[sqlite3.Row, ...]:
        return tuple(connection.execute("SELECT * FROM run_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall())
