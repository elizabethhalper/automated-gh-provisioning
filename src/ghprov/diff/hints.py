"""Plain-language hints for why a member or person didn't match. Pure.

These are for diagnosis only. They look for values that are *nearly* equal (same part before
the @) so the output can point at a likely cause. They never decide a match.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from ghprov.diff.matching import MatchAttribute, labeled_keys, person_sort_key
from ghprov.models import Person

# (label, value) pairs, for example ("NameID", "e1002") or ("email", "jane@corp.com")
Labeled = tuple[tuple[str, str], ...]


def _local(value: str) -> str:
    return value.split("@")[0]


def _near(a: str, b: str) -> bool:
    return a != b and _local(a) == _local(b)


def shares_name(identifiers: Labeled, keys: Labeled) -> bool:
    """Whether any GitHub identifier has the same name part as an Entra value, but isn't equal."""
    return any(_near(key, value) for _, value in identifiers for _, key in keys)


def member_hint(
    identifiers: Labeled, people: Mapping[str, Person], match_on: Iterable[MatchAttribute]
) -> str:
    """Why a GitHub member with a linked identity matched nobody."""
    for label, value in identifiers:
        for person in sorted(people.values(), key=person_sort_key):
            for entra_label, key in labeled_keys(person, match_on):
                if not _near(key, value):
                    continue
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


def person_hint(
    keys: Labeled,
    unmatched_members: Iterable[tuple[str, Labeled]],
    any_member_linked: bool,
    linked_login: str | None,
) -> str:
    """Why an Entra person was not matched to a GitHub member."""
    if linked_login is not None:
        return (
            f"Their SAML identity is linked to `{linked_login}`, but that login is not a member "
            "of this org."
        )
    for login, identifiers in unmatched_members:
        for label, value in identifiers:
            for _, key in keys:
                if _near(key, value):
                    return (
                        f"GitHub member `{login}` has {label} `{value}`: the same name as "
                        f"`{key}`, but not the same value."
                    )
    if not any_member_linked:
        return "No member of this org has a linked SAML identity yet, so nobody can be matched."
    values = " or ".join(f"`{value}`" for _, value in keys) or "(no value to match)"
    return (
        f"No GitHub member's SAML identity equals {values}. They may not have accepted the "
        "invitation or signed in through SSO yet."
    )
