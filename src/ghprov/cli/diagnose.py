"""The read-only commands: `check`, `match` and `status`."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated

import typer

from ghprov.cli import context, output
from ghprov.cli.options import OrgOption
from ghprov.diff.explain import explain
from ghprov.errors import GhprovError
from ghprov.models import Role
from ghprov.report import match_lines, status_lines


def _check_entra(orgs: Sequence[str]) -> bool:
    state = context.identity_source(orgs).fetch_desired()
    for name, desired in sorted(state.orgs.items()):
        admins = sum(1 for role in desired.roles.values() if role is Role.ADMIN)
        typer.echo(f"{name}: {len(desired.roles)} members ({admins} admins)")
        for slug, ids in sorted(desired.teams.items()):
            typer.echo(f"  team {slug}: {len(ids)}")
    return output.show_problems(state.problems)


def _check_github(orgs: Sequence[str]) -> bool:
    state = context.github_orgs(allow_writes=False).fetch_actual(orgs)
    for name, actual in sorted(state.orgs.items()):
        admins = sum(1 for role in actual.members.values() if role is Role.ADMIN)
        pending = sum(1 for invitation in actual.invitations if not invitation.failed)
        failed = len(actual.invitations) - pending
        typer.echo(
            f"{name}: {len(actual.members)} members ({admins} admins), "
            f"{pending} pending and {failed} failed invitations, {len(actual.teams)} teams, "
            f"SAML identities for {len(actual.member_identities)}/{len(actual.members)} members"
        )
    return output.show_problems(state.problems)


def _run_section(title: str, check: Callable[[Sequence[str]], bool], orgs: Sequence[str]) -> int:
    """Run one half of `check`. A failure here must not hide the other half's result."""
    typer.secho(f"{title}:", bold=True)
    try:
        return 1 if check(orgs) else 0
    except GhprovError as exc:
        output.show_error(exc)
        return exc.exit_code


def check(org: OrgOption) -> None:
    """Check access to Entra and to each GitHub org, and show what was read (read-only).

    Both are always checked, so one failure doesn't hide the other.
    """
    codes = [_run_section("Entra", _check_entra, org)]
    typer.echo()
    codes.append(_run_section("GitHub", _check_github, org))
    if max(codes):
        raise typer.Exit(max(codes))


def match(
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
    snapshot = context.snapshot(org, 50, False)
    for line in match_lines(
        explain(snapshot.desired, snapshot.actual), show_all=show_all, login=login, person=person
    ):
        typer.echo(line)
    skipped = sorted(set(snapshot.desired.orgs) ^ set(snapshot.actual.orgs))
    if skipped:
        typer.echo(
            f"Not compared (only read on one side, see the problems below): {', '.join(skipped)}"
        )
    output.print_problems([*snapshot.desired.problems, *snapshot.actual.problems])


def status(org: OrgOption) -> None:
    """Show pending and failed invitations with their age (read-only)."""
    state = context.github_orgs(allow_writes=False).fetch_actual(org)
    for line in status_lines(state, datetime.now(UTC)):
        typer.echo(line)
    output.print_problems(state.problems)
