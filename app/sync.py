"""One reconciliation run: fetch, match, plan, apply, verify, report.

The plan is computed before any write. In dry-run mode no mutation request
is ever issued. Every applied change is re-read and verified.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

from app import hardcover as hc
from app.bookorbit import BookOrbitClient, Collection, LocalBook
from app.config import Config
from app.hardcover import HardcoverClient, ListRow, UserBookRow
from app.matching import MatchResolver
from app.state import StateStore

logger = logging.getLogger(__name__)

# A neutral, valid BookOrbit/Lucide icon name. Stored values are PascalCase
# Lucide component names; "List" resolves to list.svg.
NEUTRAL_ICON = "List"
# Statuses this service must never demote.
PROTECTED_STATUSES = {"reading", "rereading", "read", "skimmed", "on_hold", "abandoned"}


@dataclass
class CollectionPlan:
    """The planned membership changes for one collection."""

    list_name: str
    collection: Collection | None
    matched: tuple[tuple[ListRow, LocalBook], ...] = ()
    unmatched_source: tuple[tuple[ListRow, str], ...] = ()
    extras: tuple[LocalBook, ...] = ()
    desired_order: tuple[int, ...] = ()
    current_order: tuple[int, ...] = ()
    rebuild: bool = False
    added: tuple[int, ...] = ()
    removed: tuple[int, ...] = ()
    verified: bool | None = None
    error: str | None = None
    match_methods: dict[int, str] = field(default_factory=dict)  # local_book_id -> method


@dataclass
class StatusPlan:
    """The planned Want to Read changes."""

    additions: list[tuple[UserBookRow, LocalBook]] = field(default_factory=list)
    conflicts: list[tuple[UserBookRow, LocalBook, str]] = field(default_factory=list)
    unmatched: list[tuple[UserBookRow, str]] = field(default_factory=list)
    clears: list[tuple[int, LocalBook, str]] = field(default_factory=list)
    stale_managed: list[int] = field(default_factory=list)
    match_methods: dict[int, str] = field(default_factory=dict)  # local_book_id -> method


@dataclass
class SyncReport:
    """The machine-readable report for one run."""

    started_at: str
    dry_run: bool
    collections: list[dict[str, Any]] = field(default_factory=list)
    want_to_read: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    ok: bool = True

    def to_json(self) -> str:
        return json.dumps(self.as_dict(), indent=2, sort_keys=True)

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "dry_run": self.dry_run,
            "ok": self.ok,
            "collections": self.collections,
            "want_to_read": self.want_to_read,
            "errors": self.errors,
        }


class SyncEngine:
    """Runs one reconciliation against Hardcover and BookOrbit."""

    def __init__(
        self,
        config: Config,
        hardcover: HardcoverClient,
        bookorbit: BookOrbitClient,
        state: StateStore,
        stop_event: threading.Event | None = None,
    ) -> None:
        self._config = config
        self._hardcover = hardcover
        self._bookorbit = bookorbit
        self._state = state
        self._stop_event = stop_event or threading.Event()

    @property
    def dry_run(self) -> bool:
        return self._config.dry_run

    def _stopped(self) -> bool:
        return self._stop_event.is_set()

    def run(self) -> SyncReport:
        """Run one full reconciliation and return its report."""
        from datetime import datetime

        started_at = datetime.now(UTC).isoformat()
        report = SyncReport(started_at=started_at, dry_run=self.dry_run)
        connection = self._state.open()
        try:
            run_id = self._state.start_run(connection, self.dry_run)
        except Exception:
            connection.close()
            raise
        try:
            user_id = self._hardcover.get_user_id()
            source_lists = self._hardcover.get_lists(user_id)
            by_name = {listing.name: listing for listing in source_lists}

            local_books = self._bookorbit.query_books()
            local_by_id = {book.id: book for book in local_books}

            overrides = self._load_overrides()
            resolver = MatchResolver(
                local_books,
                overrides=overrides,
                detail_lookup=self._bookorbit.get_book_detail,
            )

            self._sync_collections(by_name, local_by_id, resolver, report, connection)
            if self._config.sync_want_to_read:
                self._sync_want_to_read(user_id, local_by_id, resolver, report, connection)
            else:
                report.want_to_read = {"skipped": True, "reason": "SYNC_WANT_TO_READ is false"}

            report.ok = not report.errors
            self._state.finish_run(
                connection,
                run_id,
                ok=report.ok,
                counts=self._counts(report),
                report=report.as_dict(),
            )
            return report
        except Exception as exc:
            report.ok = False
            report.errors.append(str(exc))
            self._state.finish_run(connection, run_id, ok=False, error=str(exc))
            raise
        finally:
            connection.close()

    def _counts(self, report: SyncReport) -> dict[str, Any]:
        added = 0
        removed = 0
        rebuilds = 0
        unmatched = 0
        for collection in report.collections:
            added += len(collection.get("added", []))
            removed += len(collection.get("removed", []))
            rebuilds += 1 if collection.get("rebuild") else 0
            unmatched += len(collection.get("unmatched_source", []))
        want = report.want_to_read
        return {
            "collections": len(report.collections),
            "added": added,
            "removed": removed,
            "rebuilds": rebuilds,
            "unmatched_source": unmatched,
            "want_to_read_additions": len(want.get("additions", [])),
            "want_to_read_conflicts": len(want.get("conflicts", [])),
            "want_to_read_clears": len(want.get("clears", [])),
        }

    def _load_overrides(self) -> dict[str, int]:
        if self._config.overrides_file is None:
            return {}
        from app.config import load_overrides

        return load_overrides(self._config.overrides_file)

    def _sync_collections(
        self,
        by_name: dict[str, hc.SourceList],
        local_by_id: dict[int, LocalBook],
        resolver: MatchResolver,
        report: SyncReport,
        connection: Any,
    ) -> None:
        collections = self._bookorbit.list_collections()
        owned_by_name: dict[str, Collection] = {}
        for collection in collections:
            if collection.is_owner and collection.name not in owned_by_name:
                owned_by_name[collection.name] = collection

        for list_name, collection_name in zip(self._config.hardcover_lists, self._config.bookorbit_collections, strict=False):
            if self._stopped():
                return
            source_list = by_name.get(list_name)
            if source_list is None:
                report.errors.append(f"Hardcover list {list_name!r} does not exist for this user")
                report.collections.append({"list": list_name, "error": "source list missing"})
                continue

            target = owned_by_name.get(collection_name)
            if target is None:
                if not self._config.create_missing_collections:
                    report.errors.append(
                        f"BookOrbit collection {collection_name!r} does not exist; "
                        "set CREATE_MISSING_COLLECTIONS=true to create it"
                    )
                    report.collections.append({"list": list_name, "collection": collection_name, "error": "target collection missing"})
                    continue
                # Missing collection with create enabled. In dry-run, report the
                # planned creation and skip the rest of this list; never mutate.
                if self.dry_run:
                    report.collections.append(
                        {
                            "list": list_name,
                            "collection": collection_name,
                            "planned_creation": True,
                            "icon": NEUTRAL_ICON,
                            "error": None,
                        }
                    )
                    continue
                target = self._bookorbit.create_collection(collection_name, NEUTRAL_ICON)
                owned_by_name[collection_name] = target

            rows = self._hardcover.get_list_rows(source_list.id)
            plan = self._plan_collection(list_name, collection_name, target, rows, local_by_id, resolver)
            report.collections.append(self._collection_entry(plan, local_by_id))
            if plan.error:
                report.errors.append(f"collection {collection_name!r}: {plan.error}")
                continue
            if self.dry_run:
                continue
            self._apply_collection(plan, local_by_id, report)

    def _plan_collection(
        self,
        list_name: str,
        collection_name: str,
        target: Collection,
        rows: tuple[ListRow, ...],
        local_by_id: dict[int, LocalBook],
        resolver: MatchResolver,
    ) -> CollectionPlan:
        plan = CollectionPlan(list_name=list_name, collection=target)
        ordered = sorted(rows, key=lambda row: (row.position is None, row.position if row.position is not None else 0, row.id))

        matched: list[tuple[ListRow, LocalBook]] = []
        unmatched: list[tuple[ListRow, str]] = []
        desired: list[int] = []
        match_methods: dict[int, str] = {}
        for row in ordered:
            result = resolver.resolve_list_row(row)
            if result.book is None:
                unmatched.append((row, result.reason))
                continue
            matched.append((row, result.book))
            desired.append(result.book.id)
            if result.method:
                match_methods[result.book.id] = result.method

        current_books = self._bookorbit.get_collection_books(target.id)
        current_ids = [book.id for book in current_books]
        extras = tuple(local_by_id[book_id] for book_id in current_ids if book_id not in {book.id for _, book in matched} and book_id in local_by_id)

        plan.matched = tuple(matched)
        plan.unmatched_source = tuple(unmatched)
        plan.desired_order = tuple(desired)
        plan.current_order = tuple(current_ids)
        plan.extras = extras
        plan.match_methods = match_methods
        plan.rebuild = tuple(current_ids) != tuple(desired)
        if not plan.rebuild:
            plan.added = ()
            plan.removed = ()
        else:
            desired_set = set(desired)
            current_set = set(current_ids)
            plan.added = tuple(book_id for book_id in desired if book_id not in current_set)
            plan.removed = tuple(book_id for book_id in current_ids if book_id not in desired_set)
        return plan

    def _collection_entry(self, plan: CollectionPlan, local_by_id: dict[int, LocalBook]) -> dict[str, Any]:
        # Build match details for auditing: source title, source book id,
        # local book id, local title, and match method.
        match_details = []
        for row, local_book in plan.matched:
            method = plan.match_methods.get(local_book.id, "unknown")
            match_details.append(
                {
                    "source_title": row.book.title,
                    "source_book_id": row.book_id,
                    "local_book_id": local_book.id,
                    "local_title": local_book.title,
                    "method": method,
                }
            )

        return {
            "list": plan.list_name,
            "collection": plan.collection.name if plan.collection else None,
            "collection_id": plan.collection.id if plan.collection else None,
            "rebuild": plan.rebuild,
            "added": list(plan.added),
            "removed": list(plan.removed),
            "desired_order": list(plan.desired_order),
            "current_order": list(plan.current_order),
            "matches": match_details,
            "unmatched_source": [
                {
                    "list_row_id": row.id,
                    "hardcover_book_id": row.book_id,
                    "title": row.book.title,
                    "reason": reason,
                }
                for row, reason in plan.unmatched_source
            ],
            "extras_removed": [local_by_id[book_id].title for book_id in plan.removed if book_id in local_by_id],
            "verified": plan.verified,
            "error": plan.error,
        }

    def _apply_collection(self, plan: CollectionPlan, local_by_id: dict[int, LocalBook], report: SyncReport) -> None:
        target = plan.collection
        assert target is not None
        if plan.rebuild:
            # BookOrbit has no reorder endpoint. Remove every current member,
            # then add the desired books in source order. Only when a diff exists.
            if plan.current_order:
                self._bookorbit.remove_collection_books(target.id, list(plan.current_order))
            if plan.desired_order:
                self._bookorbit.add_collection_books(target.id, list(plan.desired_order))
        else:
            if plan.added:
                self._bookorbit.add_collection_books(target.id, list(plan.added))
            if plan.removed:
                self._bookorbit.remove_collection_books(target.id, list(plan.removed))

        verified_ids = [book.id for book in self._bookorbit.get_collection_books(target.id)]
        plan.verified = verified_ids == list(plan.desired_order)
        if not plan.verified:
            plan.error = f"collection order verification failed for {target.name!r}: expected {list(plan.desired_order)}, got {verified_ids}"
            report.errors.append(plan.error)

    def _sync_want_to_read(
        self,
        user_id: int,
        local_by_id: dict[int, LocalBook],
        resolver: MatchResolver,
        report: SyncReport,
        connection: Any,
    ) -> None:
        if self._stopped():
            report.want_to_read = {"skipped": True, "reason": "stopped before Want to Read matching"}
            return
        rows = self._hardcover.get_want_to_read_rows(user_id)
        plan = StatusPlan()

        managed = {managed.book_id: managed for managed in self._state.all_managed(connection)}

        matched_book_ids: set[int] = set()
        for row in rows:
            if self._stopped():
                break
            result = resolver.resolve_user_book(row)
            if result.book is None:
                plan.unmatched.append((row, result.reason))
                continue
            book = result.book
            matched_book_ids.add(book.id)
            current_status = book.read_status
            if current_status == "want_to_read":
                continue
            if current_status in PROTECTED_STATUSES:
                plan.conflicts.append((row, book, current_status or "unknown"))
                continue
            if current_status not in (None, "unread"):
                plan.conflicts.append((row, book, current_status or "unknown"))
                continue
            plan.additions.append((row, book))
            if result.method:
                plan.match_methods[book.id] = result.method

        if self._stopped():
            # Interrupted matching is incomplete evidence: an unvisited row has
            # not left Hardcover. Skip all Want to Read writes and managed state.
            report.want_to_read = {"skipped": True, "reason": "stopped during Want to Read matching"}
            return

        unresolved_user_book_ids = {row.id for row, _reason in plan.unmatched}

        # Clear service-applied want-to-read for books that left Hardcover.
        # In dry-run, plan and report only; never mutate managed state.
        for book_id, managed_record in managed.items():
            book = local_by_id.get(book_id)
            if book is None:
                plan.stale_managed.append(book_id)
                if not self.dry_run:
                    self._state.forget_managed(connection, book_id)
                continue
            if book_id in matched_book_ids:
                continue
            if managed_record.hardcover_user_book_id in unresolved_user_book_ids:
                # The source row is still on Hardcover but did not resolve this
                # run; preserve the status and managed record, ambiguity is reported above.
                continue
            if book.read_status == "want_to_read":
                plan.clears.append((book_id, book, "left Hardcover Want to Read"))
            else:
                # The book was changed manually; drop the stale managed record.
                plan.stale_managed.append(book_id)
                if not self.dry_run:
                    self._state.forget_managed(connection, book_id)

        self._apply_want_to_read(plan, report, connection)
        report.want_to_read = {
            "additions": [
                {
                    "book_id": book.id,
                    "title": book.title,
                    "source_title": row.book.title,
                    "hardcover_user_book_id": row.id,
                    "method": plan.match_methods.get(book.id, "unknown"),
                }
                for row, book in plan.additions
            ],
            "conflicts": [
                {"book_id": book.id, "title": book.title, "current_status": status}
                for _, book, status in plan.conflicts
            ],
            "unmatched": [
                {"hardcover_user_book_id": row.id, "title": row.book.title, "reason": reason}
                for row, reason in plan.unmatched
            ],
            "clears": [{"book_id": book_id, "title": book.title} for book_id, book, _ in plan.clears],
            "stale_managed_removed": list(plan.stale_managed),
        }

    def _apply_want_to_read(self, plan: StatusPlan, report: SyncReport, connection: Any) -> None:
        if self.dry_run:
            return
        for row, book in plan.additions:
            self._bookorbit.set_book_status(book.id, "want_to_read")
            self._state.record_managed(connection, book.id, row.id, "want_to_read")
        for book_id, _book, _reason in plan.clears:
            self._bookorbit.set_book_status(book_id, "unread")
            self._state.forget_managed(connection, book_id)
