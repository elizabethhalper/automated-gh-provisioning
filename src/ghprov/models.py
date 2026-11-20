"""Provider-neutral models shared by the identity source and the diff logic."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Role(StrEnum):
    MEMBER = "member"
    ADMIN = "admin"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class Person(BaseModel):
    """An identity from the source of truth. `id` is the Entra object ID."""

    model_config = ConfigDict(frozen=True)

    id: str
    email: str | None
    user_principal_name: str
    display_name: str | None = None
    account_enabled: bool = True
    is_guest: bool = False


class Problem(BaseModel):
    """Something the operator should know about. ERROR problems exclude their org."""

    model_config = ConfigDict(frozen=True)

    severity: Severity
    code: str
    message: str
    org: str | None = None
    group: str | None = None


class DesiredOrg(BaseModel):
    """Desired state for one organization.

    `roles` holds every person who should be an org member (admins are also members).
    `teams` maps team slug to person IDs; team members are expected to also be in `roles`.
    """

    roles: dict[str, Role] = Field(default_factory=dict)
    teams: dict[str, frozenset[str]] = Field(default_factory=dict)


class DesiredState(BaseModel):
    """What Entra says GitHub should look like.

    Contract: an org absent from `orgs` is NOT managed in this run. The diff must never
    treat a missing org as "remove everyone". Disabled accounts appear in `people` but
    never in `roles` or `teams`, so they are naturally diffed out.
    """

    people: dict[str, Person] = Field(default_factory=dict)
    orgs: dict[str, DesiredOrg] = Field(default_factory=dict)
    problems: list[Problem] = Field(default_factory=list)
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
