"""State store tests: lock, schema, managed status, run history."""

import tempfile
import unittest
from pathlib import Path

from app.state import LockError, StateStore


class LockTests(unittest.TestCase):
    def test_lock_blocks_second_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_a = StateStore(Path(tmp) / "state.sqlite3")
            store_b = StateStore(Path(tmp) / "state.sqlite3")
            store_a.acquire_lock()
            with self.assertRaises(LockError):
                store_b.acquire_lock()
            store_a.release_lock()
            # After release, the lock can be taken again.
            store_b.acquire_lock()
            store_b.release_lock()

    def test_lock_released_after_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            with store.locked():
                pass
            store.acquire_lock()
            store.release_lock()


class SchemaTests(unittest.TestCase):
    def test_schema_created_and_versioned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            row = connection.execute("SELECT version FROM schema_version").fetchone()
            self.assertEqual(row["version"], 1)
            connection.close()

    def test_idempotent_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            connection.close()
            connection = store.open()
            row = connection.execute("SELECT version FROM schema_version").fetchone()
            self.assertEqual(row["version"], 1)
            connection.close()


class ManagedStatusTests(unittest.TestCase):
    def test_record_and_forget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            state = store
            state.record_managed(connection, 1, 20, "want_to_read")
            managed = state.get_managed(connection, 1)
            self.assertIsNotNone(managed)
            self.assertEqual(managed.hardcover_user_book_id, 20)
            state.forget_managed(connection, 1)
            self.assertIsNone(state.get_managed(connection, 1))
            connection.close()

    def test_upsert_updates_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            store.record_managed(connection, 1, 20, "want_to_read")
            store.record_managed(connection, 1, 21, "want_to_read")
            managed = store.get_managed(connection, 1)
            self.assertEqual(managed.hardcover_user_book_id, 21)
            connection.close()


class RunHistoryTests(unittest.TestCase):
    def test_run_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            run_id = store.start_run(connection, dry_run=False)
            store.finish_run(connection, run_id, ok=True, counts={"added": 2}, report={"ok": True})
            runs = store.recent_runs(connection)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["ok"], 1)
            connection.close()

    def test_failed_run_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp) / "state.sqlite3")
            connection = store.open()
            run_id = store.start_run(connection, dry_run=True)
            store.finish_run(connection, run_id, ok=False, error="boom")
            runs = store.recent_runs(connection)
            self.assertEqual(runs[0]["ok"], 0)
            self.assertEqual(runs[0]["error"], "boom")
            connection.close()


if __name__ == "__main__":
    unittest.main()


class HealthcheckTests(unittest.TestCase):
    """Healthcheck must not take the run lock."""

    def test_healthcheck_does_not_acquire_lock(self) -> None:
        from app.__main__ import healthcheck
        from app.config import build_config

        with tempfile.TemporaryDirectory() as tmp:
            config = build_config(
                {
                    "HARDCOVER_TOKEN": "t",
                    "BOOKORBIT_BASE_URL": "http://x:3000",
                    "BOOKORBIT_API_KEY": "k",
                    "HARDCOVER_LISTS": "A",
                    "STATE_DB": str(Path(tmp) / "state.sqlite3"),
                }
            )
            # Take the run lock first, simulating a run in progress.
            store = StateStore(config.state_db)
            store.acquire_lock()
            try:
                # Healthcheck must still succeed because it does not take the lock.
                result = healthcheck(config)
                self.assertEqual(result, 0)
            finally:
                store.release_lock()

    def test_healthcheck_reports_unreadable_db(self) -> None:
        from app.__main__ import healthcheck
        from app.config import build_config

        with tempfile.TemporaryDirectory() as tmp:
            config = build_config(
                {
                    "HARDCOVER_TOKEN": "t",
                    "BOOKORBIT_BASE_URL": "http://x:3000",
                    "BOOKORBIT_API_KEY": "k",
                    "HARDCOVER_LISTS": "A",
                    # Point at a path that cannot be created (a file, not a dir).
                    "STATE_DB": str(Path(tmp) / "not-a-dir" / "state.sqlite3"),
                }
            )
            # Create a file where the parent directory should be.
            Path(tmp, "not-a-dir").write_text("blocker")
            result = healthcheck(config)
            self.assertEqual(result, 1)
