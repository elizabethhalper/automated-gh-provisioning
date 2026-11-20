"""ghprov command line interface."""

from __future__ import annotations

from typing import Annotated

import typer
from pydantic import ValidationError

from ghprov.identity.auth import (
    ConfigError,
    EntraSettings,
    build_credential,
    graph_token_provider,
)
from ghprov.identity.entra import EntraEmptyError, EntraSource
from ghprov.identity.graph import GraphClient, GraphError
from ghprov.models import Severity

app = typer.Typer(no_args_is_help=True, help="Entra-driven GitHub org provisioning.")
entra_app = typer.Typer(no_args_is_help=True, help="Inspect the Entra identity source.")
app.add_typer(entra_app, name="entra")


def _format_config_errors(exc: ValidationError) -> str:
    """List each bad setting with its reason, without echoing values (they may be secrets)."""
    lines = ["Invalid configuration:"]
    for error in exc.errors():
        name = f"ENTRA_{str(error['loc'][0]).upper()}"
        reason = "is required but not set" if error["type"] == "missing" else error["msg"]
        lines.append(f"  - {name}: {reason}")
    return "\n".join(lines)


@entra_app.command("check")
def entra_check(
    org: Annotated[
        list[str],
        typer.Option(
            "--org",
            envvar="GHPROV_ORGS",
            help="GitHub org to manage. Repeat, or set GHPROV_ORGS (space separated).",
        ),
    ],
) -> None:
    """Read Entra groups and print what would be treated as desired state."""
    try:
        settings = EntraSettings()  # values come from the environment
        credential = build_credential(settings)
        client = GraphClient(graph_token_provider(credential))
        source = EntraSource(
            client,
            org,
            email_attribute=settings.email_attribute,
            include_guests=settings.include_guests,
            group_prefix=settings.group_prefix,
        )
        state = source.fetch_desired()
    except ValidationError as exc:
        typer.secho(_format_config_errors(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc
    except (ConfigError, GraphError, EntraEmptyError) as exc:
        typer.secho(f"Error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc

    for name, desired in sorted(state.orgs.items()):
        admins = sum(1 for role in desired.roles.values() if role == "admin")
        typer.echo(f"{name}: {len(desired.roles)} members ({admins} admins)")
        for slug, ids in sorted(desired.teams.items()):
            typer.echo(f"  team {slug}: {len(ids)}")

    colors = {
        Severity.ERROR: typer.colors.RED,
        Severity.WARNING: typer.colors.YELLOW,
        Severity.INFO: None,
    }
    for problem in state.problems:
        typer.secho(
            f"[{problem.severity}] {problem.code}: {problem.message}", fg=colors[problem.severity]
        )

    if any(p.severity == Severity.ERROR for p in state.problems):
        raise typer.Exit(1)
