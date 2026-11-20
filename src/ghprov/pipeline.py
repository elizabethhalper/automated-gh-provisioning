"""Runs the read side of every command: Entra, then GitHub, then the plan."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ghprov.diff.actions import Plan
from ghprov.diff.planner import PlanOptions, build_plan
from ghprov.github.base import OrgReader
from ghprov.identity.base import IdentitySource
from ghprov.models import ActualState, DesiredState, Problem


@dataclass(frozen=True)
class Snapshot:
    """Everything one run knows. `plan` and `apply` share it so they can't drift apart."""

    desired: DesiredState
    actual: ActualState
    plan: Plan

    @property
    def problems(self) -> list[Problem]:
        """Every problem from all three stages, in the order they were found."""
        return [*self.desired.problems, *self.actual.problems, *self.plan.problems]


def build_snapshot(
    identity: IdentitySource,
    github: OrgReader,
    orgs: Iterable[str],
    options: PlanOptions | None = None,
) -> Snapshot:
    """Read Entra, read GitHub (loading members for the teams Entra manages), then plan."""
    desired = identity.fetch_desired()
    managed_teams = {org: sorted(want.teams) for org, want in desired.orgs.items()}
    actual = github.fetch_actual(orgs, managed_teams)
    return Snapshot(desired, actual, build_plan(desired, actual, options))
