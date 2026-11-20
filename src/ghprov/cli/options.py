"""Option definitions shared by several commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from ghprov.orgs import parse_orgs


def _parse_org_option(values: list[str]) -> list[str]:
    """Typer callback: runs before the command, so a bad org list stops everything early."""
    return parse_orgs(values)


OrgOption = Annotated[
    list[str],
    typer.Option(
        "--org",
        envvar="GHPROV_ORGS",
        callback=_parse_org_option,
        help="GitHub org to manage. Repeat it, or set GHPROV_ORGS to a list separated by "
        "spaces or commas.",
    ),
]
MaxInvitesOption = Annotated[
    int,
    typer.Option(
        "--max-invites-per-org",
        envvar="GHPROV_MAX_INVITES_PER_ORG",
        min=0,
        help="Invitations planned per org per run; the rest wait for the next run. 0 means no cap.",
    ),
]
PromotionsOption = Annotated[
    bool,
    typer.Option(
        "--plan-promotions/--report-promotions",
        envvar="GHPROV_PLAN_PROMOTIONS",
        help="Plan member-to-owner promotions, or only report them (the default).",
    ),
]
JsonOption = Annotated[
    Path | None, typer.Option("--json", help="Write the plan to this file as JSON.")
]
SummaryOption = Annotated[
    Path | None,
    typer.Option(
        "--summary", help="Append a Markdown summary to this file ($GITHUB_STEP_SUMMARY)."
    ),
]
OutputOption = Annotated[
    Path | None,
    typer.Option(
        "--github-output",
        help="Append has_changes, plan_hash and action_count to this file ($GITHUB_OUTPUT).",
    ),
]
MaxActionsOption = Annotated[
    int,
    typer.Option(
        "--max-actions",
        envvar="GHPROV_MAX_ACTIONS",
        min=0,
        help="Refuse to apply a plan with more actions than this. 0 means no limit.",
    ),
]
