"""Parses Entra group names of the form gh-<org>-members|admins|team-<slug>."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class GroupKind(StrEnum):
    MEMBERS = "members"
    ADMINS = "admins"
    TEAM = "team"


@dataclass(frozen=True)
class GroupRef:
    org: str
    kind: GroupKind
    team_slug: str | None = None


_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def parse_group_name(name: str, orgs: Iterable[str], prefix: str = "gh-") -> list[GroupRef]:
    """Return every valid interpretation of `name` against the configured orgs.

    Org names may contain hyphens, so a name can be ambiguous (for example orgs `a` and
    `a-team-b`). We return all matches instead of guessing; callers must treat more than
    one result as an error.
    """
    normalized = name.strip().lower()
    if not normalized.startswith(prefix):
        return []
    rest = normalized[len(prefix) :]

    refs: list[GroupRef] = []
    for org in orgs:
        head = f"{org.lower()}-"
        if not rest.startswith(head):
            continue
        tail = rest[len(head) :]
        if tail == GroupKind.MEMBERS:
            refs.append(GroupRef(org.lower(), GroupKind.MEMBERS))
        elif tail == GroupKind.ADMINS:
            refs.append(GroupRef(org.lower(), GroupKind.ADMINS))
        elif tail.startswith("team-") and _SLUG.match(tail[len("team-") :]):
            refs.append(GroupRef(org.lower(), GroupKind.TEAM, tail[len("team-") :]))
    return refs


def candidate_orgs(name: str, orgs: Iterable[str], prefix: str = "gh-") -> list[str]:
    """Orgs whose `<prefix><org>-` the name starts with, even if the rest isn't a valid role.

    A group like `gh-org-a-membres` fails to parse but clearly targets `org-a`. Callers use this
    to treat such typos as errors instead of silently ignoring the group.
    """
    normalized = name.strip().lower()
    if not normalized.startswith(prefix):
        return []
    rest = normalized[len(prefix) :]
    return sorted({org.lower() for org in orgs if rest.startswith(f"{org.lower()}-")})


def explain_mismatch(name: str, org: str, prefix: str = "gh-") -> str:
    """Say why `name` is not a valid group name for `org`."""
    tail = name.strip().lower()[len(prefix) + len(org) + 1 :]
    if not tail:
        return "it has no role suffix"
    if tail.startswith("team-"):
        slug = tail[len("team-") :]
        if not slug:
            return "the team slug after 'team-' is empty"
        return f"team slug '{slug}' must use only lowercase letters, digits and single hyphens"
    return f"'{tail}' is not a known role (use 'members', 'admins' or 'team-<slug>')"
