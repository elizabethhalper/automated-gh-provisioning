"""Exceptions shared by every layer, so the CLI can handle them in one place."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import ClassVar, Self


class GhprovError(Exception):
    """Base for every expected failure. Anything else is a bug and keeps its traceback.

    Context is added as the error travels up (outermost first), so a low-level failure can say
    which group, org or action it happened in without rebuilding the exception.
    """

    exit_code: ClassVar[int] = 2

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
        self.context: list[str] = []

    def add_context(self, text: str) -> Self:
        self.context.insert(0, text)
        return self

    def __str__(self) -> str:
        return ": ".join([*self.context, self.message])


class ConfigError(GhprovError):
    """Missing or invalid configuration."""


@contextmanager
def error_context(text: str) -> Iterator[None]:
    """Prefix any GhprovError raised inside the block with `text`."""
    try:
        yield
    except GhprovError as exc:
        exc.add_context(text)
        raise
