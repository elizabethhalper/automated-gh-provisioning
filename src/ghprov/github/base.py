"""Interfaces the rest of the code depends on, so it never touches githubkit."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from ghprov.models import ActualState, Invitation, Role


class OrgReader(Protocol):
    def fetch_actual(
        self, orgs: Iterable[str], managed_teams: Mapping[str, Iterable[str]] | None = None
    ) -> ActualState:
        """Read each org. `managed_teams` maps org to the team slugs whose members to load."""
        ...


class OrgWriter(Protocol):
    def invite(
        self, org: str, *, email: str, role: Role, team_ids: Sequence[int] = ()
    ) -> Invitation: ...

    def set_role(self, org: str, login: str, role: Role) -> None: ...

    def add_to_team(self, org: str, team_slug: str, login: str) -> None: ...
