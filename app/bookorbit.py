"""BookOrbit REST API client.

The client reads and mutates collections and read statuses through the
``/api/v1`` surface. It is the only module that talks to BookOrbit.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.http import HttpClient

API_PREFIX = "/api/v1"
PAGE_SIZE = 100


class BookOrbitError(RuntimeError):
    """A BookOrbit request failed in a non-retryable way."""


@dataclass(frozen=True)
class LocalBook:
    """One local BookOrbit book card, as returned by the global query."""

    id: int
    title: str | None
    isbn13: str | None
    hardcover_id: str | None
    hardcover_edition_id: str | None
    read_status: str | None
    library_id: int | None
    subtitle: str | None = None
    authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Collection:
    """One collection visible to the authenticated user."""

    id: int
    name: str
    is_owner: bool
    book_count: int


@dataclass(frozen=True)
class CollectionBook:
    """One book inside a collection, in collection order."""

    id: int
    title: str | None


class BookOrbitClient:
    """BookOrbit API client built on the shared HttpClient."""

    def __init__(self, client: HttpClient, base_url: str, api_key: str) -> None:
        self._client = client
        self._client._register_secret(api_key)
        self._base = f"{base_url.rstrip('/')}{API_PREFIX}"
        self._headers = {"Authorization": f"Bearer {api_key}"}

    def _request(self, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None) -> Any:
        url = f"{self._base}{path}"
        response = self._client.request(method, url, headers=self._headers, json_body=json_body, params=params)
        return response.json()

    def whoami(self) -> dict[str, Any]:
        """Validate the API key and get the authenticated user."""
        data = self._request("GET", "/auth/me")
        if not isinstance(data, dict) or "id" not in data:
            raise BookOrbitError("BookOrbit /auth/me did not return a user")
        return data

    def list_collections(self) -> tuple[Collection, ...]:
        """Return collections visible to the user, in API order."""
        data = self._request("GET", "/collections")
        items = data if isinstance(data, list) else []
        result: list[Collection] = []
        for item in items:
            try:
                result.append(
                    Collection(
                        id=int(item["id"]),
                        name=str(item["name"]),
                        is_owner=bool(item.get("isOwner", False)),
                        book_count=int(item.get("bookCount", 0)),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        return tuple(result)

    def create_collection(self, name: str, icon: str) -> Collection:
        data = self._request("POST", "/collections", json_body={"name": name, "icon": icon})
        return Collection(
            id=int(data["id"]),
            name=str(data["name"]),
            is_owner=bool(data.get("isOwner", True)),
            book_count=int(data.get("bookCount", 0)),
        )

    def get_collection_books(self, collection_id: int) -> tuple[CollectionBook, ...]:
        """Return all books of one collection in collection order."""
        books: list[CollectionBook] = []
        page = 0
        while True:
            data = self._request("GET", f"/collections/{collection_id}/books", params={"page": page, "size": PAGE_SIZE})
            items = data.get("items") if isinstance(data, dict) else None
            if items is None:
                raise BookOrbitError(f"unexpected collection books response for collection {collection_id}")
            for item in items:
                try:
                    books.append(CollectionBook(id=int(item["id"]), title=item.get("title")))
                except (KeyError, TypeError, ValueError):
                    continue
            total = data.get("total", 0) if isinstance(data, dict) else 0
            page += 1
            if not items or len(books) >= int(total):
                return tuple(books)

    def query_books(self) -> tuple[LocalBook, ...]:
        """Page through every visible book with a stable title sort."""
        books: list[LocalBook] = []
        page = 0
        while True:
            body = {
                "sort": [{"field": "title", "dir": "asc"}],
                "pagination": {"page": page, "size": PAGE_SIZE},
            }
            data = self._request("POST", "/books/query", json_body=body)
            items = data.get("items") if isinstance(data, dict) else None
            if items is None:
                raise BookOrbitError("unexpected books query response")
            for item in items:
                try:
                    books.append(
                        LocalBook(
                            id=int(item["id"]),
                            title=item.get("title"),
                            subtitle=item.get("subtitle"),
                            authors=tuple(str(a) for a in item.get("authors") or []),
                            isbn13=item.get("isbn13"),
                            hardcover_id=item.get("hardcoverId"),
                            hardcover_edition_id=item.get("hardcoverEditionId"),
                            read_status=(item.get("readStatus") or {}).get("status") if isinstance(item.get("readStatus"), dict) else None,
                            library_id=item.get("libraryId"),
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            total = int(data.get("total", 0))
            page += 1
            if not items or len(books) >= total:
                return tuple(books)

    def get_book_detail(self, book_id: int) -> dict[str, Any] | None:
        """Fetch one book's detail, including providerIds. Returns None on 404."""
        try:
            data = self._request("GET", f"/books/{book_id}")
        except Exception as exc:  # noqa: BLE001 - narrow 404 handling below
            if getattr(exc, "status", None) == 404:
                return None
            raise
        return data if isinstance(data, dict) else None

    def add_collection_books(self, collection_id: int, book_ids: list[int]) -> None:
        self._request("POST", f"/collections/{collection_id}/books", json_body={"bookIds": book_ids})

    def remove_collection_books(self, collection_id: int, book_ids: list[int]) -> None:
        self._request("DELETE", f"/collections/{collection_id}/books", json_body={"bookIds": book_ids})

    def set_book_status(self, book_id: int, status: str) -> None:
        self._request("PATCH", f"/books/{book_id}/status", json_body={"status": status})
