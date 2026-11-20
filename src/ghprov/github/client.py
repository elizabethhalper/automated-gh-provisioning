"""Reads org state and performs membership writes through githubkit."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any

from ghprov.errors import GhprovError
from ghprov.github.app import GitHubAppClients, GitHubClient
from ghprov.github.errors import (
    AppNotInstalledError,
    GitHubError,
    GitHubNotFoundError,
    WriteDisabledError,
    github_errors,
)
from ghprov.models import (
    ActualOrg,
    ActualState,
    ActualTeam,
    Invitation,
    MemberIdentity,
    Problem,
    Role,
    Severity,
)

ClientProvider = Callable[[str], GitHubClient]

# Organization-level SAML only. GitHub documents this field as visible to a GitHub App whose
# installation token has Members read or write. For enterprise-level SAML the identities live
# on the enterprise instead, and Apps cannot read them.
_SAML_IDENTITIES_QUERY = """
query($org: String!, $cursor: String) {
  organization(login: $org) {
    samlIdentityProvider {
      externalIdentities(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          user { login }
          samlIdentity { nameId username emails { value } }
        }
      }
    }
  }
}
"""

_INVITE_CAP_HINT = (
    "If this is the invitation cap, GitHub allows 50 invitations per org per 24 hours "
    "(500 for orgs older than a month or on a paid plan)."
)

_INVITATION_ROLES = {"direct_member": Role.MEMBER, "admin": Role.ADMIN}


class GitHubOrgs:
    """Implements OrgReader and OrgWriter.

    Writes send real emails and change access, so they are refused unless `allow_writes=True`.
    """

    def __init__(
        self,
        client_for: ClientProvider,
        *,
        allow_writes: bool = False,
        write_interval: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_for = client_for
        self._allow_writes = allow_writes
        self._write_interval = write_interval
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_write: float | None = None

    @classmethod
    def from_app(cls, clients: GitHubAppClients, **kwargs: Any) -> GitHubOrgs:
        return cls(clients.for_org, **kwargs)

    # ---- reads -------------------------------------------------------------------------

    def fetch_actual(
        self, orgs: Iterable[str], managed_teams: Mapping[str, Iterable[str]] | None = None
    ) -> ActualState:
        """Read every org independently. An org that fails is skipped and reported."""
        state = ActualState()
        wanted = {org.lower(): set(slugs) for org, slugs in (managed_teams or {}).items()}
        for org in sorted({o.lower() for o in orgs}):
            try:
                state.orgs[org] = self._read_org(org, wanted.get(org, set()), state.problems)
            except GhprovError as exc:
                code = (
                    "app_not_installed" if isinstance(exc, AppNotInstalledError) else "read_failed"
                )
                state.problems.append(
                    Problem(
                        severity=Severity.ERROR,
                        code=code,
                        message=f"Org '{org}' was not read and will not be managed: {exc}",
                        org=org,
                    )
                )
        return state

    def _read_org(self, org: str, wanted_slugs: set[str], problems: list[Problem]) -> ActualOrg:
        gh = self._client_for(org)
        actual = ActualOrg(
            members=self._read_members(gh, org),
            invitations=self._read_invitations(gh, org),
            teams=self._read_teams(gh, org, wanted_slugs, problems),
        )
        if not actual.members:
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="no_members_visible",
                    message=f"Org '{org}' returned no members. Either it is empty or the app "
                    "cannot see its members (check the Organization 'Members' permission).",
                    org=org,
                )
            )
        actual.member_identities = self._read_member_identities(gh, org, actual, problems)
        return actual

    def _read_members(self, gh: GitHubClient, org: str) -> dict[str, Role]:
        members: dict[str, Role] = {}
        with github_errors(f"Failed to list members of org '{org}'"):
            for user in _paginate(gh, gh.rest.orgs.list_members, org=org, role="member"):
                members[user.login.lower()] = Role.MEMBER
            # Admins last so they win if GitHub ever lists someone under both roles.
            for user in _paginate(gh, gh.rest.orgs.list_members, org=org, role="admin"):
                members[user.login.lower()] = Role.ADMIN
        return members

    def _read_invitations(self, gh: GitHubClient, org: str) -> list[Invitation]:
        invitations: list[Invitation] = []
        with github_errors(f"Failed to list invitations of org '{org}'"):
            for pending in _paginate(gh, gh.rest.orgs.list_pending_invitations, org=org):
                invitations.append(_to_invitation(pending, failed=False))
            for failed in _paginate(gh, gh.rest.orgs.list_failed_invitations, org=org):
                invitations.append(_to_invitation(failed, failed=True))
        return invitations

    def _read_teams(
        self, gh: GitHubClient, org: str, wanted_slugs: set[str], problems: list[Problem]
    ) -> dict[str, ActualTeam]:
        teams: dict[str, ActualTeam] = {}
        with github_errors(f"Failed to list teams of org '{org}'"):
            for team in _paginate(gh, gh.rest.teams.list, org=org):
                members: frozenset[str] | None = None
                if team.slug in wanted_slugs:
                    members = frozenset(
                        user.login.lower()
                        for user in _paginate(
                            gh, gh.rest.teams.list_members_in_org, org=org, team_slug=team.slug
                        )
                    )
                teams[team.slug] = ActualTeam(id=team.id, slug=team.slug, members=members)
        for slug in sorted(wanted_slugs - teams.keys()):
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="team_not_found",
                    message=f"Team '{slug}' is in Entra but does not exist in org '{org}'. Teams "
                    "are never created automatically; create it in GitHub.",
                    org=org,
                )
            )
        return teams

    def _read_member_identities(
        self, gh: GitHubClient, org: str, actual: ActualOrg, problems: list[Problem]
    ) -> dict[str, MemberIdentity]:
        """Best effort: a failure here must not block invites, so it only warns."""
        try:
            with github_errors(f"Failed to read SAML identities of org '{org}'"):
                identities = _read_saml_identities(gh, org)
        except GhprovError as exc:
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="identities_unavailable",
                    message=f"Existing members of '{org}' cannot be matched to Entra people: {exc}",
                    org=org,
                )
            )
            return {}

        if identities is None:
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="saml_not_configured",
                    message=f"Org '{org}' has no organization-level SAML identity provider "
                    "visible to the app. Either SAML is configured on the enterprise (GitHub "
                    "does not let Apps read those identities) or the app lacks the Organization "
                    "'Members' permission. Existing members cannot be matched to Entra people.",
                    org=org,
                )
            )
            return {}

        if actual.members and not identities:
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="no_saml_identities",
                    message=f"No member of '{org}' has a linked SAML identity. Members are "
                    "linked when they first sign in through SSO. Existing members cannot be "
                    "matched to Entra people.",
                    org=org,
                )
            )
        return identities

    # ---- writes ------------------------------------------------------------------------

    def invite(
        self, org: str, *, email: str, role: Role, team_ids: Sequence[int] = ()
    ) -> Invitation:
        """Invite by email. `team_ids` are numeric team IDs (see ActualTeam.id)."""
        self._begin_write(f"invite {email} to '{org}'")
        with github_errors(
            f"Failed to invite {email} to org '{org}'", validation_hint=_INVITE_CAP_HINT
        ):
            response = self._client_for(org).rest.orgs.create_invitation(
                org,
                data={
                    "email": email,
                    "role": "admin" if role is Role.ADMIN else "direct_member",
                    "team_ids": list(team_ids),
                },
            )
        return _to_invitation(response.parsed_data, failed=False)

    def set_role(self, org: str, login: str, role: Role) -> None:
        """Change an existing member's role. For a non-member GitHub sends an invitation."""
        self._begin_write(f"set {login} to {role} in '{org}'")
        with github_errors(f"Failed to set {login} to {role} in org '{org}'"):
            self._client_for(org).rest.orgs.set_membership_for_user(
                org, login, data={"role": role.value}
            )

    def add_to_team(self, org: str, team_slug: str, login: str) -> None:
        self._begin_write(f"add {login} to team '{team_slug}' in '{org}'")
        with github_errors(f"Failed to add {login} to team '{team_slug}' in org '{org}'"):
            self._client_for(org).rest.teams.add_or_update_membership_for_user_in_org(
                org, team_slug, login, data={"role": "member"}
            )

    def _begin_write(self, what: str) -> None:
        if not self._allow_writes:
            raise WriteDisabledError(
                f"Refusing to {what}: this client is read-only. Writes send emails and change "
                "access, so they must be enabled explicitly."
            )
        # Invitation endpoints trigger notifications and GitHub rate limits rapid bursts.
        if self._last_write is not None:
            remaining = self._write_interval - (self._monotonic() - self._last_write)
            if remaining > 0:
                self._sleep(remaining)
        self._last_write = self._monotonic()


def _read_saml_identities(gh: GitHubClient, org: str) -> dict[str, MemberIdentity] | None:
    """Return login to SAML identity, or None if the org has no SAML provider visible to us.

    Paginates by hand, because githubkit's paginator fails on a null provider and the null
    case is exactly what we need to report.
    """
    identities: dict[str, MemberIdentity] = {}
    cursor: str | None = None
    while True:
        data = gh.graphql.request(_SAML_IDENTITIES_QUERY, {"org": org, "cursor": cursor})
        organization = data["organization"]
        if organization is None:
            raise GitHubNotFoundError(f"GraphQL returned no organization named '{org}'.")
        provider = organization["samlIdentityProvider"]
        if provider is None:
            return None

        connection = provider["externalIdentities"]
        for node in connection["nodes"] or []:
            login = (node.get("user") or {}).get("login")
            saml = node.get("samlIdentity")
            # An identity with no GitHub user is not linked yet, so it can't be matched.
            if login and saml:
                identities[login.lower()] = _to_identity(saml)

        page = connection["pageInfo"]
        if not page["hasNextPage"]:
            return identities
        if page["endCursor"] == cursor:
            raise GitHubError("GraphQL pagination did not advance; stopping to avoid a loop.")
        cursor = page["endCursor"]


def _to_identity(saml: dict[str, Any]) -> MemberIdentity:
    emails = frozenset(
        str(item["value"]).strip().lower() for item in saml.get("emails") or [] if item.get("value")
    )
    return MemberIdentity(
        name_id=_clean(saml.get("nameId")),
        username=_clean(saml.get("username")),
        emails=emails,
    )


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip().lower() or None


def _paginate(gh: GitHubClient, request: Callable[..., Any], **params: Any) -> Iterator[Any]:
    """Page through a REST list endpoint. Items are typed Any because githubkit's paginator
    loses its item type through the generic client."""
    yield from gh.rest.paginate(request, per_page=100, **params)


def _to_invitation(raw: Any, *, failed: bool) -> Invitation:
    return Invitation(
        id=raw.id,
        email=raw.email,
        login=raw.login,
        role=_INVITATION_ROLES.get(raw.role),
        created_at=_parse_time(raw.created_at),
        failed=failed,
        failed_reason=raw.failed_reason if failed else None,
    )


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
