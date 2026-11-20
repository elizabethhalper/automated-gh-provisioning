"""Explains how Entra people were matched to GitHub members, and why some were not. Pure.

The matching itself comes from `match_people`, the same code the planner uses, so an explanation
can't disagree with the plan. The hints (see `hints.py`) are for diagnosis only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from ghprov.diff.hints import Labeled, member_hint, person_hint
from ghprov.diff.matching import (
    DEFAULT_MATCH_ON,
    MatchAttribute,
    Matching,
    labeled_keys,
    match_people,
    person_sort_key,
)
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
    identifiers: Labeled  # for example ("NameID", "e1002")
    status: MemberStatus
    person: Person | None
    via: str | None
    note: str | None


@dataclass(frozen=True)
class PersonRow:
    """One Entra person Entra wants in the org, with the values we try to match."""

    person: Person
    role: Role
    keys: Labeled  # for example ("email", "jane@corp.com")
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
    desired: DesiredState,
    actual: ActualState,
    match_on: tuple[MatchAttribute, ...] = DEFAULT_MATCH_ON,
) -> list[OrgExplanation]:
    """Explain every org present on both sides, in org order."""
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
    members = _member_rows(want, have, people, matching, match_on)
    person_rows = _person_rows(want, have, people, matching, match_on, members)
    return OrgExplanation(org, tuple(members), tuple(person_rows), match_on)


def _member_rows(
    want: DesiredOrg,
    have: ActualOrg,
    people: Mapping[str, Person],
    matching: Matching,
    match_on: tuple[MatchAttribute, ...],
) -> list[MemberRow]:
    rows: list[MemberRow] = []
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
            note = member_hint(identifiers, people, match_on)
        rows.append(MemberRow(login, have.members[login], identifiers, status, person, via, note))
    return rows


def _person_rows(
    want: DesiredOrg,
    have: ActualOrg,
    people: Mapping[str, Person],
    matching: Matching,
    match_on: tuple[MatchAttribute, ...],
    members: list[MemberRow],
) -> list[PersonRow]:
    unmatched_members = [
        (row.login, row.identifiers)
        for row in members
        if row.status in ("unmatched", "no_identity")
    ]
    pending_emails = {i.email.lower() for i in have.invitations if i.email and not i.failed}
    pending_logins = {i.login.lower() for i in have.invitations if i.login and not i.failed}

    rows: list[PersonRow] = []
    for person_id in sorted(want.roles, key=lambda pid: person_sort_key(people[pid])):
        person = people[person_id]
        keys = labeled_keys(person, match_on)
        login = matching.login_by_person.get(person_id)
        identity = have.member_identities.get(login) if login else None

        status: PersonStatus
        via: str | None = None
        note: str | None = None
        if person_id in matching.ambiguous:
            reason = matching.ambiguous[person_id]
            status, note = "ambiguous", reason[:1].upper() + reason[1:] + "."
        elif login is not None and login in have.members and identity is not None:
            status, via = "matched", _via(identity, person, match_on)
        elif _is_invited(person, login, pending_emails, pending_logins):
            status, note = "invited", "Invited, and has not accepted yet."
        else:
            status = "unmatched"
            note = person_hint(keys, unmatched_members, bool(have.member_identities), login)
        rows.append(PersonRow(person, want.roles[person_id], keys, status, login, via, note))
    return rows


def _labeled_identifiers(identity: MemberIdentity | None) -> Labeled:
    if identity is None:
        return ()
    found: list[tuple[str, str]] = []
    if identity.name_id:
        found.append(("NameID", identity.name_id))
    if identity.username:
        found.append(("username", identity.username))
    found.extend(("email", email) for email in sorted(identity.emails))
    return tuple(found)


def _via(
    identity: MemberIdentity, person: Person, match_on: tuple[MatchAttribute, ...]
) -> str | None:
    for github_label, github_value in _labeled_identifiers(identity):
        for entra_label, entra_value in labeled_keys(person, match_on):
            if github_value == entra_value:
                return f"GitHub {github_label} = Entra {entra_label}"
    return None


def _is_invited(
    person: Person, login: str | None, pending_emails: set[str], pending_logins: set[str]
) -> bool:
    return bool(
        (person.email and person.email.lower() in pending_emails)
        or (login is not None and login in pending_logins)
    )
