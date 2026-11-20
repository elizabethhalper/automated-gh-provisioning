"""Matches Entra people to GitHub logins using the SAML identity GitHub has for each member."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from ghprov.models import MemberIdentity, Person

MatchAttribute = Literal["email", "upn"]
DEFAULT_MATCH_ON: tuple[MatchAttribute, ...] = ("email", "upn")


@dataclass(frozen=True)
class Matching:
    login_by_person: dict[str, str]
    person_by_login: dict[str, str]
    # person id to why we refuse to guess. Neither side of an ambiguous match is acted on.
    ambiguous: dict[str, str]
    # Logins involved in an ambiguous match, so they aren't also reported as unmatched.
    ambiguous_logins: frozenset[str]


def labeled_keys(person: Person, match_on: Iterable[MatchAttribute]) -> tuple[tuple[str, str], ...]:
    """The lowercase values we try to match for a person, with a label for display."""
    attributes = set(match_on)
    found: list[tuple[str, str]] = []
    if "email" in attributes and person.email:
        found.append(("email", person.email.lower()))
    if "upn" in attributes and person.user_principal_name:
        found.append(("UPN", person.user_principal_name.lower()))
    return tuple(found)


def person_keys(person: Person, match_on: Iterable[MatchAttribute]) -> frozenset[str]:
    return frozenset(value for _, value in labeled_keys(person, match_on))


def person_sort_key(person: Person) -> tuple[str, str]:
    """A stable order for people, so plans and reports come out the same every time."""
    return (person.email or person.user_principal_name, person.id)


IdentityMismatch = Literal["opaque", "email_like"]


def identity_mismatch(
    identities: Mapping[str, MemberIdentity], matching: Matching, anyone_wanted: bool
) -> IdentityMismatch | None:
    """Whether linked SAML identities exist but none matches any Entra person.

    "opaque" means no identifier looks like an email address, so Oracle is almost certainly
    sending something else (an employee ID, say) and matching can never work. "email_like"
    means they look like emails but match nobody, which is also what a brand-new org looks
    like when only an owner who isn't in the Entra groups has signed in. Only "opaque" is
    treated as broken, so a new org can still get its first invitations.
    """
    if not identities or not anyone_wanted:
        return None
    if matching.login_by_person or matching.ambiguous:
        return None  # at least one match, so matching works
    identifiers = {i for identity in identities.values() for i in identity.identifiers()}
    return "email_like" if any("@" in i for i in identifiers) else "opaque"


def match_people(
    people: Mapping[str, Person],
    identities: Mapping[str, MemberIdentity],
    match_on: Iterable[MatchAttribute],
) -> Matching:
    """Match by exact equality only. Anything ambiguous is reported and left alone."""
    match_on = tuple(match_on)
    logins_by_key: dict[str, set[str]] = defaultdict(set)
    for login, identity in identities.items():
        for identifier in identity.identifiers():
            logins_by_key[identifier].add(login)

    candidates: dict[str, set[str]] = {}
    for person_id, person in people.items():
        found: set[str] = set()
        for key in person_keys(person, match_on):
            found |= logins_by_key.get(key, set())
        if found:
            candidates[person_id] = found

    ambiguous: dict[str, str] = {}
    claims: dict[str, set[str]] = defaultdict(set)
    for person_id, logins in candidates.items():
        if len(logins) > 1:
            ambiguous[person_id] = f"matches several GitHub logins ({sorted(logins)})"
        for login in logins:
            claims[login].add(person_id)

    for login, claimants in claims.items():
        if len(claimants) > 1:
            for person_id in claimants:
                ambiguous.setdefault(
                    person_id,
                    f"shares the GitHub login '{login}' with {len(claimants) - 1} other Entra "
                    "person(s)",
                )

    login_by_person = {
        person_id: next(iter(logins))
        for person_id, logins in candidates.items()
        if person_id not in ambiguous
    }
    person_by_login = {login: person_id for person_id, login in login_by_person.items()}
    ambiguous_logins = frozenset(
        login for person_id in ambiguous for login in candidates[person_id]
    )
    return Matching(login_by_person, person_by_login, ambiguous, ambiguous_logins)
