"""Printing and file output shared by the commands."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import typer

from ghprov.apply.engine import ApplyResult
from ghprov.errors import GhprovError
from ghprov.models import Problem, Severity
from ghprov.pipeline import Snapshot
from ghprov.report import (
    action_line,
    has_errors,
    plan_json,
    plan_summary_line,
    problem_line,
    sort_problems,
    summary_markdown,
)

_COLORS = {
    Severity.ERROR: typer.colors.RED,
    Severity.WARNING: typer.colors.YELLOW,
    Severity.INFO: None,
}


def show_error(exc: GhprovError) -> None:
    typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)


def show_problems(problems: Sequence[Problem]) -> bool:
    """Print every problem, errors first. Returns whether any is an error."""
    for problem in sort_problems(problems):
        typer.secho(problem_line(problem), fg=_COLORS[problem.severity])
    return has_errors(problems)


def print_problems(problems: Sequence[Problem]) -> None:
    """Print every problem, and exit 1 if any is an error (the run is only partly usable)."""
    if show_problems(problems):
        raise typer.Exit(1)


def show_plan(snapshot: Snapshot) -> bool:
    """Print the plan and every problem. Returns whether any problem is an error."""
    for action in snapshot.plan.actions:
        typer.echo(action_line(action))
    typer.echo(plan_summary_line(snapshot.plan))
    return show_problems(snapshot.problems)


def write_outputs(
    snapshot: Snapshot,
    applied: ApplyResult | None,
    json_path: Path | None,
    summary_path: Path | None,
    output_path: Path | None,
) -> None:
    plan = snapshot.plan
    if json_path is not None:
        json_path.write_text(json.dumps(plan_json(snapshot), indent=2) + "\n", encoding="utf-8")
    if summary_path is not None:
        with summary_path.open("a", encoding="utf-8") as handle:
            handle.write(summary_markdown(snapshot, applied))
    if output_path is not None:
        with output_path.open("a", encoding="utf-8") as handle:
            handle.write(f"has_changes={'false' if plan.is_empty else 'true'}\n")
            handle.write(f"plan_hash={plan.digest()}\n")
            handle.write(f"action_count={len(plan.actions)}\n")
