"""Sync engine tests: collection plans, want-to-read safety, dry-run purity."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from app.bookorbit import Collection
from app.config import build_config
from app.hardcover import SourceList
from app.matching import MatchResolver
from app.state import StateStore
from app.sync import SyncEngine
from tests.fixtures import (
    FakeBookOrbit,
    FakeHardcover,
    list_row,
    local_book,
    source_book,
    user_book_row,
)

BASE_ENV = {
    "HARDCOVER_TOKEN": "token",
    "BOOKORBIT_BASE_URL": "http://bookorbit-app:3000",
    "BOOKORBIT_API_KEY": "key",
    "HARDCOVER_LISTS": "Reading List,Next Reads",
    "STATE_DB": "/tmp/state.sqlite3",
}


def make_config(tmp: str, **overrides: str) -> object:
    env = dict(BASE_ENV, STATE_DB=str(Path(tmp) / "state.sqlite3"))
    env.update(overrides)
    return build_config(env)


class CollectionPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def engine(self, **overrides: str) -> SyncEngine:
        config = make_config(self.tmp, **overrides)
        state = StateStore(config.state_db)
        return SyncEngine(config, FakeHardcover(), FakeBookOrbit(), state)

    def test_no_change_plan(self) -> None:
        book = local_book(1, "Dune", ("Frank Herbert",), hardcover_id="dune")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"), SourceList(id=8, name="Next Reads")),
            list_rows={7: (list_row(10, 7, source_book(100, "Dune", ("Frank Herbert",), slug="dune")),)},
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=1), Collection(id=51, name="Next Reads", is_owner=True, book_count=0)),
            local_books=(book,),
            collection_books={50: (1,)},
        )
        config = make_config(self.tmp)
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertTrue(report.ok)
        collection = report.collections[0]
        self.assertFalse(collection["rebuild"])
        self.assertEqual(collection["added"], [])
        self.assertEqual(collection["removed"], [])
        self.assertEqual(bookorbit.mutations, [])

    def test_add_and_remove_plan(self) -> None:
        keep = local_book(1, "Dune", hardcover_id="dune")
        add = local_book(2, "Dune Messiah", hardcover_id="messiah")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={
                7: (
                    list_row(10, 7, source_book(100, "Dune", slug="dune")),
                    list_row(11, 7, source_book(101, "Dune Messiah", slug="messiah")),
                )
            },
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=1),),
            local_books=(keep, add),
            collection_books={50: (1,)},
        )
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        collection = report.collections[0]
        self.assertTrue(collection["rebuild"])
        # Book 1 stays (it is in the desired order); book 2 is added.
        self.assertEqual(collection["removed"], [])
        self.assertEqual(collection["added"], [2])
        self.assertEqual(collection["desired_order"], [1, 2])

    def test_order_rebuild_when_membership_same(self) -> None:
        book_a = local_book(1, "A", hardcover_id="a")
        book_b = local_book(2, "B", hardcover_id="b")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={
                7: (
                    list_row(10, 7, source_book(100, "B", slug="b"), position=0),
                    list_row(11, 7, source_book(101, "A", slug="a"), position=1),
                )
            },
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=2),),
            local_books=(book_a, book_b),
            collection_books={50: (1, 2)},
        )
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        collection = report.collections[0]
        self.assertTrue(collection["rebuild"])
        self.assertEqual(collection["desired_order"], [2, 1])

    def test_unmatched_source_row_reported(self) -> None:
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: (list_row(10, 7, source_book(100, "Nowhere Book", ("Unknown",)), position=0),)},
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(),
            collection_books={50: ()},
        )
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        collection = report.collections[0]
        self.assertEqual(len(collection["unmatched_source"]), 1)
        self.assertIn("reason", collection["unmatched_source"][0])

    def test_missing_source_list_is_error(self) -> None:
        hardcover = FakeHardcover(lists=())
        bookorbit = FakeBookOrbit(collections=())
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertFalse(report.ok)
        self.assertTrue(any("Reading List" in error for error in report.errors))

    def test_missing_collection_without_create_flag(self) -> None:
        hardcover = FakeHardcover(lists=(SourceList(id=7, name="Reading List"),), list_rows={7: ()})
        bookorbit = FakeBookOrbit(collections=())
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertFalse(report.ok)
        self.assertTrue(any("CREATE_MISSING_COLLECTIONS" in error for error in report.errors))

    def test_missing_collection_created_with_flag(self) -> None:
        hardcover = FakeHardcover(lists=(SourceList(id=7, name="Reading List"),), list_rows={7: ()})
        bookorbit = FakeBookOrbit(collections=())
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List", CREATE_MISSING_COLLECTIONS="true")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertTrue(report.ok)
        self.assertTrue(any(kind == "create_collection" for kind, _ in bookorbit.mutations))


class DryRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dry_run_zero_mutations(self) -> None:
        book = local_book(1, "Dune", hardcover_id="dune")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: (list_row(10, 7, source_book(100, "Dune", slug="dune")),)},
            want_to_read=(user_book_row(20, source_book(200, "Dune", slug="dune")),),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
            collection_books={50: ()},
        )
        config = make_config(self.tmp, HARDCOVER_LISTS="Reading List", DRY_RUN="true")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertEqual(bookorbit.mutations, [])
        self.assertTrue(report.dry_run)
        collection = report.collections[0]
        self.assertEqual(collection["added"], [1])

    def test_dry_run_want_to_read_no_writes(self) -> None:
        config = build_config(
            {
                "HARDCOVER_TOKEN": "token",
                "BOOKORBIT_BASE_URL": "http://bookorbit-app:3000",
                "BOOKORBIT_API_KEY": "key",
                "HARDCOVER_LISTS": "Reading List",
                "STATE_DB": str(Path(self.tmp) / "state.sqlite3"),
                "DRY_RUN": "true",
            }
        )
        state = StateStore(config.state_db)
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(local_book(1, "Dune", read_status="unread", hardcover_id="200"),),
        )
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(user_book_row(20, source_book(200, "Dune")),),
        )
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()
        self.assertEqual(bookorbit.mutations, [])
        self.assertEqual(len(report.want_to_read["additions"]), 1)


class WantToReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _engine(
        self,
        bookorbit: FakeBookOrbit,
        hardcover: FakeHardcover,
        stop_event: threading.Event | None = None,
        **overrides: str,
    ) -> tuple[SyncEngine, StateStore]:
        config = build_config(
            {
                "HARDCOVER_TOKEN": "token",
                "BOOKORBIT_BASE_URL": "http://bookorbit-app:3000",
                "BOOKORBIT_API_KEY": "key",
                "HARDCOVER_LISTS": "Reading List",
                "STATE_DB": str(Path(self.tmp) / "state.sqlite3"),
                **overrides,
            }
        )
        state = StateStore(config.state_db)
        return SyncEngine(config, hardcover, bookorbit, state, stop_event=stop_event), state

    def test_add_want_to_read_when_unread(self) -> None:
        book = local_book(1, "Dune", read_status="unread")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(user_book_row(20, source_book(200, "Dune")),),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
        )
        engine, _ = self._engine(bookorbit, hardcover)
        report = engine.run()
        self.assertEqual(len(report.want_to_read["additions"]), 1)
        self.assertIn(("set_book_status", (1, "want_to_read")), bookorbit.mutations)

    def test_never_demote_reading(self) -> None:
        book = local_book(1, "Dune", read_status="reading")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(user_book_row(20, source_book(200, "Dune")),),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
        )
        engine, _ = self._engine(bookorbit, hardcover)
        report = engine.run()
        self.assertEqual(len(report.want_to_read["conflicts"]), 1)
        self.assertNotIn(("set_book_status", (1, "want_to_read")), bookorbit.mutations)

    def test_clear_service_applied_status_when_left(self) -> None:
        book = local_book(1, "Dune", read_status="want_to_read")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
        )
        engine, state = self._engine(bookorbit, hardcover)
        # Record a managed status first, simulating a previous run.
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        connection.close()
        report = engine.run()
        self.assertEqual(len(report.want_to_read["clears"]), 1)
        self.assertIn(("set_book_status", (1, "unread")), bookorbit.mutations)

    def test_manual_change_preserved(self) -> None:
        # Managed record exists but the book is now 'read' (manual change).
        book = local_book(1, "Dune", read_status="read")
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
        )
        engine, state = self._engine(bookorbit, hardcover)
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        connection.close()
        report = engine.run()
        self.assertEqual(report.want_to_read["stale_managed_removed"], [1])
        self.assertNotIn(("set_book_status", (1, "unread")), bookorbit.mutations)
        # The stale record is gone.
        connection = state.open()
        self.assertIsNone(state.get_managed(connection, 1))
        connection.close()

    def test_sync_want_to_read_disabled(self) -> None:
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(user_book_row(20, source_book(200, "Dune")),),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(local_book(1, "Dune", read_status="unread"),),
        )
        engine, _ = self._engine(bookorbit, hardcover, SYNC_WANT_TO_READ="false")
        report = engine.run()
        self.assertTrue(report.want_to_read.get("skipped"))
        self.assertEqual(bookorbit.mutations, [])

    def test_interrupted_matching_skips_writes_and_keeps_managed(self) -> None:
        stop = threading.Event()

        class StopAfterFirstResolver(MatchResolver):
            def resolve_user_book(self, row):
                result = super().resolve_user_book(row)
                stop.set()
                return result

        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(
                user_book_row(20, source_book(200, "Dune")),
                user_book_row(21, source_book(201, "Dune Messiah")),
            ),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(
                local_book(1, "Dune", read_status="want_to_read"),
                local_book(2, "Dune Messiah", read_status="want_to_read"),
            ),
        )
        engine, state = self._engine(bookorbit, hardcover, stop_event=stop)
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        state.record_managed(connection, 2, 21, "want_to_read")
        connection.close()
        with mock.patch("app.sync.MatchResolver", StopAfterFirstResolver):
            report = engine.run()
        self.assertTrue(report.want_to_read.get("skipped"))
        self.assertEqual(bookorbit.mutations, [])
        connection = state.open()
        self.assertIsNotNone(state.get_managed(connection, 1))
        self.assertIsNotNone(state.get_managed(connection, 2))
        connection.close()

    def test_ambiguous_match_preserves_status_and_managed_record(self) -> None:
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(
                user_book_row(20, source_book(200, "Dune")),
                user_book_row(21, source_book(201, "Duplicate Title")),
            ),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(
                local_book(1, "Dune", read_status="want_to_read"),
                local_book(2, "Duplicate Title", read_status="want_to_read"),
                local_book(3, "Duplicate Title", read_status="unread"),
            ),
        )
        engine, state = self._engine(bookorbit, hardcover)
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        state.record_managed(connection, 2, 21, "want_to_read")
        connection.close()
        report = engine.run()
        self.assertEqual(bookorbit.mutations, [])
        self.assertEqual([entry["hardcover_user_book_id"] for entry in report.want_to_read["unmatched"]], [21])
        self.assertIn("ambiguous", report.want_to_read["unmatched"][0]["reason"])
        connection = state.open()
        managed = state.get_managed(connection, 2)
        self.assertIsNotNone(managed)
        self.assertEqual(managed.hardcover_user_book_id, 21)  # type: ignore[union-attr]
        connection.close()


if __name__ == "__main__":
    unittest.main()


class DryRunPurityTests(unittest.TestCase):
    """Dry-run must make zero mutation API calls and zero state changes."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _config(self, **overrides: str) -> object:
        env = {
            "HARDCOVER_TOKEN": "token",
            "BOOKORBIT_BASE_URL": "http://bookorbit-app:3000",
            "BOOKORBIT_API_KEY": "key",
            "HARDCOVER_LISTS": "Reading List",
            "STATE_DB": str(Path(self.tmp) / "state.sqlite3"),
            "DRY_RUN": "true",
            **overrides,
        }
        return build_config(env)

    def test_dry_run_missing_collection_no_create(self) -> None:
        # With CREATE_MISSING_COLLECTIONS=true and DRY_RUN=true, the service
        # must report the planned creation but never call create_collection.
        hardcover = FakeHardcover(lists=(SourceList(id=7, name="Reading List"),), list_rows={7: ()})
        bookorbit = FakeBookOrbit(collections=())
        config = self._config(CREATE_MISSING_COLLECTIONS="true")
        state = StateStore(config.state_db)
        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()

        # Zero mutation calls.
        self.assertEqual(bookorbit.mutations, [])
        # The report includes the planned creation.
        collection = report.collections[0]
        self.assertTrue(collection.get("planned_creation"))
        self.assertEqual(collection.get("icon"), "List")

    def test_dry_run_stale_managed_not_forgotten(self) -> None:
        # In dry-run, stale managed records must be reported but not forgotten.
        book = local_book(1, "Dune", read_status="read")  # manually changed
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(),  # book left WTR
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(book,),
        )
        config = self._config()
        state = StateStore(config.state_db)
        # Record a managed status first.
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        connection.close()

        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()

        # The stale record is reported.
        self.assertEqual(report.want_to_read["stale_managed_removed"], [1])
        # But the managed record is still present (dry-run does not mutate state).
        connection = state.open()
        managed = state.get_managed(connection, 1)
        connection.close()
        self.assertIsNotNone(managed)
        self.assertEqual(managed.hardcover_user_book_id, 20)

    def test_dry_run_book_gone_still_not_forgotten(self) -> None:
        # When a managed book is no longer in the local catalog, dry-run must
        # report it as stale but not forget the record.
        hardcover = FakeHardcover(
            lists=(SourceList(id=7, name="Reading List"),),
            list_rows={7: ()},
            want_to_read=(),
        )
        bookorbit = FakeBookOrbit(
            collections=(Collection(id=50, name="Reading List", is_owner=True, book_count=0),),
            local_books=(),  # book 1 is gone
        )
        config = self._config()
        state = StateStore(config.state_db)
        connection = state.open()
        state.record_managed(connection, 1, 20, "want_to_read")
        connection.close()

        engine = SyncEngine(config, hardcover, bookorbit, state)
        report = engine.run()

        self.assertEqual(report.want_to_read["stale_managed_removed"], [1])
        connection = state.open()
        managed = state.get_managed(connection, 1)
        connection.close()
        self.assertIsNotNone(managed)
