"""`ghprov match` output: GitHub's identifiers next to Entra's values. Pure."""

from __future__ import annotations

from collections.abc import Sequence

from ghprov.diff.explain import MemberRow, OrgExplanation, PersonRow
from ghprov.diff.hints import shares_name
from ghprov.models import Person

_PROBLEM_MEMBERS = ("unmatched", "ambiguous", "not_in_entra_groups")
_PROBLEM_PEOPLE = ("unmatched", "ambiguous")
_MAX_LOGINS_LISTED = 15


def match_lines(
    explanations: Sequence[OrgExplanation],
    *,
    show_all: bool = False,
    login: str | None = None,
    person: str | None = None,
) -> list[str]:
    """GitHub's identifiers next to Entra's values, so a failed match can be diagnosed.

    By default only rows that need attention are shown. `--all`, `--login` and `--person` show
    more, and a filter shows its rows whatever their status.
    """
    lines: list[str] = []
    for explanation in explanations:
        lines += _match_summary(explanation)
        members = [
            r for r in explanation.members if _member_selected(r, login, person, explanation.people)
        ]
        people = [r for r in explanation.people if _person_selected(r, login, person)]
        focused = login is not None or person is not None
        everything = show_all or focused

        listed = [r for r in members if everything or r.status in _PROBLEM_MEMBERS]
        if listed:
            lines += ["", "GitHub members:"]
            for row in listed:
                lines += _member_lines(row)
        no_identity = [r.login for r in members if r.status == "no_identity" and not everything]
        if no_identity:
            shown = ", ".join(no_identity[:_MAX_LOGINS_LISTED])
            more = len(no_identity) - _MAX_LOGINS_LISTED
            tail = f" and {more} more" if more > 0 else ""
            lines += [
                "",
                f"No linked SAML identity ({len(no_identity)}): {shown}{tail}",
                "    They haven't signed in through SSO, or are bots or accounts outside SSO.",
            ]

        listed_people = [r for r in people if everything or r.status in _PROBLEM_PEOPLE]
        if listed_people:
            lines += ["", "Entra people:"]
            for person_row in listed_people:
                lines += _person_lines(person_row)

        hidden = sum(1 for r in members if r.status == "matched") if not everything else 0
        if hidden:
            lines += ["", f"({hidden} matched member(s) not shown. Use --all to include them.)"]
        lines.append("")
    return lines


def _match_summary(explanation: OrgExplanation) -> list[str]:
    members = len(explanation.members)
    matched = explanation.count_members("matched", "not_in_entra_groups")
    linked = [row for row in explanation.members if row.status != "no_identity"]
    not_email_like = sum(1 for row in linked if not any("@" in v for _, v in row.identifiers))
    wanted = len(explanation.people)
    compared = " and ".join("UPN" if a == "upn" else "email" for a in explanation.match_on)
    lines = [
        f"{explanation.org}: {members} GitHub member(s), {explanation.linked} with a linked SAML "
        f"identity, {matched} matched to an Entra person.",
        f"  Entra wants {wanted} person/people here: {explanation.count_people('matched')} "
        f"matched, {explanation.count_people('invited')} invited, "
        f"{explanation.count_people('unmatched', 'ambiguous')} not matched.",
        f"  Compared: the Entra {compared} against the GitHub NameID, username and emails "
        "(exact match, lowercase).",
    ]
    if linked:
        lines.append(
            f"  Identifiers on GitHub: {len(linked) - not_email_like} email-like, "
            f"{not_email_like} not email-like."
        )
    return lines


def _member_lines(row: MemberRow) -> list[str]:
    if row.status in ("matched", "not_in_entra_groups") and row.person is not None:
        via = f" [{row.via}]" if row.via else ""
        lines = [f"  {row.login} ({row.role}): matched to {row.person.user_principal_name}{via}"]
    else:
        label = {"no_identity": "no linked SAML identity", "ambiguous": "ambiguous"}.get(
            row.status, "not matched"
        )
        lines = [f"  {row.login} ({row.role}): {label}"]
    if row.identifiers:
        lines.append("      GitHub holds: " + ", ".join(f"{k}={v}" for k, v in row.identifiers))
    if row.note:
        lines.append(f"      {row.note}")
    return lines


def _person_lines(row: PersonRow) -> list[str]:
    who = row.person.email or row.person.user_principal_name
    if row.status == "matched":
        via = f" [{row.via}]" if row.via else ""
        lines = [f"  {who} (wanted as {row.role}): matched to GitHub member {row.login}{via}"]
    else:
        label = {"invited": "invited", "ambiguous": "ambiguous"}.get(row.status, "not matched")
        lines = [f"  {who} (wanted as {row.role}): {label}"]
    if row.status != "matched" and row.keys:
        lines.append("      Entra holds: " + ", ".join(f"{k}={v}" for k, v in row.keys))
    if row.note:
        lines.append(f"      {row.note}")
    return lines


def _member_selected(
    row: MemberRow,
    login: str | None,
    person: str | None,
    wanted_rows: Sequence[PersonRow],
) -> bool:
    if login is not None and row.login != login.lower():
        return False
    if person is None:
        return True
    if row.person is not None and _is_person(row.person, person):
        return True
    # An unmatched member is a likely candidate if its identifier has the person's name.
    return row.status == "unmatched" and any(
        _is_person(p.person, person) and shares_name(row.identifiers, p.keys) for p in wanted_rows
    )


def _person_selected(row: PersonRow, login: str | None, person: str | None) -> bool:
    if login is not None and row.login != login.lower():
        return False
    return person is None or _is_person(row.person, person)


def _is_person(person: Person, wanted: str) -> bool:
    wanted = wanted.lower()
    return wanted in {
        (person.email or "").lower(),
        person.user_principal_name.lower(),
        person.id.lower(),
    }
