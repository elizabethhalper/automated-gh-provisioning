"""Minimal Microsoft Graph client: bearer auth, paging and throttling retries."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from ghprov.errors import GhprovError

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
_RETRY_STATUSES = frozenset({429, 503, 504})


class GraphError(GhprovError):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class GraphAuthError(GraphError):
    """401/403: bad credentials or missing application permissions."""


class GraphReader(Protocol):
    def get_paged(
        self, path: str, params: dict[str, str] | None = None
    ) -> Iterator[dict[str, Any]]: ...


class GraphClient:
    def __init__(
        self,
        token_provider: Callable[[], str],
        *,
        base_url: str = GRAPH_BASE_URL,
        client: httpx.Client | None = None,
        max_retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token_provider = token_provider
        self._base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=30.0)
        self._max_retries = max_retries
        self._sleep = sleep

    def get_paged(
        self, path: str, params: dict[str, str] | None = None
    ) -> Iterator[dict[str, Any]]:
        """Yield every item from a collection, following @odata.nextLink."""
        url: str | None = f"{self._base_url}{path}"
        query = params
        while url is not None:
            body = self._get(url, query)
            yield from body.get("value", [])
            url = body.get("@odata.nextLink")
            query = None  # nextLink already carries the query string
            if url is not None and urlsplit(url).netloc != urlsplit(self._base_url).netloc:
                # Never send our bearer token to a host we didn't configure.
                raise GraphError(f"Refusing to follow nextLink to a different host: {url}")

    def _get(self, url: str, params: dict[str, str] | None) -> dict[str, Any]:
        target = f"GET {httpx.URL(url).copy_with(query=None)}"
        for attempt in range(self._max_retries + 1):
            headers = {"Authorization": f"Bearer {self._token_provider()}"}
            try:
                response = self._client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise GraphError(
                        f"{target} failed after {attempt} retries: {type(exc).__name__}: {exc}"
                    ) from exc
                self._sleep(self._backoff(attempt))
                continue

            if response.status_code in _RETRY_STATUSES and attempt < self._max_retries:
                self._sleep(self._retry_delay(response, attempt))
                continue
            if response.status_code >= 400:
                raise self._error_from(response, target, attempt)
            try:
                result = response.json()
            except ValueError as exc:
                raise GraphError(
                    f"{target} returned status {response.status_code} but the body is not valid "
                    f"JSON: {response.text[:200]!r}",
                    status=response.status_code,
                ) from exc
            if not isinstance(result, dict):
                raise GraphError(
                    f"{target} returned JSON that is not an object ({type(result).__name__}).",
                    status=response.status_code,
                )
            return result
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _backoff(attempt: int) -> float:
        return float(min(2**attempt, 30))

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None and retry_after.isdigit():
            return float(retry_after)
        return self._backoff(attempt)

    @staticmethod
    def _error_from(response: httpx.Response, target: str, retries: int) -> GraphError:
        code: str | None = None
        message = response.text
        try:
            error = response.json().get("error", {})
            code = error.get("code")
            message = error.get("message", message)
        except (ValueError, AttributeError):
            pass
        text = f"{target} returned {response.status_code} ({code}): {message}"
        if response.status_code in _RETRY_STATUSES:
            text += f" (gave up after {retries} retries)"
        if response.status_code in (401, 403):
            return GraphAuthError(
                f"{text}. Check the app registration's application permissions "
                "(GroupMember.Read.All, User.Read.All) and that admin consent was granted.",
                status=response.status_code,
                code=code,
            )
        return GraphError(text, status=response.status_code, code=code)
