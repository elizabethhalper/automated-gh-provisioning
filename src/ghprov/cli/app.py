"""The ghprov app: its commands and the one place expected failures become exit codes."""

from __future__ import annotations

from typing import Any

import typer
from typer.core import TyperGroup

from ghprov.cli import diagnose, output, provision
from ghprov.errors import GhprovError


class ErrorBoundaryGroup(TyperGroup):
    """The one place expected failures become a message and an exit code.

    Commands don't catch GhprovError themselves (`check` is the one exception, because it must
    report two systems independently). Anything that isn't a GhprovError is a bug and keeps its
    traceback.
    """

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().invoke(*args, **kwargs)
        except GhprovError as exc:
            output.show_error(exc)
            raise typer.Exit(exc.exit_code) from exc


app = typer.Typer(
    cls=ErrorBoundaryGroup, no_args_is_help=True, help="Entra-driven GitHub org provisioning."
)
app.command("check")(diagnose.check)
app.command("plan")(provision.plan)
app.command("apply")(provision.apply)
app.command("match")(diagnose.match)
app.command("status")(diagnose.status)
