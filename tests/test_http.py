"""HTTP client retry, backoff, and redaction tests."""

import json
import unittest
import urllib.error
from unittest import mock

from app.http import AuthError, HttpClient, HttpError, HttpTimeout, parse_retry_after, redact_secrets


def http_error(status: int, headers: dict[str, str] | None = None, body: str = "") -> urllib.error.HTTPError:
    import io

    fp = io.BytesIO(body.encode("utf-8")) if body else io.BytesIO(b"")
    error = urllib.error.HTTPError(
        f"https://example.test/{status}",
        status,
        f"HTTP {status}",
        {},  # type: ignore[arg-type]
        fp,
    )
    error.headers = headers or {}
    return error


class RetryTests(unittest.TestCase):
    def test_success_first_try(self) -> None:
        client = HttpClient(max_retries=2, sleep=lambda _s: None)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.headers.items.return_value = []
        response.read.return_value = b'{"ok": true}'
        with mock.patch("urllib.request.urlopen", return_value=response):
            result = client.request("GET", "https://example.test/x")
        self.assertEqual(result.status, 200)
        self.assertEqual(result.json(), {"ok": True})

    def test_retries_429_then_succeeds(self) -> None:
        client = HttpClient(max_retries=3, sleep=lambda _s: None)
        responses = [http_error(429), mock.MagicMock()]
        success = responses[1]
        success.__enter__.return_value = success
        success.status = 200
        success.headers.items.return_value = []
        success.read.return_value = b"{}"
        with mock.patch("urllib.request.urlopen", side_effect=responses):
            result = client.request("GET", "https://example.test/x")
        self.assertEqual(result.status, 200)

    def test_retry_after_header_is_honored(self) -> None:
        delays: list[float] = []
        client = HttpClient(max_retries=2, sleep=delays.append)
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=[http_error(503, {"Retry-After": "7"}), http_error(503), http_error(503)],
        ):
            with self.assertRaises(HttpError):
                client.request("GET", "https://example.test/x")
        self.assertEqual(delays[0], 7.0)

    def test_retry_budget_exhausted(self) -> None:
        client = HttpClient(max_retries=1, sleep=lambda _s: None)
        with mock.patch("urllib.request.urlopen", side_effect=[http_error(500), http_error(500)]):
            with self.assertRaises(HttpError):
                client.request("GET", "https://example.test/x")

    def test_non_retryable_status_not_retried(self) -> None:
        calls = []

        def side_effect(*args, **kwargs):
            calls.append(args)
            raise http_error(400)

        client = HttpClient(max_retries=3, sleep=lambda _s: None)
        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            with self.assertRaises(HttpError):
                client.request("GET", "https://example.test/x")
        self.assertEqual(len(calls), 1)

    def test_auth_error_not_retried(self) -> None:
        calls = []

        def side_effect(*args, **kwargs):
            calls.append(args)
            raise http_error(401)

        client = HttpClient(max_retries=3, sleep=lambda _s: None)
        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            with self.assertRaises(AuthError):
                client.request("GET", "https://example.test/x")
        self.assertEqual(len(calls), 1)

    def test_timeout_retried_then_raises(self) -> None:
        client = HttpClient(max_retries=1, sleep=lambda _s: None)
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("slow")):
            with self.assertRaises(HttpTimeout):
                client.request("GET", "https://example.test/x")

    def test_json_body_sent(self) -> None:
        client = HttpClient(max_retries=0, sleep=lambda _s: None)
        captured = {}

        def side_effect(request, timeout=None):
            captured["data"] = request.data
            captured["method"] = request.get_method()
            response = mock.MagicMock()
            response.__enter__.return_value = response
            response.status = 200
            response.headers.items.return_value = []
            response.read.return_value = b"{}"
            return response

        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            client.request("POST", "https://example.test/x", json_body={"a": 1})
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(json.loads(captured["data"]), {"a": 1})


class ParseRetryAfterTests(unittest.TestCase):
    def test_seconds(self) -> None:
        self.assertEqual(parse_retry_after("12"), 12.0)

    def test_negative_clamped(self) -> None:
        self.assertEqual(parse_retry_after("-3"), 0.0)

    def test_invalid(self) -> None:
        self.assertIsNone(parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT"))
        self.assertIsNone(parse_retry_after(None))


class RedactTests(unittest.TestCase):
    def test_secret_replaced(self) -> None:
        text = "token abc123 and key=xyz789"
        result = redact_secrets(text, ["abc123"])
        self.assertNotIn("abc123", result)
        self.assertIn("***", result)

    def test_bearer_masked(self) -> None:
        result = redact_secrets("Authorization: Bearer supersecret", [])
        self.assertNotIn("supersecret", result)


if __name__ == "__main__":
    unittest.main()
