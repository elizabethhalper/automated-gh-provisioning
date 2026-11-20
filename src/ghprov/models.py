"""Provider-neutral models shared by the identity source and the diff logic."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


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


def error(code: str, message: str, *, org: str | None = None, group: str | None = None) -> Problem:
    return Problem(severity=Severity.ERROR, code=code, message=message, org=org, group=group)


def warning(
    code: str, message: str, *, org: str | None = None, group: str | None = None
) -> Problem:
    return Problem(severity=Severity.WARNING, code=code, message=message, org=org, group=group)


def info(code: str, message: str, *, org: str | None = None, group: str | None = None) -> Problem:
    return Problem(severity=Severity.INFO, code=code, message=message, org=org, group=group)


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


class Invitation(BaseModel):
    """A pending or failed organization invitation. `login` is None for email invitations."""

    model_config = ConfigDict(frozen=True)

    id: int
    email: str | None = None
    login: str | None = None
    role: Role | None = None  # None for roles we don't manage, such as billing_manager
    created_at: datetime | None = None
    failed: bool = False
    failed_reason: str | None = None


class ActualTeam(BaseModel):
    """A GitHub team. `members` (lowercase logins) is None when we didn't load them."""

    model_config = ConfigDict(frozen=True)

    id: int
    slug: str
    members: frozenset[str] | None = None


class MemberIdentity(BaseModel):
    """A member's SAML identity as GitHub stores it. Values are normalized to lowercase.

    Which attribute equals the Entra user's email or UPN depends on how the IdP sends it, so the
    diff matches against `identifiers()` rather than one chosen field.
    """

    model_config = ConfigDict(frozen=True)

    name_id: str | None = None
    username: str | None = None
    emails: frozenset[str] = frozenset()

    @field_validator("name_id", "username")
    @classmethod
    def _normalize(cls, value: str | None) -> str | None:
        return (value.strip().lower() or None) if value else None

    @field_validator("emails")
    @classmethod
    def _normalize_emails(cls, value: frozenset[str]) -> frozenset[str]:
        return frozenset(email.strip().lower() for email in value if email.strip())

    def identifiers(self) -> frozenset[str]:
        found = {self.name_id, self.username, *self.emails}
        return frozenset(value for value in found if value)


class ActualOrg(BaseModel):
    """Current state of one organization. Logins are lowercase.

    `member_identities` holds the SAML identity per login. A member missing from it has no
    linked SAML identity and could not be matched to an Entra person.
    """

    members: dict[str, Role] = Field(default_factory=dict)
    member_identities: dict[str, MemberIdentity] = Field(default_factory=dict)
    invitations: list[Invitation] = Field(default_factory=list)
    teams: dict[str, ActualTeam] = Field(default_factory=dict)


class ActualState(BaseModel):
    """What GitHub looks like now.

    Contract: an org absent from `orgs` could not be read (see `problems`) and must not be
    planned for, mirroring DesiredState.
    """

    orgs: dict[str, ActualOrg] = Field(default_factory=dict)
    problems: list[Problem] = Field(default_factory=list)
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
