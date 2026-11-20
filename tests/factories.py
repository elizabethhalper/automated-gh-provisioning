"""Builders shared across tests. Plain functions: no fixtures, no mocking."""

from __future__ import annotations

from datetime import UTC, datetime

from ghprov.diff.actions import AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.models import (
    ActualOrg,
    ActualState,
    ActualTeam,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Person,
    Problem,
    Role,
    Severity,
)

ORG = "org-a"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def person(
    pid: str, *, email: str | None = "", upn: str | None = None, enabled: bool = True
) -> Person:
    """`email=""` means <pid>@corp.com; pass None for a person with no email."""
    return Person(
        id=pid,
        email=f"{pid}@corp.com" if email == "" else email,
        user_principal_name=upn or f"{pid}@corp.onmicrosoft.com",
        account_enabled=enabled,
    )


def people(*pids: str) -> dict[str, Person]:
    return {pid: person(pid) for pid in pids}


def desired(
    people: list[Person],
    roles: dict[str, Role],
    teams: dict[str, set[str]] | None = None,
    org: str = ORG,
) -> DesiredState:
    return DesiredState(
        people={p.id: p for p in people},
        orgs={
            org: DesiredOrg(
                roles=roles, teams={slug: frozenset(ids) for slug, ids in (teams or {}).items()}
            )
        },
    )


def actual(
    members: dict[str, Role] | None = None,
    identities: dict[str, MemberIdentity] | None = None,
    invitations: list[Invitation] | None = None,
    teams: dict[str, ActualTeam] | None = None,
    org: str = ORG,
) -> ActualState:
    return ActualState(
        orgs={
            org: ActualOrg(
                members=members or {},
                member_identities=identities or {},
                invitations=invitations or [],
                teams=teams or {},
            )
        }
    )


def team(team_id: int, slug: str, members: set[str] | None = None) -> ActualTeam:
    return ActualTeam(
        id=team_id, slug=slug, members=None if members is None else frozenset(members)
    )


def ident(name_id: str | None = None, **kwargs: object) -> MemberIdentity:
    return MemberIdentity(name_id=name_id, **kwargs)


def problem(severity: Severity, code: str, org: str | None = None) -> Problem:
    return Problem(severity=severity, code=code, message=f"{code} message", org=org)


def codes(plan: Plan, severity: Severity | None = None) -> list[str]:
    return [p.code for p in plan.problems if severity is None or p.severity == severity]


def message_of(plan: Plan, code: str) -> str:
    return next(p.message for p in plan.problems if p.code == code)


def invite(
    org: str,
    email: str,
    *,
    team_slugs: tuple[str, ...] = (),
    team_ids: tuple[int, ...] = (),
) -> InviteAction:
    return InviteAction(
        org=org,
        person_id=email.split("@")[0],
        email=email,
        role=Role.MEMBER,
        team_slugs=team_slugs,
        team_ids=team_ids,
        reason="not a member of the org",
    )


def add_to_team(org: str, login: str, slug: str = "platform") -> AddToTeamAction:
    return AddToTeamAction(org=org, person_id=login, login=login, team_slug=slug, reason="r")


def set_role(org: str, login: str) -> SetRoleAction:
    return SetRoleAction(
        org=org,
        person_id=login,
        login=login,
        role=Role.ADMIN,
        current_role=Role.MEMBER,
        reason="r",
    )
