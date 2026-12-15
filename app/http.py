"""HTTP client with retries, backoff, and secret redaction.

Every request goes through :meth:`HttpClient.request`. The client caps retries,
honors ``Retry-After``, and keeps tokens out of logs and exception messages.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_RETRY_AFTER_HEADER = "retry-after"
_MAX_BACKOFF_SECONDS = 60.0


class HttpError(RuntimeError):
    """A non-retryable HTTP failure or a retry budget exhaustion."""

    def __init__(self, status: int, message: str, body: str = "", url: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body
        self.url = url


class AuthError(HttpError):
    """Authentication or authorization failed (401/403)."""


class HttpTimeout(HttpError):
    """The request timed out."""


def redact_secrets(text: str, secrets: list[str]) -> str:
    """Replace every secret occurrence with ``***``.

    Also masks common credential shapes that may appear in URLs or messages.
    """
    result = text
    for secret in secrets:
        if secret and secret in result:
            result = result.replace(secret, "***")
    result = re.sub(r"(?i)(authorization\s*:\s*)bearer\s+\S+", r"\1bearer ***", result)
    result = re.sub(r"(?i)(token|api[_-]?key)=([^&\s]+)", r"\1=***", result)
    return result


def parse_retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header value (seconds) when present."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: str

    def json(self) -> Any:
        return json.loads(self.body) if self.body else None


@dataclass
class HttpClient:
    """Standard-library HTTP client with bounded retries and redaction."""

    secrets: list[str] = field(default_factory=list)
    max_retries: int = 4
    timeout_seconds: float = 30.0
    request_delay_ms: int = 0
    sleep: Any = time.sleep
    rng: random.Random = field(default_factory=random.Random)

    def __post_init__(self) -> None:
        if self.rng is None:
            self.rng = random.Random()

    def _delay_seconds(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, _MAX_BACKOFF_SECONDS)
        base = 0.5 * (2**attempt)
        jittered = base * (0.5 + self.rng.random())
        return min(jittered, _MAX_BACKOFF_SECONDS)

    def _register_secret(self, extra: str | None) -> None:
        if extra and extra not in self.secrets:
            self.secrets.append(extra)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Response:
        """Perform one HTTP request with retries for transient failures.

        Raises :class:`HttpError` subclasses after exhausting the retry budget.
        """
        if params:
            query = urlencode(params)
            url = f"{url}?{query}" if "?" not in url else f"{url}&{query}"

        body = None
        request_headers = {"Accept": "application/json"}
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if headers:
            request_headers.update(headers)

        attempt = 0
        last_error: HttpError | None = None
        while True:
            if self.request_delay_ms > 0 and attempt > 0:
                self.sleep(self.request_delay_ms / 1000.0)
            request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                    resp_headers = {k.lower(): v for k, v in response.headers.items()}
                    return Response(response.status, resp_headers, raw)
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
                last_error = self._classify_http_error(exc.code, url, raw, resp_headers)
                if isinstance(last_error, (AuthError, HttpTimeout)):
                    raise last_error from None
                if exc.code not in _RETRYABLE_STATUS or attempt >= self.max_retries:
                    raise last_error from None
                delay = self._delay_seconds(attempt, parse_retry_after(resp_headers.get(_RETRY_AFTER_HEADER)))
                logger.warning(
                    "HTTP %s %s returned %s; retrying in %.1fs (attempt %s/%s)",
                    method,
                    redact_secrets(url, self.secrets),
                    exc.code,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                self.sleep(delay)
                attempt += 1
            except urllib.error.URLError as exc:
                last_error = HttpTimeout(0, f"request to {url} failed: {exc.reason}", url=url)
                if attempt >= self.max_retries:
                    raise last_error from None
                delay = self._delay_seconds(attempt, None)
                logger.warning(
                    "HTTP %s %s failed: %s; retrying in %.1fs (attempt %s/%s)",
                    method,
                    redact_secrets(url, self.secrets),
                    exc.reason,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                self.sleep(delay)
                attempt += 1
            except (TimeoutError, OSError) as exc:
                last_error = HttpTimeout(0, f"request to {url} failed: {exc}", url=url)
                if attempt >= self.max_retries:
                    raise last_error from None
                delay = self._delay_seconds(attempt, None)
                logger.warning(
                    "HTTP %s %s failed: %s; retrying in %.1fs (attempt %s/%s)",
                    method,
                    redact_secrets(url, self.secrets),
                    exc,
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
                self.sleep(delay)
                attempt += 1

    def _classify_http_error(self, status: int, url: str, raw: str, headers: dict[str, str]) -> HttpError:
        message = redact_secrets(raw[:200], self.secrets)
        if status in (401, 403):
            return AuthError(status, f"authentication failed for {url}: {status} {message}", raw, url)
        return HttpError(status, f"HTTP {status} for {url}: {message}", raw, url)
