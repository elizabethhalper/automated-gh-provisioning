"""Append-only record of every action apply attempted. One JSON object per line."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from ghprov.diff.actions import Action, AddToTeamAction, InviteAction, SetRoleAction

Result = Literal["ok", "skipped", "failed", "not_attempted"]


class AuditEntry(BaseModel):
    """What was done to whom. Contains emails and logins, and never any secret."""

    time: datetime
    org: str
    kind: str
    person_id: str  # the Entra object ID
    target: str
    result: Result
    detail: str | None = None


def describe_target(action: Action) -> str:
    if isinstance(action, InviteAction):
        return action.email
    if isinstance(action, SetRoleAction):
        return action.login
    if isinstance(action, AddToTeamAction):
        return f"{action.login} -> {action.team_slug}"
    raise AssertionError(f"unknown action {action!r}")  # pragma: no cover


class AuditLog:
    """Keeps entries in memory and, if given a path, appends each one to the file immediately.

    Each entry is written as it happens, so a crash mid-run still leaves a record of what was
    done.
    """

    def __init__(
        self, path: Path | None = None, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._path = path
        self._clock = clock or (lambda: datetime.now(UTC))
        self.entries: list[AuditEntry] = []

    def record(self, action: Action, result: Result, detail: str | None = None) -> AuditEntry:
        entry = AuditEntry(
            time=self._clock(),
            org=action.org,
            kind=action.kind,
            person_id=action.person_id,
            target=describe_target(action),
            result=result,
            detail=detail,
        )
        self.entries.append(entry)
        if self._path is not None:
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(entry.model_dump_json() + "\n")
        return entry
