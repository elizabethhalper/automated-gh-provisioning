"""Turns plans, problems and results into text, Markdown and JSON. Pure: no I/O."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from ghprov.apply.engine import ApplyResult
from ghprov.diff.actions import Action, Plan
from ghprov.models import ActualState, Problem, Severity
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


def _age_days(created: datetime | None, now: datetime) -> int | None:
    return None if created is None else max((now - created).days, 0)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
