"""ghprov command line interface."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from ghprov.config import load_settings
from ghprov.errors import GhprovError
from ghprov.github.app import GitHubAppClients, GitHubAppSettings
from ghprov.github.client import GitHubOrgs
from ghprov.identity.auth import EntraSettings, build_credential, graph_token_provider
from ghprov.identity.entra import EntraSource
from ghprov.identity.graph import GraphClient
from ghprov.models import Problem, Severity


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

OrgOption = Annotated[
    list[str],
    typer.Option(
        "--org",
        envvar="GHPROV_ORGS",
        help="GitHub org to manage. Repeat, or set GHPROV_ORGS (space separated).",
    ),
]


def _print_problems(problems: Sequence[Problem]) -> None:
    """Print every problem, and exit 1 if any is an error (the run is only partly usable)."""
    colors = {
        Severity.ERROR: typer.colors.RED,
        Severity.WARNING: typer.colors.YELLOW,
        Severity.INFO: None,
    }
    for problem in problems:
        typer.secho(
            f"[{problem.severity}] {problem.code}: {problem.message}", fg=colors[problem.severity]
        )
    if any(p.severity == Severity.ERROR for p in problems):
        raise typer.Exit(1)


@entra_app.command("check")
def entra_check(org: OrgOption) -> None:
    """Read Entra groups and print what would be treated as desired state."""
    settings = load_settings(EntraSettings)
    client = GraphClient(graph_token_provider(build_credential(settings)))
    state = EntraSource(
        client,
        org,
        email_attribute=settings.email_attribute,
        include_guests=settings.include_guests,
        group_prefix=settings.group_prefix,
    ).fetch_desired()

    for name, desired in sorted(state.orgs.items()):
        admins = sum(1 for role in desired.roles.values() if role == "admin")
        typer.echo(f"{name}: {len(desired.roles)} members ({admins} admins)")
        for slug, ids in sorted(desired.teams.items()):
            typer.echo(f"  team {slug}: {len(ids)}")

    _print_problems(state.problems)


@github_app.command("check")
def github_check(org: OrgOption) -> None:
    """Read each org through the GitHub App (read-only) and print what was found."""
    clients = GitHubAppClients.from_settings(load_settings(GitHubAppSettings))
    state = GitHubOrgs.from_app(clients).fetch_actual(org)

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
