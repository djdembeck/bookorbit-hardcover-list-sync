"""Hardcover GraphQL client.

The client reads lists, list rows, and Want to Read user-book rows with
keyset pagination. It never mutates the source. Tokens stay out of logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import HARDCOVER_ENDPOINT
from app.http import HttpClient

KEYSET_PAGE_SIZE = 100
# One extra edition row per work so a capped result is distinguishable from
# a work that has exactly the limit number of editions.
AUDIO_EDITION_LIMIT = 100
AUDIO_EDITION_QUERY_LIMIT = AUDIO_EDITION_LIMIT + 1
# Bound pagination so a misbehaving API cannot loop forever.
MAX_PAGES = 500

ME_QUERY = "query GetMe { me { id } }"

LISTS_QUERY = """query GetLists($user: Int!) {
  lists(where: {user_id: {_eq: $user}}) { id name }
}"""

LIST_BOOKS_QUERY = """query GetListBooks($list: Int!, $after: Int!) {
  list_books(
    where: {list_id: {_eq: $list}, id: {_gt: $after}}
    order_by: {id: asc}
    limit: 100
  ) {
    id
    book_id
    list_id
    position
    date_added
    edition {
      id
      asin
      isbn_10
      isbn_13
      reading_format_id
      book_mappings {
        external_id
        platform { name }
      }
    }
    book {
      id
      slug
      title
      contributions {
        contribution
        author { name }
      }
      editions(
        where: {reading_format_id: {_in: [2, 3]}}
        order_by: {id: asc}
        limit: 101
      ) {
        id
        asin
        isbn_10
        isbn_13
        reading_format_id
        book_mappings {
          external_id
          platform { name }
        }
      }
    }
  }
}"""

USER_BOOKS_QUERY = """query GetUserBooks($user: Int!, $after: Int!) {
  user_books(
    where: {user_id: {_eq: $user}, status_id: {_eq: 1}, id: {_gt: $after}}
    order_by: {id: asc}
    limit: 100
  ) {
    id
    book_id
    status_id
    date_added
    edition {
      id
      asin
      isbn_10
      isbn_13
      reading_format_id
      book_mappings {
        external_id
        platform { name }
      }
    }
    book {
      id
      slug
      title
      contributions {
        contribution
        author { name }
      }
    }
  }
}"""


class HardcoverError(RuntimeError):
    """A GraphQL error response or an invalid payload shape."""


@dataclass(frozen=True)
class Edition:
    """One edition of a work, with the identifiers used for matching."""

    id: int | None
    asin: str | None
    isbn_10: str | None
    isbn_13: str | None
    reading_format_id: int | None
    mappings: tuple[tuple[str, str], ...]  # (platform name, external id)


@dataclass(frozen=True)
class SourceBook:
    """The book identity of a list row or user-book row."""

    id: int
    slug: str | None
    title: str | None
    authors: tuple[str, ...]
    editions: tuple[Edition, ...]
    editions_capped: bool


@dataclass(frozen=True)
class ListRow:
    """One Hardcover list row."""

    id: int
    list_id: int
    book_id: int
    position: int | None
    date_added: str | None
    edition: Edition | None
    book: SourceBook


@dataclass(frozen=True)
class UserBookRow:
    """One Hardcover Want to Read user-book row."""

    id: int
    book_id: int
    status_id: int
    date_added: str | None
    edition: Edition | None
    book: SourceBook


@dataclass(frozen=True)
class SourceList:
    """A Hardcover list owned by the user."""

    id: int
    name: str


def _parse_edition(raw: dict[str, Any] | None) -> Edition | None:
    if not raw:
        return None
    mappings: list[tuple[str, str]] = []
    for mapping in raw.get("book_mappings") or []:
        platform = (mapping.get("platform") or {}).get("name")
        external_id = mapping.get("external_id")
        if platform and external_id:
            mappings.append((str(platform), str(external_id)))
    return Edition(
        id=raw.get("id"),
        asin=raw.get("asin"),
        isbn_10=raw.get("isbn_10"),
        isbn_13=raw.get("isbn_13"),
        reading_format_id=raw.get("reading_format_id"),
        mappings=tuple(mappings),
    )


def _parse_source_book(raw: dict[str, Any] | None, limit: int | None = None) -> SourceBook | None:
    if not raw:
        return None
    authors: list[str] = []
    for contribution in raw.get("contributions") or []:
        author = (contribution.get("author") or {}).get("name")
        if author:
            authors.append(str(author))
    editions_raw = raw.get("editions") or []
    capped = False
    if limit is not None and len(editions_raw) > limit:
        editions_raw = editions_raw[:limit]
        capped = True
    editions = tuple(e for e in (_parse_edition(item) for item in editions_raw) if e is not None)
    return SourceBook(
        id=int(raw["id"]),
        slug=raw.get("slug"),
        title=raw.get("title"),
        authors=tuple(authors),
        editions=editions,
        editions_capped=capped,
    )


class HardcoverClient:
    """Read-only Hardcover GraphQL client."""

    def __init__(self, client: HttpClient, token: str) -> None:
        self._client = client
        self._client._register_secret(token)
        self._headers = {"Authorization": f"Bearer {token}"}

    def _graphql(self, query: str, variables: dict[str, Any]) -> Any:
        response = self._client.request("POST", HARDCOVER_ENDPOINT, headers=self._headers, json_body={"query": query, "variables": variables})
        payload = response.json()
        if not isinstance(payload, dict):
            raise HardcoverError(f"unexpected GraphQL response shape from {HARDCOVER_ENDPOINT}")
        errors = payload.get("errors")
        if errors:
            raise HardcoverError(f"Hardcover GraphQL errors: {errors}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise HardcoverError("Hardcover GraphQL response has no data")
        return data

    def get_user_id(self) -> int:
        data = self._graphql(ME_QUERY, {})
        me_raw = data.get("me")
        # The live Hardcover API returns me as a list: {"me": [{"id": 12345}]}
        # Keep dict compatibility for older or alternate response shapes.
        if isinstance(me_raw, list):
            if not me_raw or not isinstance(me_raw[0], dict):
                raise HardcoverError("Hardcover me query returned an empty or invalid list")
            user_id = me_raw[0].get("id")
        elif isinstance(me_raw, dict):
            user_id = me_raw.get("id")
        else:
            raise HardcoverError("Hardcover me query did not return an object or list")
        if not isinstance(user_id, int):
            raise HardcoverError("Hardcover me query did not return an id")
        return user_id

    def get_lists(self, user_id: int) -> tuple[SourceList, ...]:
        data = self._graphql(LISTS_QUERY, {"user": user_id})
        lists_raw = data.get("lists") or []
        result: list[SourceList] = []
        for item in lists_raw:
            name = item.get("name")
            list_id = item.get("id")
            if name is None or list_id is None:
                continue
            result.append(SourceList(id=int(list_id), name=str(name)))
        return tuple(result)

    def get_list_rows(self, list_id: int) -> tuple[ListRow, ...]:
        """Fetch all rows of one list with keyset pagination on ``list_books.id``."""
        rows: list[ListRow] = []
        after = 0
        pages = 0
        while pages < MAX_PAGES:
            pages += 1
            data = self._graphql(LIST_BOOKS_QUERY, {"list": list_id, "after": after})
            batch = data.get("list_books") or []
            if not batch:
                return tuple(rows)
            for item in batch:
                if item.get("list_id") != list_id:
                    raise HardcoverError(f"list_books page returned a row for another list (expected {list_id})")
                book = _parse_source_book(item.get("book"), limit=AUDIO_EDITION_LIMIT)
                if book is None:
                    raise HardcoverError("list_books row has no book payload")
                rows.append(
                    ListRow(
                        id=int(item["id"]),
                        list_id=int(item["list_id"]),
                        book_id=int(item["book_id"]),
                        position=item.get("position"),
                        date_added=item.get("date_added"),
                        edition=_parse_edition(item.get("edition")),
                        book=book,
                    )
                )
            last_id = int(batch[-1]["id"])
            if last_id <= after:
                raise HardcoverError("list_books pagination did not advance")
            after = last_id
        raise HardcoverError(f"list_books pagination exceeded {MAX_PAGES} pages for list {list_id}")

    def get_want_to_read_rows(self, user_id: int) -> tuple[UserBookRow, ...]:
        """Fetch all Want to Read user-book rows with keyset pagination on ``user_books.id``."""
        rows: list[UserBookRow] = []
        after = 0
        pages = 0
        while pages < MAX_PAGES:
            pages += 1
            data = self._graphql(USER_BOOKS_QUERY, {"user": user_id, "after": after})
            batch = data.get("user_books") or []
            if not batch:
                return tuple(rows)
            for item in batch:
                if item.get("status_id") != 1:
                    raise HardcoverError(f"user_books page returned a row with status_id {item.get('status_id')} (expected 1)")
                book = _parse_source_book(item.get("book"))
                if book is None:
                    raise HardcoverError("user_books row has no book payload")
                rows.append(
                    UserBookRow(
                        id=int(item["id"]),
                        book_id=int(item["book_id"]),
                        status_id=int(item["status_id"]),
                        date_added=item.get("date_added"),
                        edition=_parse_edition(item.get("edition")),
                        book=book,
                    )
                )
            last_id = int(batch[-1]["id"])
            if last_id <= after:
                raise HardcoverError("user_books pagination did not advance")
            after = last_id
        raise HardcoverError(f"user_books pagination exceeded {MAX_PAGES} pages")
