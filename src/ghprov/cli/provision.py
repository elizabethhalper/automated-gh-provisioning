"""The commands that can change GitHub: `plan` (read-only) and `apply`."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ghprov.apply.audit import AuditLog
from ghprov.apply.engine import (
    DEFAULT_MAX_ACTIONS,
    ApplyResult,
    apply_plan,
    ensure_expected_plan,
    ensure_within_cap,
)
from ghprov.cli import context, output
from ghprov.cli.options import (
    JsonOption,
    MaxActionsOption,
    MaxInvitesOption,
    OrgOption,
    OutputOption,
    PromotionsOption,
    SummaryOption,
)


def plan(
    org: OrgOption,
    max_invites_per_org: MaxInvitesOption = 50,
    plan_promotions: PromotionsOption = False,
    json_path: JsonOption = None,
    summary: SummaryOption = None,
    github_output: OutputOption = None,
) -> None:
    """Show what would change. Read-only: nothing is written to GitHub."""
    snapshot = context.snapshot(org, max_invites_per_org, plan_promotions)
    failed = output.show_plan(snapshot)
    output.write_outputs(snapshot, None, json_path, summary, github_output)
    if failed:
        raise typer.Exit(1)


def apply(
    org: OrgOption,
    yes: Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")] = False,
    expect_plan_hash: Annotated[
        str | None,
        typer.Option(
            "--expect-plan-hash",
            help="Refuse to apply unless the plan hash matches the one that was reviewed.",
        ),
    ] = None,
    max_actions: MaxActionsOption = DEFAULT_MAX_ACTIONS,
    audit_log: Annotated[
        Path | None, typer.Option("--audit-log", help="Append one JSON line per action here.")
    ] = None,
    max_invites_per_org: MaxInvitesOption = 50,
    plan_promotions: PromotionsOption = False,
    json_path: JsonOption = None,
    summary: SummaryOption = None,
    github_output: OutputOption = None,
) -> None:
    """Plan, check it is safe, then write the changes to GitHub."""
    snapshot = context.snapshot(org, max_invites_per_org, plan_promotions)
    failed = output.show_plan(snapshot)
    actions = snapshot.plan

    if expect_plan_hash is not None:
        ensure_expected_plan(actions, expect_plan_hash)
    ensure_within_cap(actions, max_actions or None)

    result: ApplyResult | None = None
    if actions.is_empty:
        typer.echo("Nothing to apply.")
    else:
        if not yes:
            typer.confirm(f"Apply {len(actions.actions)} action(s)?", abort=True)
        result = apply_plan(
            actions,
            context.github_orgs(allow_writes=True),
            AuditLog(audit_log),
            max_actions=max_actions or None,
        )
        counts = ", ".join(f"{n} {kind}" for kind, n in sorted(result.counts().items()))
        typer.echo(f"Applied: {counts}.")
        failed = output.show_problems(result.problems()) or failed

    output.write_outputs(snapshot, result, json_path, summary, github_output)
    if failed:
        raise typer.Exit(1)
