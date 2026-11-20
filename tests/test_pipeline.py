from collections.abc import Iterable, Mapping

from ghprov.diff.actions import InviteAction
from ghprov.diff.planner import PlanOptions
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Person,
    Problem,
    Role,
    Severity,
)
from ghprov.pipeline import build_snapshot


class FakeIdentity:
    def __init__(self, state: DesiredState) -> None:
        self.state = state

    def fetch_desired(self) -> DesiredState:
        return self.state


class FakeReader:
    def __init__(self, state: ActualState) -> None:
        self.state = state
        self.calls: list[tuple[list[str], dict[str, list[str]]]] = []

    def fetch_actual(
        self, orgs: Iterable[str], managed_teams: Mapping[str, Iterable[str]] | None = None
    ) -> ActualState:
        self.calls.append(
            (list(orgs), {org: list(slugs) for org, slugs in (managed_teams or {}).items()})
        )
        return self.state


def problem(code: str) -> Problem:
    return Problem(severity=Severity.INFO, code=code, message=code)


def test_snapshot_reads_both_sides_and_builds_the_plan() -> None:
    jane = Person(id="jane", email="jane@corp.com", user_principal_name="jane@corp")
    desired = DesiredState(
        people={"jane": jane},
        orgs={
            "org-a": DesiredOrg(
                roles={"jane": Role.MEMBER},
                teams={"sre": frozenset({"jane"}), "platform": frozenset({"jane"})},
            )
        },
        problems=[problem("from-entra")],
    )
    actual = ActualState(orgs={"org-a": ActualOrg()}, problems=[problem("from-github")])
    reader = FakeReader(actual)

    snapshot = build_snapshot(
        FakeIdentity(desired), reader, ["org-a", "org-b"], PlanOptions(max_invites_per_org=None)
    )

    # GitHub is asked for every configured org, and for the members of the teams Entra manages.
    assert reader.calls == [(["org-a", "org-b"], {"org-a": ["platform", "sre"]})]
    assert [type(a) for a in snapshot.plan.actions] == [InviteAction]
    assert snapshot.desired is desired
    assert snapshot.actual is actual


def test_problems_from_all_three_stages_are_combined_in_order() -> None:
    desired = DesiredState(
        people={"jane": Person(id="jane", email=None, user_principal_name="jane@corp")},
        orgs={"org-a": DesiredOrg(roles={"jane": Role.MEMBER})},
        problems=[problem("from-entra")],
    )
    actual = ActualState(orgs={"org-a": ActualOrg()}, problems=[problem("from-github")])

    snapshot = build_snapshot(FakeIdentity(desired), FakeReader(actual), ["org-a"])

    assert [p.code for p in snapshot.problems] == [
        "from-entra",
        "from-github",
        "cannot_invite_no_email",
    ]
