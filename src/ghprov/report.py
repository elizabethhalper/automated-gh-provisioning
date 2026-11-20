"""Turns plans, problems and results into text, Markdown and JSON. Pure: no I/O."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from ghprov.apply.engine import ApplyResult
from ghprov.diff.actions import Action, Plan
from ghprov.diff.explain import MemberRow, OrgExplanation, PersonRow, shares_name
from ghprov.models import ActualState, Person, Problem, Severity
from ghprov.pipeline import Snapshot

_SYMBOL = {"invite": "+", "add_to_team": "+", "set_role": "~"}
_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
_MAX_ACTION_ROWS = 100
_MAX_PROBLEM_ROWS = 50


def has_errors(problems: Sequence[Problem]) -> bool:
    return any(problem.severity == Severity.ERROR for problem in problems)


def sort_problems(problems: Sequence[Problem]) -> list[Problem]:
    """Errors first, then warnings, then info. Stable within each severity."""
    return sorted(problems, key=lambda problem: _ORDER[problem.severity])


def action_line(action: Action) -> str:
    return f"{action.org:<20} {_SYMBOL[action.kind]} {action.describe()}"


def plan_summary_line(plan: Plan, digest: str | None = None) -> str:
    if plan.is_empty:
        return "Plan: nothing to do."
    counts = ", ".join(f"{count} {kind}" for kind, count in sorted(plan.counts().items()))
    return f"Plan: {len(plan.actions)} action(s) ({counts}). Plan hash: {digest or plan.digest()}"


def problem_text(problem: Problem) -> str:
    where = f"{problem.org}: " if problem.org else ""
    return f"{where}{problem.code}: {problem.message}"


def problem_line(problem: Problem) -> str:
    return f"[{problem.severity}] {problem_text(problem)}"


def plan_json(snapshot: Snapshot) -> dict[str, Any]:
    plan = snapshot.plan
    return {
        "plan_hash": plan.digest(),
        "generated_at": datetime.now(UTC).isoformat(),
        "counts": plan.counts(),
        "actions": [action.model_dump(mode="json") for action in plan.actions],
        "problems": [problem.model_dump(mode="json") for problem in snapshot.problems],
    }


def summary_markdown(snapshot: Snapshot, applied: ApplyResult | None = None) -> str:
    """A job summary for GitHub Actions. Long lists are truncated, with a note saying so."""
    plan = snapshot.plan
    lines = ["## GitHub provisioning plan", ""]
    if plan.is_empty:
        lines.append("**Nothing to do.**")
    else:
        counts = ", ".join(f"{count} {kind}" for kind, count in sorted(plan.counts().items()))
        lines += [
            f"**{len(plan.actions)} action(s)**: {counts}.",
            "",
            f"Plan hash: `{plan.digest()}`",
        ]
        lines += ["", "| Org | Action |", "|---|---|"]
        for action in plan.actions[:_MAX_ACTION_ROWS]:
            lines.append(f"| {action.org} | {_cell(action.describe())} |")
        if len(plan.actions) > _MAX_ACTION_ROWS:
            lines.append(f"\n_Showing {_MAX_ACTION_ROWS} of {len(plan.actions)} actions._")

    if applied is not None:
        counts = ", ".join(
            f"{count} {result}" for result, count in sorted(applied.counts().items())
        )
        lines += ["", "## Apply result", "", counts or "No actions were attempted."]

    problems = sort_problems([*snapshot.problems, *(applied.problems() if applied else [])])
    if problems:
        lines += ["", "## Problems", ""]
        for problem in problems[:_MAX_PROBLEM_ROWS]:
            lines.append(f"- **{problem.severity}** {_cell(problem_text(problem))}")
        if len(problems) > _MAX_PROBLEM_ROWS:
            lines.append(f"\n_Showing {_MAX_PROBLEM_ROWS} of {len(problems)} problems._")
    return "\n".join(lines) + "\n"


def status_lines(state: ActualState, now: datetime) -> list[str]:
    """Pending and failed invitations per org, with their age, to spot people who never accept."""
    lines: list[str] = []
    for org, actual in sorted(state.orgs.items()):
        pending = [i for i in actual.invitations if not i.failed]
        failed = [i for i in actual.invitations if i.failed]
        ages = [_age_days(i.created_at, now) for i in pending]
        known = [age for age in ages if age is not None]
        oldest = f" (oldest {max(known)}d)" if known else ""
        lines.append(f"{org}: {len(pending)} pending{oldest}, {len(failed)} failed")
        for invitation in sorted(
            actual.invitations, key=lambda i: (i.failed, i.email or i.login or "")
        ):
            who = invitation.email or invitation.login or f"invitation {invitation.id}"
            age = _age_days(invitation.created_at, now)
            age_text = f"{age}d" if age is not None else "age unknown"
            state_text = (
                f"failed ({invitation.failed_reason or 'no reason'})"
                if invitation.failed
                else "pending"
            )
            role = invitation.role or "other role"
            lines.append(f"  {state_text:<10} {who}  {role}  {age_text}")
    return lines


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


def _age_days(created: datetime | None, now: datetime) -> int | None:
    return None if created is None else max((now - created).days, 0)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
