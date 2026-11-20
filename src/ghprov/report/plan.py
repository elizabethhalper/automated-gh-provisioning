"""Plans as console lines, JSON and a GitHub Actions job summary. Pure."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ghprov.apply.engine import ApplyResult
from ghprov.diff.actions import Action, Plan
from ghprov.pipeline import Snapshot
from ghprov.report.problems import problem_text, sort_problems

_SYMBOL = {"invite": "+", "add_to_team": "+", "set_role": "~"}
_MAX_ACTION_ROWS = 100
_MAX_PROBLEM_ROWS = 50


def action_line(action: Action) -> str:
    return f"{action.org:<20} {_SYMBOL[action.kind]} {action.describe()}"


def _counts_text(plan: Plan) -> str:
    return ", ".join(f"{count} {kind}" for kind, count in sorted(plan.counts().items()))


def plan_summary_line(plan: Plan, digest: str | None = None) -> str:
    if plan.is_empty:
        return "Plan: nothing to do."
    return (
        f"Plan: {len(plan.actions)} action(s) ({_counts_text(plan)}). "
        f"Plan hash: {digest or plan.digest()}"
    )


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
        lines += [
            f"**{len(plan.actions)} action(s)**: {_counts_text(plan)}.",
            "",
            f"Plan hash: `{plan.digest()}`",
            "",
            "| Org | Action |",
            "|---|---|",
        ]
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


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
