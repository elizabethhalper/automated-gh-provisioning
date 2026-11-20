"""Builds DesiredState from Entra groups named gh-<org>-members|admins|team-<slug>."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

from ghprov.identity.graph import GraphError, GraphReader
from ghprov.identity.naming import (
    GroupKind,
    GroupRef,
    candidate_orgs,
    explain_mismatch,
    parse_group_name,
)
from ghprov.models import DesiredOrg, DesiredState, Person, Problem, Role, Severity

_GROUP_SELECT = "id,displayName,securityEnabled,groupTypes"
_USER_SELECT = "id,displayName,mail,userPrincipalName,accountEnabled,userType"


class EntraEmptyError(Exception):
    """No manageable org was found. Fail closed rather than plan mass removals.

    The message already lists every problem; `problems` is kept for programmatic use.
    """

    def __init__(self, message: str, problems: list[Problem]) -> None:
        super().__init__(message)
        self.problems = problems


@contextmanager
def _graph_context(action: str) -> Iterator[None]:
    """Prefix Graph errors with what we were doing, keeping the exception type."""
    try:
        yield
    except GraphError as exc:
        raise type(exc)(f"{action}: {exc}", status=exc.status, code=exc.code) from exc


class EntraSource:
    def __init__(
        self,
        client: GraphReader,
        orgs: Iterable[str],
        *,
        email_attribute: Literal["mail", "userPrincipalName"] = "mail",
        include_guests: bool = False,
        group_prefix: str = "gh-",
        require_security_groups: bool = True,
    ) -> None:
        self._client = client
        self._orgs = sorted({org.lower() for org in orgs})
        self._email_attribute = email_attribute
        self._include_guests = include_guests
        self._prefix = group_prefix.lower()
        self._require_security_groups = require_security_groups

    def fetch_desired(self) -> DesiredState:
        problems: list[Problem] = []
        excluded: set[str] = set()

        groups = self._discover_groups(problems, excluded)

        people: dict[str, Person] = {}
        members_by_ref: dict[GroupRef, set[str]] = {}
        reported: set[tuple[str, str]] = set()
        for ref, (group_id, group_name) in groups.items():
            if ref.org in excluded:
                continue
            members_by_ref[ref] = self._read_members(
                group_id, group_name, ref, people, problems, reported
            )

        orgs = self._assemble_orgs(members_by_ref, excluded, problems, people)
        if not orgs:
            raise EntraEmptyError(self._empty_message(problems), problems)
        return DesiredState(people=people, orgs=orgs, problems=problems)

    def _empty_message(self, problems: list[Problem]) -> str:
        lines = [
            f"No manageable orgs found in Entra. Looked for groups starting with "
            f"'{self._prefix}' for orgs {self._orgs}.",
            f"Expected security groups named {self._prefix}<org>-members, "
            f"{self._prefix}<org>-admins or {self._prefix}<org>-team-<slug>.",
        ]
        if problems:
            lines.append("Problems found:")
            lines.extend(f"  - [{p.severity}] {p.code}: {p.message}" for p in problems)
        if all(p.code == "no_groups" for p in problems):
            lines.append(
                "Microsoft Graph returned no groups with that prefix. Check that the groups "
                "exist, that the app can read groups (GroupMember.Read.All), and that "
                "ENTRA_GROUP_PREFIX is correct."
            )
        return "\n".join(lines)

    def _discover_groups(
        self, problems: list[Problem], excluded: set[str]
    ) -> dict[GroupRef, tuple[str, str]]:
        safe_prefix = self._prefix.replace("'", "''")
        with _graph_context(f"Failed to list Entra groups starting with '{self._prefix}'"):
            raw_groups = list(
                self._client.get_paged(
                    "/groups",
                    {
                        "$filter": f"startswith(displayName,'{safe_prefix}')",
                        "$select": _GROUP_SELECT,
                        "$top": "999",
                    },
                )
            )

        found: dict[GroupRef, tuple[str, str]] = {}
        for group in raw_groups:
            name = str(group.get("displayName") or "")
            if not name.lower().startswith(self._prefix):
                continue
            refs = parse_group_name(name, self._orgs, self._prefix)

            if not refs:
                self._report_unrecognized(name, problems, excluded)
                continue
            if len(refs) > 1:
                for ref in refs:
                    excluded.add(ref.org)
                    problems.append(
                        Problem(
                            severity=Severity.ERROR,
                            code="ambiguous_group",
                            message=f"Group '{name}' matches several orgs "
                            f"({sorted({r.org for r in refs})}). Rename it.",
                            org=ref.org,
                            group=name,
                        )
                    )
                continue

            ref = refs[0]
            if self._require_security_groups and not _is_security_group(group):
                excluded.add(ref.org)
                problems.append(
                    Problem(
                        severity=Severity.ERROR,
                        code="not_security_group",
                        message=f"Group '{name}' is not a security group. Microsoft 365 groups "
                        "can be created by any user, so they are not trusted for access.",
                        org=ref.org,
                        group=name,
                    )
                )
                continue
            if ref in found:
                excluded.add(ref.org)
                first_id, first_name = found[ref]
                problems.append(
                    Problem(
                        severity=Severity.ERROR,
                        code="duplicate_group",
                        message=f"Two groups map to the same org and role: '{first_name}' "
                        f"(id {first_id}) and '{name}' (id {group.get('id')}). Entra allows "
                        "duplicate names; delete or rename one.",
                        org=ref.org,
                        group=name,
                    )
                )
                continue
            if not group.get("id"):
                raise GraphError(
                    f"Microsoft Graph returned group '{name}' without an id, so its members "
                    "cannot be read. This is unexpected; check the app's permissions."
                )
            found[ref] = (str(group["id"]), name)
        return found

    def _report_unrecognized(self, name: str, problems: list[Problem], excluded: set[str]) -> None:
        targets = candidate_orgs(name, self._orgs, self._prefix)
        if not targets:
            problems.append(
                Problem(
                    severity=Severity.WARNING,
                    code="unrecognized_group",
                    message=f"Group '{name}' starts with '{self._prefix}' but does not belong "
                    f"to any configured org {self._orgs}. Ignored.",
                    group=name,
                )
            )
            return

        # It names a configured org, so it is most likely a typo of one of that org's groups.
        # Managing the org without it could remove people, so skip the org instead.
        for org in targets:
            excluded.add(org)
            problems.append(
                Problem(
                    severity=Severity.ERROR,
                    code="malformed_group_name",
                    message=f"Group '{name}' appears to be for org '{org}' but is not a valid "
                    f"name: {explain_mismatch(name, org, self._prefix)}. Expected "
                    f"{self._prefix}{org}-members, {self._prefix}{org}-admins or "
                    f"{self._prefix}{org}-team-<slug>. The org is not managed until this is "
                    "fixed. If the group belongs to a different org, add that org to the "
                    "configured orgs.",
                    org=org,
                    group=name,
                )
            )

    def _read_members(
        self,
        group_id: str,
        group_name: str,
        ref: GroupRef,
        people: dict[str, Person],
        problems: list[Problem],
        reported: set[tuple[str, str]],
    ) -> set[str]:
        # API errors propagate on purpose: a partially read group must never reach the diff.
        with _graph_context(f"Failed to read members of group '{group_name}' (id {group_id})"):
            raw_members = list(
                self._client.get_paged(
                    f"/groups/{group_id}/transitiveMembers/microsoft.graph.user",
                    {"$select": _USER_SELECT, "$top": "999"},
                )
            )
        enabled_ids: set[str] = set()
        for raw in raw_members:
            if not raw.get("id"):
                raise GraphError(
                    f"Microsoft Graph returned a member without an id in group '{group_name}' "
                    f"(id {group_id}). This is unexpected; check the app's permissions."
                )
            person = self._to_person(raw)
            user_id = person.id

            def report(code: str, severity: Severity, message: str, uid: str = user_id) -> None:
                if (code, uid) not in reported:
                    reported.add((code, uid))
                    problems.append(
                        Problem(severity=severity, code=code, message=message, group=group_name)
                    )

            if person.is_guest and not self._include_guests:
                report(
                    "guest_excluded",
                    Severity.INFO,
                    f"Guest {person.user_principal_name} excluded (guests are disabled).",
                )
                continue
            people.setdefault(user_id, person)
            if not person.account_enabled:
                report(
                    "disabled_user",
                    Severity.INFO,
                    f"{person.user_principal_name} is disabled in Entra and will be treated "
                    "as removed.",
                )
                continue
            if person.email is None:
                report(
                    "missing_email",
                    Severity.WARNING,
                    f"{person.user_principal_name} has no '{self._email_attribute}' value "
                    "and cannot be invited.",
                )
            enabled_ids.add(user_id)
        return enabled_ids

    def _to_person(self, raw: dict[str, Any]) -> Person:
        email_value = raw.get(self._email_attribute)
        email = email_value.strip().lower() if isinstance(email_value, str) else None
        return Person(
            id=str(raw["id"]),
            email=email or None,
            user_principal_name=str(raw.get("userPrincipalName") or raw["id"]),
            display_name=raw.get("displayName"),
            # A missing accountEnabled is treated as enabled; Graph returns it for User.Read.All.
            account_enabled=raw.get("accountEnabled") is not False,
            is_guest=raw.get("userType") == "Guest",
        )

    def _assemble_orgs(
        self,
        members_by_ref: dict[GroupRef, set[str]],
        excluded: set[str],
        problems: list[Problem],
        people: dict[str, Person],
    ) -> dict[str, DesiredOrg]:
        by_org: dict[str, dict[GroupRef, set[str]]] = defaultdict(dict)
        for ref, ids in members_by_ref.items():
            by_org[ref.org][ref] = ids

        orgs: dict[str, DesiredOrg] = {}
        for org in self._orgs:
            if org in excluded:
                continue
            refs = by_org.get(org)
            if not refs:
                problems.append(
                    Problem(
                        severity=Severity.WARNING,
                        code="no_groups",
                        message=f"No Entra groups found for org '{org}'. It is not managed.",
                        org=org,
                    )
                )
                continue
            if not any(ref.kind in (GroupKind.MEMBERS, GroupKind.ADMINS) for ref in refs):
                problems.append(
                    Problem(
                        severity=Severity.ERROR,
                        code="missing_org_group",
                        message=f"Org '{org}' has team groups but no members or admins group. "
                        "It is not managed, to avoid removing everyone.",
                        org=org,
                    )
                )
                continue

            desired = DesiredOrg()
            for ref, ids in refs.items():
                if ref.kind == GroupKind.MEMBERS:
                    for user_id in ids:
                        desired.roles.setdefault(user_id, Role.MEMBER)
                elif ref.kind == GroupKind.ADMINS:
                    for user_id in ids:
                        desired.roles[user_id] = Role.ADMIN
                elif ref.team_slug is not None:
                    desired.teams[ref.team_slug] = frozenset(ids)

            for slug, team_ids in desired.teams.items():
                outside = sorted(team_ids - desired.roles.keys())
                if outside:
                    names = [people[i].user_principal_name for i in outside[:5]]
                    problems.append(
                        Problem(
                            severity=Severity.WARNING,
                            code="team_member_not_in_org",
                            message=f"{len(outside)} member(s) of team '{slug}' are not in the "
                            f"org's members or admins group (e.g. {names}).",
                            org=org,
                        )
                    )
            orgs[org] = desired
        return orgs


def _is_security_group(group: dict[str, Any]) -> bool:
    return bool(group.get("securityEnabled")) and "Unified" not in (group.get("groupTypes") or [])
