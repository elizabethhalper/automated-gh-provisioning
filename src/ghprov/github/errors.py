"""GitHub errors, and the one place githubkit's exceptions are translated into ours."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from githubkit.exception import (
    AuthCredentialError,
    AuthExpiredError,
    GitHubException,
    GraphQLFailed,
    RateLimitExceeded,
    RequestError,
    RequestFailed,
    RequestTimeout,
)
from pydantic import ValidationError

from ghprov.errors import GhprovError


class GitHubError(GhprovError):
    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GitHubAuthError(GitHubError):
    """401/403: the app lacks a permission, is blocked, or its credentials are wrong."""


class GitHubNotFoundError(GitHubError):
    """404. GitHub also returns this when the app lacks permission to see the resource."""


class GitHubValidationError(GitHubError):
    """422: GitHub rejected the request. `details` has GitHub's own reasons."""

    def __init__(self, message: str, *, details: list[str], status: int | None = 422) -> None:
        super().__init__(message, status=status)
        self.details = details


class GitHubRateLimitError(GitHubError):
    def __init__(self, message: str, *, retry_after: float | None, status: int | None) -> None:
        super().__init__(message, status=status)
        self.retry_after = retry_after


class AppNotInstalledError(GitHubError):
    """The GitHub App has no installation on the org."""


class WriteDisabledError(GitHubError):
    """A write was attempted on a client created without `allow_writes=True`."""


_PERMISSION_HINT = (
    "Check that the GitHub App is installed on this org, is not blocked by it, and has the "
    "Organization 'Members' permission (read and write)."
)


@contextmanager
def github_errors(action: str, *, validation_hint: str | None = None) -> Iterator[None]:
    """Run a GitHub call, raising only GhprovError subclasses that start with `action`."""
    try:
        yield
    except GhprovError as exc:
        exc.add_context(action)
        raise
    except GitHubException as exc:
        raise _translate(exc, validation_hint).add_context(action) from exc
    except ValidationError as exc:
        raise GitHubError(
            f"GitHub returned data in an unexpected shape ({exc.error_count()} validation "
            f"errors, first: {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}). "
            "This usually means the API changed; try upgrading githubkit."
        ).add_context(action) from exc


def _translate(exc: GitHubException, validation_hint: str | None) -> GitHubError:
    if isinstance(exc, RateLimitExceeded):
        seconds = exc.retry_after.total_seconds()
        kind = type(exc).__name__.removesuffix("Exceeded")
        return GitHubRateLimitError(
            f"{_target(exc)} hit GitHub's {kind} (retries exhausted). Retry after {seconds:.0f}s.",
            retry_after=seconds,
            status=exc.response.status_code,
        )
    if isinstance(exc, RequestFailed):
        return _from_response(exc, validation_hint)
    if isinstance(exc, RequestTimeout):
        return GitHubError(f"{_target(exc)} timed out.")
    if isinstance(exc, RequestError):
        return GitHubError(f"Request failed: {type(exc.exc).__name__}: {exc.exc}")
    if isinstance(exc, GraphQLFailed):
        messages = "; ".join(str(e.message) for e in exc.response.errors or []) or "unknown error"
        return GitHubError(f"GraphQL query failed: {messages}")
    if isinstance(exc, AuthCredentialError | AuthExpiredError):
        return GitHubAuthError(f"GitHub credentials were rejected: {exc!r}. {_PERMISSION_HINT}")
    return GitHubError(f"GitHub client error: {exc!r}")


def _target(exc: RequestFailed | RequestTimeout) -> str:
    request = exc.request
    return f"{request.method} {request.url.path}"


def _from_response(exc: RequestFailed, validation_hint: str | None) -> GitHubError:
    status = exc.response.status_code
    message, details = _read_body(exc)
    text = f"{_target(exc)} returned {status}: {message}"
    if details:
        text += f" ({'; '.join(details)})"

    if status in (401, 403):
        return GitHubAuthError(f"{text}. {_PERMISSION_HINT}", status=status)
    if status == 404:
        return GitHubNotFoundError(
            f"{text}. GitHub also returns 404 when the app lacks permission for this resource.",
            status=status,
        )
    if status == 422:
        hint = f" {validation_hint}" if validation_hint else ""
        return GitHubValidationError(f"{text}.{hint}", details=details, status=status)
    return GitHubError(text, status=status)


def _read_body(exc: RequestFailed) -> tuple[str, list[str]]:
    try:
        body: Any = exc.response.json()
    except ValueError:
        return exc.response.text[:200] or "no response body", []
    if not isinstance(body, dict):
        return str(body)[:200], []
    details: list[str] = []
    for item in body.get("errors") or []:
        details.append(str(item.get("message", item)) if isinstance(item, dict) else str(item))
    return str(body.get("message", "no message")), details
