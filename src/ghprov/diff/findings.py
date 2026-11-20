"""The report-only findings the planner raises. They never create actions. Pure.

Each function reads an `OrgContext` and returns problems. The planner decides what to do; this
file only decides what to say.
"""

from __future__ import annotations

from dataclasses import dataclass

from ghprov.diff.matching import (
    IdentityMismatch,
    MatchAttribute,
    Matching,
    person_keys,
    person_sort_key,
)
from ghprov.models import ActualOrg, DesiredOrg, Person, Problem, info, warning


@dataclass(frozen=True)
class OrgContext:
    org: str
    want: DesiredOrg
    have: ActualOrg
    people: dict[str, Person]
    matching: Matching
    match_on: tuple[MatchAttribute, ...]


def summarize(items: list[str], limit: int = 5) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} and {len(items) - limit} more" if len(items) > limit else shown


def _examples(values: list[str], limit: int = 3) -> str:
    """A few distinct values for a message, in a stable order."""
    distinct = list(dict.fromkeys(values))[:limit]
    return ", ".join(f"`{value}`" for value in distinct) or "(none)"


def matching_unavailable(ctx: OrgContext) -> Problem | None:
    """Members exist, but none has a linked SAML identity, so nobody can be recognized."""
    if ctx.have.members and not ctx.have.member_identities:
        return warning(
            "matching_unavailable",
            f"Existing members of '{ctx.org}' can't be matched to Entra people (no linked "
            "SAML identities), so people who are already members may be planned for an "
            "invitation. Apply treats GitHub's 'already a member' response as a skip.",
            org=ctx.org,
        )
    return None


def identity_mismatch_problem(ctx: OrgContext, kind: IdentityMismatch, held: int) -> Problem:
    """Linked identities exist but match nobody. Show both sides and the likely cause."""
    github_examples = _examples(
        sorted(
            i for identity in ctx.have.member_identities.values() for i in identity.identifiers()
        )
    )
    first_people = sorted(ctx.want.roles, key=lambda pid: person_sort_key(ctx.people[pid]))[:3]
    entra_examples = _examples(
        [
            value
            for person_id in first_people
            for value in sorted(person_keys(ctx.people[person_id], ctx.match_on))
        ]
    )
    shared = (
        f"{len(ctx.have.member_identities)} member(s) of '{ctx.org}' have a linked SAML "
        "identity, but none matches any Entra person. Matching compares only the Entra email "
        "and UPN, on purpose, so nothing was guessed. GitHub holds values like "
        f"{github_examples} (shown lowercased). Entra has values like {entra_examples}."
    )
    detail_pointer = f"Run `ghprov match --org {ctx.org}` to compare both sides in detail."
    if kind == "opaque":
        message = (
            f"{shared} The GitHub values are not email-like, so Oracle most likely sends "
            "something other than the email or UPN (such as an employee ID) as the SAML "
            "NameID. Ask the identity team to send the email or UPN, or extend matching to "
            f"another attribute. {held} invitation(s) for this org are held back "
            f"until matching works. Nothing was removed. {detail_pointer}"
        )
    else:
        message = (
            f"{shared} Either these members are not in this org's Entra groups, or Oracle "
            "sends a different address (another domain or alias) than Entra's email and UPN. "
            "People who are already members may be planned for an invitation; apply treats "
            f"GitHub's 'already a member' response as a skip. Nothing was removed. {detail_pointer}"
        )
    return warning("saml_identifiers_do_not_match", message, org=ctx.org)


def pending_problem(ctx: OrgContext, names: list[str]) -> Problem | None:
    if not names:
        return None
    return info(
        "invitations_pending",
        f"{len(names)} invited person(s) have not accepted yet ({summarize(names)}). "
        "Teams are added after they accept.",
        org=ctx.org,
    )


def unmanaged_member_problems(ctx: OrgContext) -> list[Problem]:
    """GitHub members Entra doesn't want here, or that couldn't be matched. Never removed."""
    matching = ctx.matching
    expected = {
        matching.login_by_person[person_id]
        for person_id in ctx.want.roles
        if person_id in matching.login_by_person
    }
    unexpected: list[str] = []
    unmatched: list[str] = []
    for login in sorted(ctx.have.members):
        if login in expected or login in matching.ambiguous_logins:
            continue
        person_id = matching.person_by_login.get(login)
        if person_id is None:
            unmatched.append(login)
        else:
            state = (
                "not in the groups"
                if ctx.people[person_id].account_enabled
                else "disabled in Entra"
            )
            unexpected.append(f"{login} ({state})")

    problems: list[Problem] = []
    if unexpected:
        problems.append(
            info(
                "unexpected_members",
                f"{len(unexpected)} GitHub member(s) match Entra people who should not be in "
                f"this org ({summarize(unexpected)}). Removals are not automated.",
                org=ctx.org,
            )
        )
    if unmatched:
        problems.append(
            info(
                "unmatched_members",
                f"{len(unmatched)} GitHub member(s) could not be matched to an Entra person "
                f"({summarize(unmatched)}). They have no linked SAML identity, or it matches "
                f"nobody in Entra. They are left alone. Run `ghprov match --org {ctx.org}` to "
                "see why.",
                org=ctx.org,
            )
        )
    return problems


def team_drift_problems(ctx: OrgContext) -> list[Problem]:
    """Members of a GitHub team who aren't in its Entra group. Teams are additive."""
    problems: list[Problem] = []
    for slug, team_ids in sorted(ctx.want.teams.items()):
        team = ctx.have.teams.get(slug)
        if team is None or team.members is None:
            continue
        wanted_logins = {
            ctx.matching.login_by_person[person_id]
            for person_id in team_ids
            if person_id in ctx.matching.login_by_person
        }
        drift = sorted(
            login
            for login in team.members
            if login in ctx.matching.person_by_login and login not in wanted_logins
        )
        if drift:
            problems.append(
                info(
                    "team_drift",
                    f"{len(drift)} member(s) of GitHub team '{slug}' are not in its Entra group "
                    f"({summarize(drift)}). Teams are additive, so they are left in place.",
                    org=ctx.org,
                )
            )
    return problems
