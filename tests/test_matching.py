"""Matching precedence, ambiguity, and normalization tests."""

import unittest

from app.bookorbit import LocalBook
from app.hardcover import Edition, SourceBook
from app.matching import MatchResolver, isbn10_to_isbn13, isbn13_of, normalize_text


def book(book_id: int, title: str, authors: tuple[str, ...] = (), isbn13: str | None = None, hardcover_id: str | None = None) -> LocalBook:
    return LocalBook(
        id=book_id,
        title=title,
        subtitle=None,
        authors=authors,
        isbn13=isbn13,
        hardcover_id=hardcover_id,
        hardcover_edition_id=None,
        read_status=None,
        library_id=1,
    )


def source(book_id: int, title: str, authors: tuple[str, ...] = (), slug: str | None = None, editions: tuple[Edition, ...] = ()) -> SourceBook:
    return SourceBook(id=book_id, slug=slug, title=title, authors=authors, editions=editions, editions_capped=False)


class IsbnTests(unittest.TestCase):
    def test_isbn10_to_isbn13(self) -> None:
        # Known values verified against the standard ISBN-13 check-digit
        # calculation over the 978 prefix plus the first 9 ISBN-10 digits.
        self.assertEqual(isbn10_to_isbn13("1094091480"), "9781094091488")
        self.assertEqual(isbn10_to_isbn13("0306406152"), "9780306406157")
        self.assertEqual(isbn10_to_isbn13("080442957X"), "9780804429573")
        self.assertEqual(isbn10_to_isbn13("043942089X"), "9780439420891")
        # Whitespace and hyphens are stripped before conversion.
        self.assertEqual(isbn10_to_isbn13("0-306-40615-2"), "9780306406157")
        self.assertEqual(isbn10_to_isbn13("0 306 40615 2"), "9780306406157")

    def test_isbn10_invalid(self) -> None:
        self.assertIsNone(isbn10_to_isbn13("123"))
        self.assertIsNone(isbn10_to_isbn13("12345678901"))
        self.assertIsNone(isbn10_to_isbn13(None))
        self.assertIsNone(isbn10_to_isbn13(""))
        # Non-digit, non-X characters are invalid.
        self.assertIsNone(isbn10_to_isbn13("030640615A"))

    def test_isbn13_normalize(self) -> None:
        self.assertEqual(isbn13_of("978-0-306-40615-7"), "9780306406157")
        self.assertIsNone(isbn13_of("123"))


class NormalizeTests(unittest.TestCase):
    def test_casefold_diacritics_punctuation(self) -> None:
        self.assertEqual(normalize_text("The Hobbit, or There and Back Again"), normalize_text("the hobbit OR there and back again"))
        self.assertEqual(normalize_text("Crème Brûlée"), normalize_text("creme brulee"))

    def test_empty(self) -> None:
        self.assertEqual(normalize_text(None), "")


class OverrideTests(unittest.TestCase):
    def test_override_wins(self) -> None:
        local = (book(1, "Unrelated"), book(2, "Another"))
        resolver = MatchResolver(local, overrides={"999": 2})
        result = resolver._resolve(999, source(999, "Unrelated"), None)
        self.assertEqual(result.book.id, 2)
        self.assertEqual(result.method, "override")

    def test_override_to_missing_book_reports(self) -> None:
        local = (book(1, "Unrelated"),)
        resolver = MatchResolver(local, overrides={"999": 42})
        result = resolver._resolve(999, source(999, "Unrelated"), None)
        self.assertIsNone(result.book)
        self.assertIn("override", result.reason)


class HardcoverIdentityTests(unittest.TestCase):
    def test_slug_match(self) -> None:
        local = (book(1, "Dune", hardcover_id="dune"), book(2, "Other"))
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", slug="dune"), None)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "hardcover_id")

    def test_numeric_match_case_insensitive(self) -> None:
        local = (book(1, "Dune", hardcover_id="12345"),)
        resolver = MatchResolver(local)
        result = resolver._resolve(12345, source(12345, "Dune"), None)
        self.assertEqual(result.book.id, 1)

    def test_ambiguous_identity_unresolved(self) -> None:
        local = (book(1, "Dune A", hardcover_id="dune"), book(2, "Dune B", hardcover_id="dune"))
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", slug="dune"), None)
        self.assertIsNone(result.book)
        self.assertEqual(len(result.candidates), 2)


class IsbnMatchTests(unittest.TestCase):
    def test_isbn13_exact(self) -> None:
        local = (book(1, "Dune", isbn13="9780441013593"),)
        resolver = MatchResolver(local)
        edition_ = Edition(id=None, asin=None, isbn_10=None, isbn_13="978-0-441-01359-3", reading_format_id=1, mappings=())
        result = resolver._resolve(10, source(10, "Dune"), edition_)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "isbn")

    def test_isbn10_converted(self) -> None:
        local = (book(1, "Dune", isbn13="9780441013593"),)
        resolver = MatchResolver(local)
        edition_ = Edition(id=None, asin=None, isbn_10="044101359", isbn_13=None, reading_format_id=1, mappings=())
        result = resolver._resolve(10, source(10, "Dune"), edition_)
        self.assertEqual(result.book.id, 1)

    def test_duplicate_isbn_unresolved(self) -> None:
        local = (book(1, "Dune A", isbn13="9780441013593"), book(2, "Dune B", isbn13="9780441013593"))
        resolver = MatchResolver(local)
        edition_ = Edition(id=None, asin=None, isbn_10=None, isbn_13="9780441013593", reading_format_id=1, mappings=())
        result = resolver._resolve(10, source(10, "Dune"), edition_)
        self.assertIsNone(result.book)
        self.assertEqual(len(result.candidates), 2)


class TitleAuthorTests(unittest.TestCase):
    def test_title_with_author(self) -> None:
        local = (book(1, "Dune", ("Frank Herbert",)), book(2, "Dune", ("Brian Herbert",)))
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", ("Frank Herbert",)), None)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "title_author")

    def test_title_without_author_unique(self) -> None:
        local = (book(1, "Dune", ("Frank Herbert",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune"), None)
        self.assertEqual(result.book.id, 1)

    def test_title_without_author_ambiguous(self) -> None:
        local = (book(1, "Dune", ("Frank Herbert",)), book(2, "Dune", ("Someone Else",)))
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune"), None)
        self.assertIsNone(result.book)
        self.assertEqual(len(result.candidates), 2)

    def test_no_title_match(self) -> None:
        local = (book(1, "Other", ("Someone",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", ("Frank Herbert",)), None)
        self.assertIsNone(result.book)

    def test_fuzzy_unique_with_author(self) -> None:
        local = (book(1, "Dune (Anniversary Deluxe Edition)", ("Frank Herbert",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", ("Frank Herbert",)), None)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "fuzzy")

    def test_fuzzy_ambiguous(self) -> None:
        # With the boundary guard, "Dune Memoir" is rejected (plain suffix),
        # leaving only "Dune (Anniversary)" (parenthetical delimiter accepted).
        local = (
            book(1, "Dune (Anniversary)", ("Frank Herbert",)),
            book(2, "Dune Memoir", ("Frank Herbert",)),
        )
        resolver = MatchResolver(local)
        result = resolver._resolve(10, source(10, "Dune", ("Frank Herbert",)), None)
        # Now matches book 1 because "Dune Memoir" is rejected by the boundary guard.
        self.assertEqual(result.book.id, 1)


class PrecedenceTests(unittest.TestCase):
    def test_hardcover_identity_beats_isbn(self) -> None:
        local = (
            book(1, "Dune", hardcover_id="dune-slug"),
            book(2, "Dune", isbn13="9780441013593"),
        )
        resolver = MatchResolver(local)
        edition_ = Edition(id=None, asin=None, isbn_10=None, isbn_13="9780441013593", reading_format_id=1, mappings=())
        result = resolver._resolve(10, source(10, "Dune", slug="dune-slug"), edition_)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "hardcover_id")

    def test_isbn_beats_title(self) -> None:
        local = (
            book(1, "Dune", ("Frank Herbert",)),
            book(2, "Dune", isbn13="9780441013593"),
        )
        resolver = MatchResolver(local)
        edition_ = Edition(id=None, asin=None, isbn_10=None, isbn_13="9780441013593", reading_format_id=1, mappings=())
        result = resolver._resolve(10, source(10, "Dune", ("Frank Herbert",)), edition_)
        self.assertEqual(result.book.id, 2)
        self.assertEqual(result.method, "isbn")


if __name__ == "__main__":
    unittest.main()


class AsinFanoutTests(unittest.TestCase):
    """ASIN detail lookups must be bounded to title-narrowed candidates."""

    def test_asin_lookup_bounded_to_title_candidates(self) -> None:
        # Build a large local catalog where only one book has a matching title.
        local = tuple(
            book(i, f"Book {i}", (f"Author {i}",)) for i in range(1, 50)
        )
        # Add the target book with a matching title and an ASIN in its detail.
        target = book(100, "Dune", ("Frank Herbert",))
        local = local + (target,)

        detail_calls: list[int] = []

        def detail_lookup(book_id: int) -> dict | None:
            detail_calls.append(book_id)
            if book_id == 100:
                return {"providerIds": {"audible": "B08G9PHZ31"}}
            return {"providerIds": {}}

        resolver = MatchResolver(local, detail_lookup=detail_lookup)
        source_book_with_asin = SourceBook(
            id=200,
            slug=None,
            title="Dune",
            authors=("Frank Herbert",),
            editions=(Edition(id=None, asin="B08G9PHZ31", isbn_10=None, isbn_13=None, reading_format_id=3, mappings=()),),
            editions_capped=False,
        )
        result = resolver._resolve(200, source_book_with_asin, None)

        # The match should succeed via ASIN.
        self.assertEqual(result.book.id, 100)
        self.assertEqual(result.method, "asin")

        # Detail lookups must be bounded: only title-narrowed candidates, not all 50 books.
        # The title "Dune" exactly matches book 100, so only book 100 should be looked up.
        self.assertEqual(detail_calls, [100])

    def test_asin_no_title_candidates_zero_lookups(self) -> None:
        # A source edition with an ASIN but no title match must not fetch any detail.
        local = tuple(book(i, f"Unrelated Title {i}", (f"Author {i}",)) for i in range(1, 20))

        detail_calls: list[int] = []

        def detail_lookup(book_id: int) -> dict | None:
            detail_calls.append(book_id)
            return {"providerIds": {}}

        resolver = MatchResolver(local, detail_lookup=detail_lookup)
        source_book_with_asin = SourceBook(
            id=300,
            slug=None,
            title="Completely Different Title",
            authors=("Someone",),
            editions=(Edition(id=None, asin="B000TESTASIN", isbn_10=None, isbn_13=None, reading_format_id=3, mappings=()),),
            editions_capped=False,
        )
        result = resolver._resolve(300, source_book_with_asin, None)

        # No match, and zero detail lookups because no title candidates exist.
        self.assertIsNone(result.book)
        self.assertEqual(detail_calls, [])

    def test_asin_short_title_no_fanout(self) -> None:
        # A short title like "The" must not cause ASIN fanout.
        local = tuple(book(i, f"The Book {i}", (f"Author {i}",)) for i in range(1, 30))

        detail_calls: list[int] = []

        def detail_lookup(book_id: int) -> dict | None:
            detail_calls.append(book_id)
            return {"providerIds": {}}

        resolver = MatchResolver(local, detail_lookup=detail_lookup)
        source_book_short = SourceBook(
            id=400,
            slug=None,
            title="The",
            authors=("Author 1",),
            editions=(Edition(id=None, asin="B000SHORT", isbn_10=None, isbn_13=None, reading_format_id=3, mappings=()),),
            editions_capped=False,
        )
        result = resolver._resolve(400, source_book_short, None)

        # No match (short title rejected), and zero detail lookups.
        self.assertIsNone(result.book)
        self.assertEqual(detail_calls, [])
