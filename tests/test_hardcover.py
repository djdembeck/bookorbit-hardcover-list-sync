"""Hardcover client pagination and validation tests (no live API)."""

import json
import unittest
from unittest import mock

from app.hardcover import HardcoverClient, HardcoverError
from app.http import HttpClient


def graphql_response(data: dict) -> mock.MagicMock:
    response = mock.MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.headers.items.return_value = []
    response.read.return_value = json.dumps({"data": data}).encode("utf-8")
    return response


def list_books_page(ids: list[int], list_id: int = 7) -> dict:
    return {
        "list_books": [
            {
                "id": row_id,
                "book_id": row_id,
                "list_id": list_id,
                "position": row_id,
                "date_added": "2026-01-01T00:00:00Z",
                "edition": None,
                "book": {
                    "id": row_id,
                    "slug": f"book-{row_id}",
                    "title": f"Book {row_id}",
                    "contributions": [],
                    "editions": [],
                },
            }
            for row_id in ids
        ]
    }


class PaginationTests(unittest.TestCase):
    def run_with_responses(self, responses: list[dict], method, *args):
        """Run a client method against a fixed sequence of GraphQL responses."""
        client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
        remaining = list(responses)
        calls: list[dict] = []

        def side_effect(request, timeout=None):
            payload = json.loads(request.data.decode("utf-8"))
            calls.append(payload)
            if not remaining:
                raise AssertionError("unexpected extra request")
            return graphql_response(remaining.pop(0))

        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            hardcover = HardcoverClient(client, "t")
            result = method(hardcover, *args)
        return result, calls

    def test_keyset_pagination_advances(self) -> None:
        page1 = list_books_page([1, 2])
        page2 = list_books_page([3, 4])
        empty = {"list_books": []}
        rows, calls = self.run_with_responses([page1, page2, empty], HardcoverClient.get_list_rows, 7)
        self.assertEqual([row.id for row in rows], [1, 2, 3, 4])
        self.assertEqual(calls[0]["variables"], {"list": 7, "after": 0})
        self.assertEqual(calls[1]["variables"], {"list": 7, "after": 2})
        self.assertEqual(calls[2]["variables"], {"list": 7, "after": 4})

    def test_wrong_list_id_rejected(self) -> None:
        bad = list_books_page([1], list_id=99)
        with self.assertRaises(HardcoverError):
            self.run_with_responses([bad], HardcoverClient.get_list_rows, 7)

    def test_want_to_read_rows_status_validated(self) -> None:
        bad = {
            "user_books": [
                {
                    "id": 5,
                    "book_id": 5,
                    "status_id": 2,  # wrong: not want-to-read
                    "date_added": "2026-01-01T00:00:00Z",
                    "edition": None,
                    "book": {"id": 5, "slug": "b", "title": "B", "contributions": []},
                }
            ]
        }
        with self.assertRaises(HardcoverError):
            self.run_with_responses([bad], HardcoverClient.get_want_to_read_rows, 42)

    def test_graphql_errors_raise(self) -> None:
        client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.headers.items.return_value = []
        response.read.return_value = json.dumps({"errors": [{"message": "boom"}]}).encode("utf-8")
        with mock.patch("urllib.request.urlopen", return_value=response):
            hardcover = HardcoverClient(client, "t")
            with self.assertRaises(HardcoverError):
                hardcover.get_user_id()

    def test_me_query(self) -> None:
        response = graphql_response({"me": {"id": 42}})
        with mock.patch("urllib.request.urlopen", return_value=response):
            client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
            hardcover = HardcoverClient(client, "t")
            self.assertEqual(hardcover.get_user_id(), 42)


if __name__ == "__main__":
    unittest.main()


class MeShapeTests(unittest.TestCase):
    """The live Hardcover API returns me as a list; handle both shapes."""

    def test_me_list_form(self) -> None:
        # Live shape observed: {"me": [{"id": 12345}]}
        response = graphql_response({"me": [{"id": 12345}]})
        with mock.patch("urllib.request.urlopen", return_value=response):
            client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
            hardcover = HardcoverClient(client, "t")
            self.assertEqual(hardcover.get_user_id(), 12345)

    def test_me_dict_form_still_works(self) -> None:
        # Older or alternate shape: {"me": {"id": 42}}
        response = graphql_response({"me": {"id": 42}})
        with mock.patch("urllib.request.urlopen", return_value=response):
            client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
            hardcover = HardcoverClient(client, "t")
            self.assertEqual(hardcover.get_user_id(), 42)

    def test_me_empty_list_raises(self) -> None:
        response = graphql_response({"me": []})
        with mock.patch("urllib.request.urlopen", return_value=response):
            client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
            hardcover = HardcoverClient(client, "t")
            with self.assertRaises(HardcoverError):
                hardcover.get_user_id()

    def test_me_missing_id_raises(self) -> None:
        response = graphql_response({"me": [{"no_id": 1}]})
        with mock.patch("urllib.request.urlopen", return_value=response):
            client = HttpClient(max_retries=0, sleep=lambda _s: None, secrets=["t"])
            hardcover = HardcoverClient(client, "t")
            with self.assertRaises(HardcoverError):
                hardcover.get_user_id()
