"""ghprov command line interface."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from ghprov.apply.audit import AuditLog
from ghprov.apply.engine import (
    DEFAULT_MAX_ACTIONS,
    ApplyResult,
    apply_plan,
    ensure_expected_plan,
    ensure_within_cap,
)
from ghprov.config import load_settings
from ghprov.diff.explain import explain
from ghprov.diff.planner import PlanOptions
from ghprov.errors import GhprovError
from ghprov.github.app import GitHubAppClients, GitHubAppSettings
from ghprov.github.client import GitHubOrgs
from ghprov.identity.auth import EntraSettings, build_credential, graph_token_provider
from ghprov.identity.entra import EntraSource
from ghprov.identity.graph import GraphClient
from ghprov.models import Problem, Severity
from ghprov.orgs import parse_orgs
from ghprov.pipeline import Snapshot, build_snapshot
from ghprov.report import (
    action_line,
    has_errors,
    match_lines,
    plan_json,
    plan_summary_line,
    problem_line,
    sort_problems,
    status_lines,
    summary_markdown,
)


class _ErrorBoundaryGroup(TyperGroup):
    """The one place expected failures become a message and an exit code.

    Commands don't catch GhprovError themselves. Anything that isn't a GhprovError is a bug
    and keeps its traceback.
    """

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().invoke(*args, **kwargs)
        except GhprovError as exc:
            typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
            raise typer.Exit(exc.exit_code) from exc


app = typer.Typer(
    cls=_ErrorBoundaryGroup, no_args_is_help=True, help="Entra-driven GitHub org provisioning."
)
entra_app = typer.Typer(no_args_is_help=True, help="Inspect the Entra identity source.")
github_app = typer.Typer(no_args_is_help=True, help="Inspect GitHub organizations.")
app.add_typer(entra_app, name="entra")
app.add_typer(github_app, name="github")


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


def _show_problems(problems: Sequence[Problem]) -> bool:
    """Print every problem, errors first. Returns whether any is an error."""
    colors = {
        Severity.ERROR: typer.colors.RED,
        Severity.WARNING: typer.colors.YELLOW,
        Severity.INFO: None,
    }
    for problem in sort_problems(problems):
        typer.secho(problem_line(problem), fg=colors[problem.severity])
    return has_errors(problems)


def _print_problems(problems: Sequence[Problem]) -> None:
    """Print every problem, and exit 1 if any is an error (the run is only partly usable)."""
    if _show_problems(problems):
        raise typer.Exit(1)


def _identity_source(orgs: Sequence[str]) -> EntraSource:
    settings = load_settings(EntraSettings)
    client = GraphClient(graph_token_provider(build_credential(settings)))
    return EntraSource(
        client,
        orgs,
        email_attribute=settings.email_attribute,
        include_guests=settings.include_guests,
        group_prefix=settings.group_prefix,
    )


def _github_orgs(*, allow_writes: bool) -> GitHubOrgs:
    """Only `apply` ever asks for a client that can write."""
    clients = GitHubAppClients.from_settings(load_settings(GitHubAppSettings))
    return GitHubOrgs.from_app(clients, allow_writes=allow_writes)


def _snapshot(orgs: Sequence[str], max_invites_per_org: int, plan_promotions: bool) -> Snapshot:
    options = PlanOptions(
        max_invites_per_org=max_invites_per_org or None, plan_promotions=plan_promotions
    )
    return build_snapshot(_identity_source(orgs), _github_orgs(allow_writes=False), orgs, options)


def _show_plan(snapshot: Snapshot) -> bool:
    """Print the plan and every problem. Returns whether any problem is an error."""
    for action in snapshot.plan.actions:
        typer.echo(action_line(action))
    typer.echo(plan_summary_line(snapshot.plan))
    return _show_problems(snapshot.problems)


def _write_outputs(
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


@entra_app.command("check")
def entra_check(org: OrgOption) -> None:
    """Read Entra groups and print what would be treated as desired state."""
    state = _identity_source(org).fetch_desired()

    for name, desired in sorted(state.orgs.items()):
        admins = sum(1 for role in desired.roles.values() if role == "admin")
        typer.echo(f"{name}: {len(desired.roles)} members ({admins} admins)")
        for slug, ids in sorted(desired.teams.items()):
            typer.echo(f"  team {slug}: {len(ids)}")

    _print_problems(state.problems)


@github_app.command("check")
def github_check(org: OrgOption) -> None:
    """Read each org through the GitHub App (read-only) and print what was found."""
    state = _github_orgs(allow_writes=False).fetch_actual(org)

    for name, actual in sorted(state.orgs.items()):
        admins = sum(1 for role in actual.members.values() if role == "admin")
        pending = sum(1 for invitation in actual.invitations if not invitation.failed)
        failed = len(actual.invitations) - pending
        typer.echo(
            f"{name}: {len(actual.members)} members ({admins} admins), "
            f"{pending} pending and {failed} failed invitations, {len(actual.teams)} teams, "
            f"SAML identities for {len(actual.member_identities)}/{len(actual.members)} members"
        )

    _print_problems(state.problems)


@app.command("plan")
def plan_command(
    org: OrgOption,
    max_invites_per_org: MaxInvitesOption = 50,
    plan_promotions: PromotionsOption = False,
    json_path: JsonOption = None,
    summary: SummaryOption = None,
    github_output: OutputOption = None,
) -> None:
    """Show what would change. Read-only: nothing is written to GitHub."""
    snapshot = _snapshot(org, max_invites_per_org, plan_promotions)
    failed = _show_plan(snapshot)
    _write_outputs(snapshot, None, json_path, summary, github_output)
    if failed:
        raise typer.Exit(1)


@app.command("apply")
def apply_command(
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
    snapshot = _snapshot(org, max_invites_per_org, plan_promotions)
    failed = _show_plan(snapshot)
    plan = snapshot.plan

    if expect_plan_hash is not None:
        ensure_expected_plan(plan, expect_plan_hash)
    ensure_within_cap(plan, max_actions or None)

    result: ApplyResult | None = None
    if plan.is_empty:
        typer.echo("Nothing to apply.")
    else:
        if not yes:
            typer.confirm(f"Apply {len(plan.actions)} action(s)?", abort=True)
        result = apply_plan(
            plan,
            _github_orgs(allow_writes=True),
            AuditLog(audit_log),
            max_actions=max_actions or None,
        )
        counts = ", ".join(f"{n} {kind}" for kind, n in sorted(result.counts().items()))
        typer.echo(f"Applied: {counts}.")
        failed = _show_problems(result.problems()) or failed

    _write_outputs(snapshot, result, json_path, summary, github_output)
    if failed:
        raise typer.Exit(1)


@app.command("match")
def match_command(
    org: OrgOption,
    show_all: Annotated[
        bool, typer.Option("--all", help="Also list members and people that matched.")
    ] = False,
    login: Annotated[
        str | None, typer.Option("--login", help="Only this GitHub login (matched or not).")
    ] = None,
    person: Annotated[
        str | None,
        typer.Option("--person", help="Only this Entra person: email, UPN or object ID."),
    ] = None,
) -> None:
    """Show what GitHub holds for each member next to what Entra has (read-only).

    Use it when a person doesn't match. It never changes how matching works: the hints it
    prints are for you, not for the tool.
    """
    snapshot = _snapshot(org, 50, False)
    for line in match_lines(
        explain(snapshot.desired, snapshot.actual), show_all=show_all, login=login, person=person
    ):
        typer.echo(line)
    skipped = sorted(set(snapshot.desired.orgs) ^ set(snapshot.actual.orgs))
    if skipped:
        typer.echo(
            f"Not compared (only read on one side, see the problems below): {', '.join(skipped)}"
        )
    _print_problems([*snapshot.desired.problems, *snapshot.actual.problems])


@app.command("status")
def status_command(org: OrgOption) -> None:
    """Show pending and failed invitations with their age (read-only)."""
    state = _github_orgs(allow_writes=False).fetch_actual(org)
    for line in status_lines(state, datetime.now(UTC)):
        typer.echo(line)
    _print_problems(state.problems)
