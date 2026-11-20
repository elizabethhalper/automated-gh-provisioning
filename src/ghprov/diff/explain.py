"""Explains how Entra people were matched to GitHub members, and why some were not. Pure.

The matching itself comes from `match_people`, the same code the planner uses, so an explanation
can't disagree with the plan. The hints are for diagnosis only. They are never used to match.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from ghprov.diff.matching import MatchAttribute, match_people
from ghprov.diff.planner import PlanOptions
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    MemberIdentity,
    Person,
    Role,
)

MemberStatus = Literal["matched", "not_in_entra_groups", "ambiguous", "unmatched", "no_identity"]
PersonStatus = Literal["matched", "invited", "ambiguous", "unmatched"]


@dataclass(frozen=True)
class MemberRow:
    """One GitHub member, with every identifier GitHub holds for them."""

    login: str
    role: Role
    identifiers: tuple[tuple[str, str], ...]  # (label, value), for example ("NameID", "e1002")
    status: MemberStatus
    person: Person | None
    via: str | None
    note: str | None


@dataclass(frozen=True)
class PersonRow:
    """One Entra person Entra wants in the org, with the values we try to match."""

    person: Person
    role: Role
    keys: tuple[tuple[str, str], ...]  # (label, value), for example ("email", "jane@corp.com")
    status: PersonStatus
    login: str | None
    via: str | None
    note: str | None


@dataclass(frozen=True)
class OrgExplanation:
    org: str
    members: tuple[MemberRow, ...]
    people: tuple[PersonRow, ...]
    match_on: tuple[MatchAttribute, ...]

    def count_members(self, *statuses: MemberStatus) -> int:
        return sum(1 for row in self.members if row.status in statuses)

    def count_people(self, *statuses: PersonStatus) -> int:
        return sum(1 for row in self.people if row.status in statuses)

    @property
    def linked(self) -> int:
        return sum(1 for row in self.members if row.status != "no_identity")


def explain(
    desired: DesiredState, actual: ActualState, options: PlanOptions | None = None
) -> list[OrgExplanation]:
    """Explain every org present on both sides, in org order."""
    match_on = (options or PlanOptions()).match_on
    return [
        explain_org(org, desired.orgs[org], actual.orgs[org], desired.people, match_on)
        for org in sorted(set(desired.orgs) & set(actual.orgs))
    ]


def explain_org(
    org: str,
    want: DesiredOrg,
    have: ActualOrg,
    people: Mapping[str, Person],
    match_on: tuple[MatchAttribute, ...],
) -> OrgExplanation:
    matching = match_people(people, have.member_identities, match_on)

    members: list[MemberRow] = []
    for login in sorted(have.members):
        identity = have.member_identities.get(login)
        identifiers = _labeled_identifiers(identity)
        person_id = matching.person_by_login.get(login)
        person = people.get(person_id) if person_id else None

        status: MemberStatus
        via: str | None = None
        note: str | None = None
        if identity is None:
            status = "no_identity"
            note = (
                "No linked SAML identity. This member hasn't signed in through SSO, or is a bot "
                "or an account outside SSO."
            )
        elif person is not None:
            status = "matched" if person.id in want.roles else "not_in_entra_groups"
            via = _via(identity, person, match_on)
            if status == "not_in_entra_groups":
                note = "Matches an Entra person who is not in this org's Entra groups."
            elif not person.account_enabled:
                note = "This person is disabled in Entra."
        elif login in matching.ambiguous_logins:
            status = "ambiguous"
            note = "This login is part of an ambiguous match, so it is left alone."
        else:
            status = "unmatched"
            note = _member_note(identifiers, people, match_on)
        members.append(
            MemberRow(login, have.members[login], identifiers, status, person, via, note)
        )

    unmatched_rows = [row for row in members if row.status in ("unmatched", "no_identity")]
    pending_emails = {i.email.lower() for i in have.invitations if i.email and not i.failed}
    pending_logins = {i.login.lower() for i in have.invitations if i.login and not i.failed}

    rows: list[PersonRow] = []
    for person_id in sorted(want.roles, key=lambda pid: _sort_key(people[pid])):
        person = people[person_id]
        keys = _labeled_keys(person, match_on)
        linked_login = matching.login_by_person.get(person_id)
        identity = have.member_identities.get(linked_login) if linked_login else None

        status_p: PersonStatus
        via = None
        note = None
        if person_id in matching.ambiguous:
            reason = matching.ambiguous[person_id]
            status_p, note = "ambiguous", reason[:1].upper() + reason[1:] + "."
        elif linked_login is not None and linked_login in have.members and identity is not None:
            status_p, via = "matched", _via(identity, person, match_on)
        elif _is_invited(person, linked_login, pending_emails, pending_logins):
            status_p, note = "invited", "Invited, and has not accepted yet."
        else:
            status_p = "unmatched"
            note = _person_note(person, keys, unmatched_rows, have, linked_login)
        rows.append(
            PersonRow(person, want.roles[person_id], keys, status_p, linked_login, via, note)
        )

    return OrgExplanation(org, tuple(members), tuple(rows), match_on)


# ---- helpers ------------------------------------------------------------------------------


def _labeled_identifiers(identity: MemberIdentity | None) -> tuple[tuple[str, str], ...]:
    if identity is None:
        return ()
    found: list[tuple[str, str]] = []
    if identity.name_id:
        found.append(("NameID", identity.name_id))
    if identity.username:
        found.append(("username", identity.username))
    found.extend(("email", email) for email in sorted(identity.emails))
    return tuple(found)


def _labeled_keys(
    person: Person, match_on: tuple[MatchAttribute, ...]
) -> tuple[tuple[str, str], ...]:
    found: list[tuple[str, str]] = []
    if "email" in match_on and person.email:
        found.append(("email", person.email.lower()))
    if "upn" in match_on and person.user_principal_name:
        found.append(("UPN", person.user_principal_name.lower()))
    return tuple(found)


def _via(
    identity: MemberIdentity, person: Person, match_on: tuple[MatchAttribute, ...]
) -> str | None:
    for github_label, github_value in _labeled_identifiers(identity):
        for entra_label, entra_value in _labeled_keys(person, match_on):
            if github_value == entra_value:
                return f"GitHub {github_label} = Entra {entra_label}"
    return None


def shares_name(
    identifiers: tuple[tuple[str, str], ...], keys: tuple[tuple[str, str], ...]
) -> bool:
    """Whether any GitHub identifier has the same name part as an Entra value, but isn't equal.

    Used only to point at likely candidates when diagnosing. Never used to match.
    """
    return any(
        key != value and _local(key) == _local(value) for _, value in identifiers for _, key in keys
    )


def _local(value: str) -> str:
    return value.split("@")[0]


def _member_note(
    identifiers: tuple[tuple[str, str], ...],
    people: Mapping[str, Person],
    match_on: tuple[MatchAttribute, ...],
) -> str:
    """Why an unmatched member didn't match. A hint only, never used to match."""
    for label, value in identifiers:
        for person in sorted(people.values(), key=_sort_key):
            for entra_label, key in _labeled_keys(person, match_on):
                if key != value and _local(key) == _local(value):
                    if "@" in value:
                        return (
                            f"GitHub {label} `{value}` has the same name as Entra {entra_label} "
                            f"`{key}` but a different domain or alias. If Oracle sends a "
                            "different address than Entra holds, matching keeps failing."
                        )
                    return (
                        f"GitHub {label} `{value}` equals the part before the @ of Entra "
                        f"{entra_label} `{key}`. Oracle may be sending a username instead of "
                        "the email or UPN."
                    )
    if not any("@" in value for _, value in identifiers):
        return (
            "None of the values is email-like, so Oracle may be sending an ID instead of the "
            "email or UPN."
        )
    return "No Entra person has any of these values. Are they in the Entra groups?"


def _person_note(
    person: Person,
    keys: tuple[tuple[str, str], ...],
    unmatched_members: list[MemberRow],
    have: ActualOrg,
    login: str | None,
) -> str:
    if login is not None:
        return (
            f"Their SAML identity is linked to `{login}`, but that login is not a member of this "
            "org."
        )
    for row in unmatched_members:
        for label, value in row.identifiers:
            for _, key in keys:
                if key != value and _local(key) == _local(value):
                    return (
                        f"GitHub member `{row.login}` has {label} `{value}`: the same name as "
                        f"`{key}`, but not the same value."
                    )
    if not have.member_identities:
        return "No member of this org has a linked SAML identity yet, so nobody can be matched."
    values = " or ".join(f"`{value}`" for _, value in keys) or "(no value to match)"
    return (
        f"No GitHub member's SAML identity equals {values}. They may not have accepted the "
        "invitation or signed in through SSO yet."
    )


def _is_invited(
    person: Person, login: str | None, pending_emails: set[str], pending_logins: set[str]
) -> bool:
    return bool(
        (person.email and person.email.lower() in pending_emails)
        or (login is not None and login in pending_logins)
    )


def _sort_key(person: Person) -> tuple[str, str]:
    return (person.email or person.user_principal_name, person.id)
