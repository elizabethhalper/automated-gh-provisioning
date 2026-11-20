"""Pure rules that turn Entra group and member payloads into per-org desired state.

No network access happens here. `EntraSource` fetches the payloads and calls these functions, so
the fail-closed rules can be read and tested on their own.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from ghprov.identity.graph import GraphError
from ghprov.identity.naming import (
    GroupKind,
    GroupRef,
    candidate_orgs,
    explain_mismatch,
    parse_group_name,
)
from ghprov.models import (
    DesiredOrg,
    Person,
    Problem,
    Role,
    error,
    info,
    warning,
)

EmailAttribute = Literal["mail", "userPrincipalName"]


@dataclass(frozen=True)
class GroupInfo:
    id: str
    name: str


@dataclass
class GroupScan:
    """The groups we will read members from, the orgs ruled out, and what was found."""

    found: dict[GroupRef, GroupInfo] = field(default_factory=dict)
    excluded: set[str] = field(default_factory=set)
    problems: list[Problem] = field(default_factory=list)

    def exclude(self, org: str, problem: Problem) -> None:
        self.excluded.add(org)
        self.problems.append(problem)


def scan_groups(
    raw_groups: Iterable[dict[str, Any]],
    orgs: list[str],
    prefix: str,
    *,
    require_security_groups: bool = True,
) -> GroupScan:
    """Classify every `gh-` group. Ambiguous, duplicated or suspicious ones rule out their org."""
    scan = GroupScan()
    for group in raw_groups:
        name = str(group.get("displayName") or "")
        if not name.lower().startswith(prefix):
            continue
        refs = parse_group_name(name, orgs, prefix)

        if not refs:
            _report_unrecognized(scan, name, orgs, prefix)
        elif len(refs) > 1:
            candidates = sorted({r.org for r in refs})
            for ref in refs:
                scan.exclude(
                    ref.org,
                    error(
                        "ambiguous_group",
                        f"Group '{name}' matches several orgs ({candidates}). Rename it.",
                        org=ref.org,
                        group=name,
                    ),
                )
        else:
            _accept(scan, refs[0], group, name, require_security_groups)
    return scan


def _accept(
    scan: GroupScan, ref: GroupRef, group: dict[str, Any], name: str, require_security: bool
) -> None:
    if require_security and not _is_security_group(group):
        scan.exclude(
            ref.org,
            error(
                "not_security_group",
                f"Group '{name}' is not a security group. Microsoft 365 groups "
                "can be created by any user, so they are not trusted for access.",
                org=ref.org,
                group=name,
            ),
        )
    elif ref in scan.found:
        first = scan.found[ref]
        scan.exclude(
            ref.org,
            error(
                "duplicate_group",
                f"Two groups map to the same org and role: '{first.name}' (id {first.id}) and "
                f"'{name}' (id {group.get('id')}). Entra allows duplicate names; delete or "
                "rename one.",
                org=ref.org,
                group=name,
            ),
        )
    elif not group.get("id"):
        raise GraphError(
            f"Microsoft Graph returned group '{name}' without an id, so its members "
            "cannot be read. This is unexpected; check the app's permissions."
        )
    else:
        scan.found[ref] = GroupInfo(str(group["id"]), name)


def _report_unrecognized(scan: GroupScan, name: str, orgs: list[str], prefix: str) -> None:
    targets = candidate_orgs(name, orgs, prefix)
    if not targets:
        scan.problems.append(
            warning(
                "unrecognized_group",
                f"Group '{name}' starts with '{prefix}' but does not belong "
                f"to any configured org {orgs}. Ignored.",
                group=name,
            )
        )
        return

    # It names a configured org, so it is most likely a typo of one of that org's groups.
    # Managing the org without it could remove people, so skip the org instead.
    for org in targets:
        scan.exclude(
            org,
            error(
                "malformed_group_name",
                f"Group '{name}' appears to be for org '{org}' but is not a valid "
                f"name: {explain_mismatch(name, org, prefix)}. Expected "
                f"{prefix}{org}-members, {prefix}{org}-admins or {prefix}{org}-team-<slug>. "
                "The org is not managed until this is fixed. If the group belongs to a "
                "different org, add that org to the configured orgs.",
                org=org,
                group=name,
            ),
        )


def _is_security_group(group: dict[str, Any]) -> bool:
    return bool(group.get("securityEnabled")) and "Unified" not in (group.get("groupTypes") or [])


def read_people(
    raw_members: Iterable[dict[str, Any]],
    group: GroupInfo,
    people: dict[str, Person],
    problems: list[Problem],
    reported: set[tuple[str, str]],
    *,
    email_attribute: EmailAttribute,
    include_guests: bool,
) -> set[str]:
    """Add a group's members to `people`, and return the ids that should be in the org.

    Guests (unless included) and disabled accounts are never returned. Each kind of problem is
    reported once per person, however many groups they are in.
    """

    def note(make: Callable[..., Problem], code: str, user_id: str, message: str) -> None:
        if (code, user_id) not in reported:
            reported.add((code, user_id))
            problems.append(make(code, message, group=group.name))

    wanted: set[str] = set()
    for raw in raw_members:
        if not raw.get("id"):
            raise GraphError(
                f"Microsoft Graph returned a member without an id in group '{group.name}' "
                f"(id {group.id}). This is unexpected; check the app's permissions."
            )
        person = _to_person(raw, email_attribute)
        who = person.user_principal_name

        if person.is_guest and not include_guests:
            note(info, "guest_excluded", person.id, f"Guest {who} excluded (guests are disabled).")
            continue
        people.setdefault(person.id, person)
        if not person.account_enabled:
            note(
                info,
                "disabled_user",
                person.id,
                f"{who} is disabled in Entra and will be treated as removed.",
            )
            continue
        if person.email is None:
            note(
                warning,
                "missing_email",
                person.id,
                f"{who} has no '{email_attribute}' value and cannot be invited.",
            )
        wanted.add(person.id)
    return wanted


def _to_person(raw: dict[str, Any], email_attribute: EmailAttribute) -> Person:
    email_value = raw.get(email_attribute)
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


def assemble_orgs(
    orgs: list[str],
    members_by_ref: dict[GroupRef, set[str]],
    excluded: set[str],
    people: dict[str, Person],
    problems: list[Problem],
) -> dict[str, DesiredOrg]:
    """Build each manageable org's roles and teams. Orgs that can't be trusted are left out."""
    by_org: dict[str, dict[GroupRef, set[str]]] = defaultdict(dict)
    for ref, ids in members_by_ref.items():
        by_org[ref.org][ref] = ids

    result: dict[str, DesiredOrg] = {}
    for org in orgs:
        if org in excluded:
            continue
        refs = by_org.get(org)
        if not refs:
            problems.append(
                warning(
                    "no_groups",
                    f"No Entra groups found for org '{org}'. It is not managed.",
                    org=org,
                )
            )
        elif not any(ref.kind in (GroupKind.MEMBERS, GroupKind.ADMINS) for ref in refs):
            problems.append(
                error(
                    "missing_org_group",
                    f"Org '{org}' has team groups but no members or admins group. "
                    "It is not managed, to avoid removing everyone.",
                    org=org,
                )
            )
        else:
            result[org] = _build_org(org, refs, people, problems)
    return result


def _build_org(
    org: str,
    refs: dict[GroupRef, set[str]],
    people: dict[str, Person],
    problems: list[Problem],
) -> DesiredOrg:
    desired = DesiredOrg()
    for ref, ids in refs.items():
        if ref.kind == GroupKind.MEMBERS:
            for user_id in ids:
                desired.roles.setdefault(user_id, Role.MEMBER)
        elif ref.kind == GroupKind.ADMINS:
            for user_id in ids:
                desired.roles[user_id] = Role.ADMIN  # admin wins over member
        elif ref.team_slug is not None:
            desired.teams[ref.team_slug] = frozenset(ids)

    for slug, team_ids in desired.teams.items():
        outside = sorted(team_ids - desired.roles.keys())
        if outside:
            names = [people[i].user_principal_name for i in outside[:5]]
            problems.append(
                warning(
                    "team_member_not_in_org",
                    f"{len(outside)} member(s) of team '{slug}' are not in the "
                    f"org's members or admins group (e.g. {names}).",
                    org=org,
                )
            )
    return desired


def empty_message(prefix: str, orgs: list[str], problems: list[Problem]) -> str:
    """The error for "no org is manageable", listing every problem that led to it."""
    lines = [
        f"No manageable orgs found in Entra. Looked for groups starting with "
        f"'{prefix}' for orgs {orgs}.",
        f"Expected security groups named {prefix}<org>-members, "
        f"{prefix}<org>-admins or {prefix}<org>-team-<slug>.",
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
