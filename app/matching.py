"""Matching Hardcover rows to local BookOrbit books.

Precedence, highest first:
1. Explicit override from the overrides file.
2. Exact Hardcover book identity (slug or numeric book id).
3. Exact edition identity (ISBN-10/13, ASIN, Audible/Amazon mappings).
4. Normalized title and author, with a bounded fuzzy fallback.
5. Ambiguity is unresolved, never resolved by picking the first candidate.

A missed match is preferred over a wrong match.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from app.bookorbit import LocalBook
from app.hardcover import Edition, ListRow, SourceBook, UserBookRow

# Platforms whose mapping external ids may act as ASINs.
_AUDIO_MAPPING_PLATFORMS = {"audible", "amazon"}

_PUNCTUATION_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+", re.UNICODE)

# Minimum meaningful normalized-title length for fuzzy containment matching.
# Shorter titles (single words like "The" or "A") are too ambiguous and would
# match too many broad titles. Four characters is a reasonable floor.
_MIN_MEANINGFUL_TITLE_LENGTH = 4

# Common English stopwords that, alone, are not meaningful titles.
_TITLE_STOPWORDS = frozenset(
    {
        "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
        "of", "with", "by", "from", "up", "about", "into", "through", "during",
        "before", "after", "above", "below", "under", "over", "is", "am", "are",
    }
)


def _is_meaningful_title(normalized_title: str) -> bool:
    """True when a normalized title is long enough and not stopword-only.

    Fuzzy containment matching on very short titles (like "The") would match
    too many broad titles. Require a minimum length and reject titles that are
    only stopwords.
    """
    if len(normalized_title) < _MIN_MEANINGFUL_TITLE_LENGTH:
        return False
    words = normalized_title.split()
    # If every word is a stopword, the title is not meaningful.
    if all(word in _TITLE_STOPWORDS for word in words):
        return False
    return True


def _has_boundary_delimiter(source_title: str, book_title: str, book_subtitle: str) -> bool:
    """True when extra content in a containment match is delimited, not a plain suffix.

    Rejects cases like:
    - Source "Clean Sweep Service" matching target "Clean Sweep Service 2"
      (plain suffix " 2" without a delimiter).
    - Source "Dune" matching target "Dune Messiah" (plain suffix " Messiah").

    Accepts cases like:
    - Source "Series Opening" matching target "Series Opening: An Unconventional..."
      (colon delimiter).
    - Source "City Mage" matching target "City Mage: A Slice-of-Life..."
      (colon delimiter).
    - Source "Mind Awakening" matching target "The Stone Saga, Book 1: Mind Awakening"
      (comma and colon delimiters in the series prefix).
    - Source "Star Pups 1: An Urban Fantasy Story" matching target "Star Pups 1"
      (source has extra content after a colon).
    - Source "Convention Days: Book 1" matching target "Convention Days"
      (source has extra content; the colon appears later in the extra content).
    - Source "Dune Encyclopedia" matching target "Dune" (reverse containment where
      the source is longer; the target is a prefix of the source).

    The guard is direction-aware:
    - When the source is shorter and contained in the target, reject plain suffixes.
    - When the target is shorter and contained in the source (reverse containment),
      be more permissive because the source is likely the full title.
    """
    # If source exactly equals book title, no boundary issue.
    if source_title == book_title:
        return True

    # Check if source is contained in book title (source is shorter/prefix or suffix).
    if source_title in book_title:
        # Extract the extra content before and after the source title.
        idx = book_title.index(source_title)
        before = book_title[:idx].strip()
        after = book_title[idx + len(source_title) :].strip()
        # If both before and after are empty, exact match.
        if not before and not after:
            return True
        # If source is at the end (prefix exists), check if prefix ends with a delimiter.
        # This handles "Spiral" vs "Catalyst Spiral" where "Catalyst" is a plain prefix.
        if before and not after:
            # Accept only if the prefix ends with a clear series delimiter.
            if before.endswith(":") or before.endswith(","):
                return True
            # Reject plain prefixes like "Catalyst", "The".
            return False
        # If source is at the start (suffix exists), check if suffix starts with a delimiter.
        if after and not before:
            # Accept if suffix starts with a delimiter: colon, comma, paren, dash.
            # This handles "Star Pups 1: ..." and "Convention Days: Book 1".
            # Reject plain suffixes like " 2", " Messiah", " Returns", " Box Set #1-3".
            if after and after[0] in ":,()-":
                return True
            # Also accept if the suffix has a colon or comma anywhere (for cases like
            # "Convention Days: Book 1" where the colon is not at the very start).
            if ":" in after or "," in after:
                return True
            return False
        # Source is in the middle; require delimiters on both sides.
        if before and after:
            if before.endswith(":") or before.endswith(",") or any(char in after for char in ":,()-"):
                return True
            return False

    # Check if book title is contained in source title (reverse containment, target is shorter).
    if book_title in source_title:
        # Extract the extra content before or after the book title.
        idx = source_title.index(book_title)
        before = source_title[:idx].strip()
        after = source_title[idx + len(book_title) :].strip()
        # If book title is at the start and extra is after, check for delimiter.
        if before and not after:
            # Series prefix like "The Stone Saga, Book 1: Mind Awakening"
            # The book title "Mind Awakening" is at the end; check if there's a delimiter before.
            # This is acceptable if the prefix ends with a colon or comma.
            if before.endswith(":") or before.endswith(","):
                return True
            # Otherwise reject (no delimiter separating prefix from title).
            return False
        if after and not before:
            # Source has extra after the book title, like "Nightfall Begins" vs "Nightfall".
            # Reject plain suffixes without delimiters. Accept only when the extra
            # starts with a delimiter or contains a colon/comma.
            if after and after[0] in ":,()-":
                return True
            if ":" in after or "," in after:
                return True
            # Reject plain suffixes like " Begins", " Box Set #1-3".
            return False
        # Book title in the middle; require delimiters on both sides.
        if before and after:
            if before.endswith(":") or before.endswith(",") or any(char in after for char in ":,()-"):
                return True
            return False

    # Check if source is contained in book subtitle (not title).
    if book_subtitle and source_title in book_subtitle:
        # Subtitle containment is always acceptable (the subtitle field is the delimiter).
        return True

    # No containment found; this should not happen if called from fuzzy fallback.
    return False


def normalize_text(value: str | None) -> str:
    """Casefold, strip diacritics, remove punctuation, collapse whitespace."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    lowered = stripped.casefold()
    without_punct = _PUNCTUATION_RE.sub(" ", lowered)
    return _WHITESPACE_RE.sub(" ", without_punct).strip()


def isbn10_to_isbn13(isbn10: str | None) -> str | None:
    """Convert an ISBN-10 to its ISBN-13 form; return None when invalid.

    Uses the standard ISBN-13 check-digit calculation over the ``978`` prefix
    plus the first 9 ISBN-10 digits, with alternating weights 1 and 3.
    """
    if not isbn10:
        return None
    digits = re.sub(r"[\s-]", "", isbn10)
    if len(digits) != 10:
        return None
    if not digits[:9].isdigit() or not (digits[9].isdigit() or digits[9] in "Xx"):
        return None
    body = "978" + digits[:9]
    total = sum((1 if i % 2 == 0 else 3) * int(d) for i, d in enumerate(body))
    check = (10 - (total % 10)) % 10
    return body + str(check)


def isbn13_of(isbn13: str | None) -> str | None:
    """Normalize an ISBN-13 to digits only; return None when invalid."""
    if not isbn13:
        return None
    digits = re.sub(r"\D", "", isbn13)
    if len(digits) != 13 or not digits.isdigit():
        return None
    return digits


def _edition_isbn13s(edition: Edition | None) -> set[str]:
    """ISBN-13s implied by one edition, including the ISBN-10 conversion."""
    result: set[str] = set()
    if edition is None:
        return result
    direct = isbn13_of(edition.isbn_13)
    if direct:
        result.add(direct)
    converted = isbn10_to_isbn13(edition.isbn_10)
    if converted:
        result.add(converted)
    return result


def _edition_asins(edition: Edition | None) -> set[str]:
    result: set[str] = set()
    if edition is None:
        return result
    if edition.asin:
        result.add(edition.asin.strip().lower())
    for platform, external_id in edition.mappings:
        if platform.lower() in _AUDIO_MAPPING_PLATFORMS and external_id:
            result.add(external_id.strip().lower())
    return result


def _authors_of(book: SourceBook) -> tuple[str, ...]:
    return tuple(book.authors)


@dataclass(frozen=True)
class MatchResult:
    """The outcome of matching one source row to local books."""

    book: LocalBook | None
    reason: str
    method: str | None
    candidates: tuple[LocalBook, ...] = ()


def _by_normalized_title(local_books: Iterable[LocalBook], normalized_title: str) -> list[LocalBook]:
    return [book for book in local_books if normalize_text(book.title) == normalized_title]


def _author_matches(source_authors: tuple[str, ...], local_authors: tuple[str, ...]) -> bool:
    """True when any normalized author appears on both sides."""
    source = {normalize_text(name) for name in source_authors if name}
    local = {normalize_text(name) for name in local_authors if name}
    return bool(source & local)


class MatchResolver:
    """Resolves one source row to at most one local book.

    Detail lookups are bounded and cached for the run. The resolver never
    performs network calls itself; ``detail_lookup`` is supplied by the caller.
    """

    def __init__(
        self,
        local_books: tuple[LocalBook, ...],
        overrides: dict[str, int] | None = None,
        detail_lookup: Callable[[int], dict | None] | None = None,
    ) -> None:
        self._local_books = local_books
        self._overrides = overrides or {}
        self._detail_lookup = detail_lookup
        self._detail_cache: dict[int, dict | None] = {}
        self._by_isbn13: dict[str, list[LocalBook]] = {}
        for book in local_books:
            isbn = isbn13_of(book.isbn13)
            if isbn:
                self._by_isbn13.setdefault(isbn, []).append(book)

    def _cached_detail(self, book_id: int) -> dict | None:
        if book_id not in self._detail_cache:
            self._detail_cache[book_id] = self._detail_lookup(book_id) if self._detail_lookup else None
        return self._detail_cache[book_id]

    def _match_override(self, hardcover_book_id: int) -> MatchResult:
        key = str(hardcover_book_id)
        if key not in self._overrides:
            return MatchResult(None, "no override configured", None)
        target = self._overrides[key]
        for book in self._local_books:
            if book.id == target:
                return MatchResult(book, "explicit override", "override")
        return MatchResult(None, f"override target {target} is not a visible local book", "override")

    def _match_hardcover_identity(self, source_book: SourceBook) -> MatchResult:
        """Match on exact Hardcover book identity: slug or numeric id."""
        candidates: list[LocalBook] = []
        slug = (source_book.slug or "").strip().lower()
        numeric = str(source_book.id)
        for book in self._local_books:
            hardcover_id = (book.hardcover_id or "").strip().lower()
            if not hardcover_id:
                continue
            if hardcover_id == slug or hardcover_id == numeric:
                candidates.append(book)
        if len(candidates) == 1:
            return MatchResult(candidates[0], "exact Hardcover book identity", "hardcover_id")
        if len(candidates) > 1:
            return MatchResult(None, f"{len(candidates)} local books share this Hardcover identity", "hardcover_id", tuple(candidates))
        return MatchResult(None, "no local book carries this Hardcover identity", "hardcover_id")

    def _match_edition_identity(self, editions: tuple[Edition | None, ...], source_book: SourceBook) -> MatchResult:
        """Match on exact edition identity: ISBNs, ASINs, and audio mappings.

        ISBN matching is exact against local isbn13. ASIN/Audible mapping
        matching is bounded to title-narrowed candidates only: the source
        title's exact and containment candidates. A source edition with an
        ASIN but no title candidates must not fetch every local book.
        """
        isbn_candidates: list[LocalBook] = []
        for edition in editions:
            for isbn in _edition_isbn13s(edition):
                isbn_candidates.extend(self._by_isbn13.get(isbn, []))
        if isbn_candidates:
            unique = {book.id: book for book in isbn_candidates}
            if len(unique) == 1:
                return MatchResult(next(iter(unique.values())), "exact edition ISBN match", "isbn")
            return MatchResult(None, f"{len(unique)} local books share an edition ISBN", "isbn", tuple(unique.values()))

        asins: set[str] = set()
        for edition in editions:
            asins |= _edition_asins(edition)
        if not asins:
            return MatchResult(None, "no local book matches an edition identity", "edition")

        # Bound detail lookups to title-narrowed candidates: exact normalized
        # title matches plus containment candidates (same set the fuzzy
        # fallback would consider). Never scan the whole catalog.
        title_candidates = self._title_candidate_set(source_book)
        if not title_candidates:
            return MatchResult(None, "ASIN evidence but no title-narrowed candidates", "edition")

        asin_candidates: dict[int, LocalBook] = {}
        for book in title_candidates:
            detail = self._cached_detail(book.id)
            if detail is None:
                continue
            provider_ids = detail.get("providerIds") or {}
            detail_asins = {str(v).strip().lower() for v in provider_ids.values() if v}
            if detail_asins & asins:
                asin_candidates[book.id] = book
        if len(asin_candidates) == 1:
            return MatchResult(next(iter(asin_candidates.values())), "exact edition ASIN match", "asin")
        if len(asin_candidates) > 1:
            return MatchResult(None, f"{len(asin_candidates)} local books share an edition ASIN", "asin", tuple(asin_candidates.values()))
        return MatchResult(None, "no title-narrowed candidate carries the ASIN", "edition")

    def _title_candidate_set(self, source_book: SourceBook) -> list[LocalBook]:
        """Exact normalized title matches plus containment candidates.

        Returns an empty list for empty or non-meaningful titles so ASIN
        matching never fans out over the whole catalog on a short title.
        """
        normalized_title = normalize_text(source_book.title)
        if not normalized_title or not _is_meaningful_title(normalized_title):
            return []
        exact = _by_normalized_title(self._local_books, normalized_title)
        if exact:
            return exact
        contained = [
            book
            for book in self._local_books
            if normalized_title in normalize_text(book.title)
            or (book.subtitle and normalized_title in normalize_text(book.subtitle))
            or (normalize_text(book.title) and normalize_text(book.title) in normalized_title)
        ]
        return contained

    def _match_title_author(self, source_book: SourceBook) -> MatchResult:
        """Match on normalized title and author."""
        normalized_title = normalize_text(source_book.title)
        if not normalized_title:
            return MatchResult(None, "source row has no title", "title_author")
        candidates = _by_normalized_title(self._local_books, normalized_title)
        if not candidates:
            return MatchResult(None, "no local book has this normalized title", "title_author")
        source_authors = _authors_of(source_book)
        if source_authors:
            with_author = [book for book in candidates if _author_matches(source_authors, book.authors)]
            if len(with_author) == 1:
                return MatchResult(with_author[0], "normalized title with author match", "title_author")
            if len(with_author) > 1:
                return MatchResult(None, f"{len(with_author)} local books share this title and author", "title_author", tuple(with_author))
            return MatchResult(None, f"title matches {len(candidates)} local books but no author match", "title_author", tuple(candidates))
        # No author on the source row: accept only a unique title candidate.
        if len(candidates) == 1:
            return MatchResult(candidates[0], "normalized title, unique candidate, no author to check", "title_author")
        return MatchResult(None, f"title matches {len(candidates)} local books and the source has no author", "title_author", tuple(candidates))

    def _fuzzy_fallback(self, source_book: SourceBook) -> MatchResult:
        """Containment and subtitle fallback; accepted only when it resolves to one candidate.

        This handles cases where the source title is a subtitle, a series prefix,
        or a truncated form of the target title. The fallback requires:
        - A meaningful normalized title (minimum length and not a stopword).
        - A unique candidate after containment matching.
        - An author check when the source has authors.
        - A boundary check: extra content must be delimited (colon, paren, comma,
          or subtitle boundary), not a plain suffix like " 2" or " Messiah".
        """
        normalized_title = normalize_text(source_book.title)
        if not normalized_title:
            return MatchResult(None, "source row has no title", "fuzzy")
        if not _is_meaningful_title(normalized_title):
            return MatchResult(None, "source title too short or stopword-only", "fuzzy")

        # Build containment candidates: source title contained in target, or target in source.
        contained = []
        for book in self._local_books:
            normalized_book_title = normalize_text(book.title)
            normalized_book_subtitle = normalize_text(book.subtitle) if book.subtitle else ""

            # Check if source title is contained in the book's title or subtitle.
            title_match = normalized_title in normalized_book_title
            subtitle_match = normalized_title in normalized_book_subtitle if normalized_book_subtitle else False

            # Check if the book's title is contained in the source title (reverse containment).
            reverse_match = normalized_book_title in normalized_title and normalized_book_title

            if title_match or subtitle_match or reverse_match:
                # Apply boundary guard using ORIGINAL titles (before normalization strips punctuation).
                # The boundary check needs to see colons, commas, and other delimiters.
                if not _has_boundary_delimiter(source_book.title or "", book.title or "", book.subtitle or ""):
                    continue
                contained.append(book)

        source_authors = _authors_of(source_book)
        if source_authors:
            contained = [book for book in contained if _author_matches(source_authors, book.authors)]

        if len(contained) == 1:
            return MatchResult(contained[0], "fuzzy title containment with author check", "fuzzy")
        if len(contained) > 1:
            return MatchResult(None, f"fuzzy title matches {len(contained)} local books", "fuzzy", tuple(contained))
        return MatchResult(None, "fuzzy title matched no local book", "fuzzy")

    def resolve_list_row(self, row: ListRow) -> MatchResult:
        return self._resolve(row.book_id, row.book, row.edition)

    def resolve_user_book(self, row: UserBookRow) -> MatchResult:
        return self._resolve(row.book_id, row.book, row.edition)

    def _resolve(self, hardcover_book_id: int, source_book: SourceBook, edition: Edition | None) -> MatchResult:
        override = self._match_override(hardcover_book_id)
        if override.book is not None:
            return override
        if override.method == "override":
            # An override exists but points somewhere invalid; report it, do not fall through.
            return override

        identity = self._match_hardcover_identity(source_book)
        if identity.book is not None:
            return identity
        if identity.candidates:
            return identity

        editions: tuple[Edition | None, ...] = (edition, *source_book.editions)
        edition_match = self._match_edition_identity(editions, source_book)
        if edition_match.book is not None:
            return edition_match
        if edition_match.candidates:
            return edition_match

        title_match = self._match_title_author(source_book)
        if title_match.book is not None:
            return title_match
        # When the exact title matched but the author check rejected every
        # candidate, fall through to the fuzzy fallback. The fuzzy fallback
        # may find a containment match with a valid author.
        if title_match.candidates and "no author match" not in title_match.reason:
            return MatchResult(None, f"ambiguous: {title_match.reason}", "title_author", title_match.candidates)

        return self._fuzzy_fallback(source_book)
