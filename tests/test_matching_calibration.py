"""Calibration tests for fuzzy title matching from live read-only analysis.

These tests verify that the containment/subtitle fallback handles real-world
title variants without introducing false positives.
"""

import unittest

from app.bookorbit import LocalBook
from app.hardcover import SourceBook
from app.matching import MatchResolver


def book(book_id: int, title: str, subtitle: str | None = None, authors: tuple[str, ...] = ()) -> LocalBook:
    return LocalBook(
        id=book_id,
        title=title,
        isbn13=None,
        hardcover_id=None,
        hardcover_edition_id=None,
        read_status=None,
        library_id=1,
        subtitle=subtitle,
        authors=authors,
    )


def source(book_id: int, title: str, authors: tuple[str, ...] = ()) -> SourceBook:
    return SourceBook(id=book_id, slug=None, title=title, authors=authors, editions=(), editions_capped=False)


class SubtitleContainmentTests(unittest.TestCase):
    """Source title is contained in the target's subtitle."""

    def test_source_in_subtitle(self) -> None:
        local = (book(1, "Main Title", "The Subtitle Contains Source Here", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Subtitle Contains"), None)
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "fuzzy")

    def test_source_in_title_with_subtitle(self) -> None:
        # Calibration: "Series Opening" -> "Series Opening: An Unconventional Romance..."
        local = (book(1, "Series Opening", "A Deluxe Edition (Collector's Book One)", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Series Opening", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_source_in_title_with_colon(self) -> None:
        # Calibration: "City Mage" -> "City Mage: A Slice-of-Life Adventure"
        local = (book(1, "City Mage", "A Slice-of-Life Adventure", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "City Mage", ("Author",)), None)
        self.assertEqual(result.book.id, 1)


class TruncatedTitleTests(unittest.TestCase):
    """Source title contains the target's full title."""

    def test_target_in_source(self) -> None:
        # Calibration: "Star Pups 1: An Urban Fantasy Story" -> "Star Pups 1"
        local = (book(1, "Star Pups 1", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Star Pups 1: An Urban Fantasy Story", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_series_prefix_in_source(self) -> None:
        # Calibration: "Mind Awakening" -> "The Stone Saga, Book 1: Mind Awakening"
        local = (book(1, "The Stone Saga, Book 1", "Mind Awakening", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Mind Awakening", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_source_with_subtitle_to_short_target(self) -> None:
        # Calibration: "Falcon's Pardon: A Space Opera Adventure" -> "Falcon's Pardon"
        local = (book(1, "Falcon's Pardon", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Falcon's Pardon: A Space Opera Adventure", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_book_number_in_source(self) -> None:
        # Calibration: "Convention Days: Book 1" -> "Convention Days"
        local = (book(1, "Convention Days", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Convention Days: Book 1", ("Author",)), None)
        self.assertEqual(result.book.id, 1)


class UniquenessTests(unittest.TestCase):
    """Fuzzy matching requires uniqueness."""

    def test_ambiguous_containment_rejected(self) -> None:
        local = (
            book(1, "Dune", None, ("Author A",)),
            book(2, "Dune Messiah", None, ("Author A",)),
        )
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Dune", ("Author A",)), None)
        # Exact match wins, so this should match book 1 directly.
        self.assertEqual(result.book.id, 1)
        self.assertEqual(result.method, "title_author")

    def test_author_check_filters_candidates(self) -> None:
        local = (
            book(1, "Dune", None, ("Frank Herbert",)),
            book(2, "Dune Encyclopedia", None, ("Unknown",)),
        )
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Dune Encyclopedia", ("Frank Herbert",)), None)
        # "Dune Encyclopedia" exactly matches book 2's title, but author check rejects it.
        # Fuzzy fallback would find "Dune" but the tightened boundary guard rejects it
        # because "Encyclopedia" is a plain suffix without a delimiter.
        # "Dune" and "Dune Encyclopedia" are different books and should not match.
        self.assertIsNone(result.book)

    def test_no_author_source_requires_unique(self) -> None:
        local = (
            book(1, "Dune", None, ("Author A",)),
            book(2, "Dune Messiah", None, ("Author B",)),
        )
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Dune"), None)
        # "Dune" exactly matches book 1's title. With no author on source,
        # exact title match is accepted when unique.
        self.assertEqual(result.book.id, 1)


class NoFalsePositivesTests(unittest.TestCase):
    """Fuzzy matching must not create wrong matches."""

    def test_unrelated_titles_not_matched(self) -> None:
        local = (book(1, "The Hobbit", None, ("Tolkien",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Dune", ("Herbert",)), None)
        self.assertIsNone(result.book)

    def test_single_word_not_overly_aggressive(self) -> None:
        local = (
            book(1, "The Hobbit", None, ("Tolkien",)),
            book(2, "Dune", None, ("Herbert",)),
        )
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "The", ("Tolkien",)), None)
        # "The" is too short (below the minimum meaningful-title length) and
        # is a stopword. The fuzzy fallback must not match it against a broad
        # title, even when the author matches.
        self.assertIsNone(result.book)
        self.assertIn("too short", result.reason)


if __name__ == "__main__":
    unittest.main()


class BoundaryGuardTests(unittest.TestCase):
    """Fuzzy matching must reject plain suffixes without delimiters."""

    def test_reject_plain_numeric_suffix(self) -> None:
        # "Clean Sweep Service" must not match "Clean Sweep Service 2"
        local = (book(1325, "Clean Sweep Service 2", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(1, source(1, "Clean Sweep Service", ("Author",)), None)
        self.assertIsNone(result.book)
        self.assertIn("matched no local book", result.reason)

    def test_reject_plain_word_suffix(self) -> None:
        # "Dune" must not match "Dune Messiah" with the same author
        local = (book(1, "Dune Messiah", None, ("Frank Herbert",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Dune", ("Frank Herbert",)), None)
        self.assertIsNone(result.book)

    def test_accept_colon_delimiter_in_target(self) -> None:
        # "Series Opening" matches "Series Opening: An Unconventional Romance..."
        local = (book(1, "Series Opening", "A Deluxe Edition (Collector's Book One)", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Series Opening", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_accept_colon_delimiter_in_source(self) -> None:
        # "Star Pups 1: An Urban Fantasy Story" matches "Star Pups 1"
        local = (book(1, "Star Pups 1", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Star Pups 1: An Urban Fantasy Story", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_accept_colon_later_in_source_extra(self) -> None:
        # "Convention Days: Book 1" matches "Convention Days" (colon appears later in extra)
        local = (book(1, "Convention Days", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Convention Days: Book 1", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_accept_series_prefix_with_comma(self) -> None:
        # "Mind Awakening" matches "The Stone Saga, Book 1: Mind Awakening"
        local = (book(1, "The Stone Saga, Book 1", "Mind Awakening", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Mind Awakening", ("Author",)), None)
        self.assertEqual(result.book.id, 1)


class ReverseContainmentTighteningTests(unittest.TestCase):
    """Reverse containment must reject plain suffixes/prefixes without delimiters."""

    def test_reject_target_prefix_of_longer_source(self) -> None:
        # "Nightfall Begins" vs "Nightfall" with same author -> unresolved
        local = (book(1, "Nightfall", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Nightfall Begins", ("Author",)), None)
        self.assertIsNone(result.book)

    def test_reject_target_prefix_with_box_set_suffix(self) -> None:
        # "Field Notes Box Set #1-3" vs "Field Notes" with same author -> unresolved
        local = (book(1, "Field Notes", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Field Notes Box Set #1-3", ("Author",)), None)
        self.assertIsNone(result.book)

    def test_reject_source_suffix_of_longer_target(self) -> None:
        # "Spiral" vs "Catalyst Spiral" with same author -> unresolved
        local = (book(1, "Catalyst Spiral", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Spiral", ("Author",)), None)
        self.assertIsNone(result.book)

    def test_still_accept_colon_variants(self) -> None:
        # Colon-delimited variants should still be accepted
        local = (book(1, "Star Pups 1", None, ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Star Pups 1: An Urban Fantasy Story", ("Author",)), None)
        self.assertEqual(result.book.id, 1)

    def test_still_accept_comma_prefix(self) -> None:
        # Comma/colon prefixed variants should still be accepted
        local = (book(1, "Mind Awakening", "The Stone Saga, Book 1", ("Author",)),)
        resolver = MatchResolver(local)
        result = resolver._resolve(100, source(100, "Mind Awakening", ("Author",)), None)
        self.assertEqual(result.book.id, 1)
