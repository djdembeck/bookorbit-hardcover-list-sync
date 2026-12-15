"""Deterministic fixtures shared by the test suite.

No test makes a live API request. Every HTTP surface is faked here.
"""

from __future__ import annotations

import json
from typing import Any

from app.bookorbit import Collection, LocalBook
from app.hardcover import Edition, ListRow, SourceBook, SourceList, UserBookRow
from app.http import HttpClient


class FakeResponse:
    """A context-manager-compatible HTTP response for urllib-free tests."""

    def __init__(self, status: int, body: Any, headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = body if isinstance(body, str) else json.dumps(body)
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body.encode("utf-8")

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeTransport:
    """Records requests and serves canned responses by URL substring.

    Handlers are tried in insertion order. A handler receives the parsed
    request and returns a FakeResponse or raises to simulate a failure.
    """

    def __init__(self) -> None:
        self.handlers: list[tuple[str, Any]] = []
        self.requests: list[dict[str, Any]] = []

    def on(self, url_fragment: str, handler: Any) -> FakeTransport:
        self.handlers.append((url_fragment, handler))
        return self

    def handle(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> FakeResponse:
        parsed = json.loads(body.decode("utf-8")) if body else None
        self.requests.append({"method": method, "url": url, "headers": headers, "body": parsed})
        for fragment, handler in self.handlers:
            if fragment in url:
                return handler(method, url, headers, parsed)
        raise AssertionError(f"no handler for {method} {url}")

    def mutation_requests(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if request["method"] in ("POST", "PATCH", "DELETE")]


def make_http_client(transport: FakeTransport, **kwargs: Any) -> HttpClient:
    """Build an HttpClient whose urlopen is replaced by the fake transport."""
    import urllib.request

    client = HttpClient(
        secrets=["test-hardcover-token", "test-bookorbit-key"],
        max_retries=kwargs.pop("max_retries", 2),
        timeout_seconds=5,
        request_delay_ms=0,
        sleep=lambda _seconds: None,
        **kwargs,
    )

    def fake_urlopen(request: Any, timeout: float | None = None) -> FakeResponse:
        url = request.full_url
        headers = {k: v for k, v in request.headers.items()}
        return transport.handle(request.get_method(), url, headers, request.data)

    urllib.request.urlopen = fake_urlopen  # type: ignore[assignment]
    return client


# --- Hardcover fixtures -------------------------------------------------


def edition(isbn_13: str | None = None, isbn_10: str | None = None, asin: str | None = None) -> Edition:
    return Edition(id=None, asin=asin, isbn_10=isbn_10, isbn_13=isbn_13, reading_format_id=1, mappings=())


def source_book(book_id: int, title: str, authors: tuple[str, ...] = (), slug: str | None = None, editions: tuple[Edition, ...] = ()) -> SourceBook:
    return SourceBook(id=book_id, slug=slug, title=title, authors=authors, editions=editions, editions_capped=False)


def list_row(row_id: int, list_id: int, book: SourceBook, position: int | None = 0, edition_: Edition | None = None) -> ListRow:
    return ListRow(
        id=row_id,
        list_id=list_id,
        book_id=book.id,
        position=position,
        date_added="2026-01-01T00:00:00Z",
        edition=edition_,
        book=book,
    )


def user_book_row(row_id: int, book: SourceBook, edition_: Edition | None = None) -> UserBookRow:
    return UserBookRow(
        id=row_id,
        book_id=book.id,
        status_id=1,
        date_added="2026-01-01T00:00:00Z",
        edition=edition_,
        book=book,
    )


class FakeHardcover:
    """A HardcoverClient subclass that serves fixtures without network."""

    def __init__(
        self,
        user_id: int = 42,
        lists: tuple[SourceList, ...] = (),
        list_rows: dict[int, tuple[ListRow, ...]] | None = None,
        want_to_read: tuple[UserBookRow, ...] = (),
    ) -> None:
        self._user_id = user_id
        self._lists = lists
        self._list_rows = list_rows or {}
        self._want_to_read = want_to_read

    def get_user_id(self) -> int:
        return self._user_id

    def get_lists(self, user_id: int) -> tuple[SourceList, ...]:
        return self._lists

    def get_list_rows(self, list_id: int) -> tuple[ListRow, ...]:
        return self._list_rows.get(list_id, ())

    def get_want_to_read_rows(self, user_id: int) -> tuple[UserBookRow, ...]:
        return self._want_to_read


# --- BookOrbit fixtures --------------------------------------------------


def local_book(
    book_id: int,
    title: str,
    authors: tuple[str, ...] = (),
    isbn13: str | None = None,
    hardcover_id: str | None = None,
    read_status: str | None = None,
) -> LocalBook:
    return LocalBook(
        id=book_id,
        title=title,
        subtitle=None,
        authors=authors,
        isbn13=isbn13,
        hardcover_id=hardcover_id,
        hardcover_edition_id=None,
        read_status=read_status,
        library_id=1,
    )


class FakeBookOrbit:
    """A BookOrbitClient subclass that serves fixtures without network.

    Mutation calls are recorded so tests can assert zero writes in dry-run.
    """

    def __init__(
        self,
        collections: tuple[Collection, ...] = (),
        local_books: tuple[LocalBook, ...] = (),
        collection_books: dict[int, tuple[int, ...]] | None = None,
    ) -> None:
        self._collections = collections
        self._local_books = local_books
        self._collection_books = collection_books or {}
        self._status: dict[int, str] = {book.id: book.read_status for book in local_books if book.read_status}
        self.mutations: list[tuple[str, Any]] = []
        self.detail_calls: list[int] = []

    def whoami(self) -> dict[str, Any]:
        return {"id": 1}

    def list_collections(self) -> tuple[Collection, ...]:
        return self._collections

    def create_collection(self, name: str, icon: str) -> Collection:
        self.mutations.append(("create_collection", (name, icon)))
        collection = Collection(id=100 + len(self._collections), name=name, is_owner=True, book_count=0)
        self._collections = self._collections + (collection,)
        return collection

    def get_collection_books(self, collection_id: int) -> tuple:
        from app.bookorbit import CollectionBook

        ids = self._collection_books.get(collection_id, ())
        by_id = {book.id: book for book in self._local_books}
        return tuple(CollectionBook(id=book_id, title=by_id[book_id].title if book_id in by_id else None) for book_id in ids)

    def query_books(self) -> tuple[LocalBook, ...]:
        return self._local_books

    def get_book_detail(self, book_id: int) -> dict[str, Any] | None:
        self.detail_calls.append(book_id)
        return None

    def add_collection_books(self, collection_id: int, book_ids: list[int]) -> None:
        self.mutations.append(("add_collection_books", (collection_id, book_ids)))
        current = list(self._collection_books.get(collection_id, ()))
        for book_id in book_ids:
            if book_id not in current:
                current.append(book_id)
        self._collection_books[collection_id] = tuple(current)

    def remove_collection_books(self, collection_id: int, book_ids: list[int]) -> None:
        self.mutations.append(("remove_collection_books", (collection_id, book_ids)))
        current = [book_id for book_id in self._collection_books.get(collection_id, ()) if book_id not in book_ids]
        self._collection_books[collection_id] = tuple(current)

    def set_book_status(self, book_id: int, status: str) -> None:
        self.mutations.append(("set_book_status", (book_id, status)))
        self._status[book_id] = status
