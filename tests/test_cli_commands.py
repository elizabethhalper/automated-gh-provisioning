import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ghprov import cli
from ghprov.github.errors import GitHubAuthError, WriteDisabledError
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Person,
    Problem,
    Role,
    Severity,
)

runner = CliRunner()


def people(*names: str) -> dict[str, Person]:
    return {
        n: Person(id=n, email=f"{n}@corp.com", user_principal_name=f"{n}@corp.onmicrosoft.com")
        for n in names
    }


class FakeGitHub:
    """Stands in for GitHubOrgs: reads return the given state, writes are recorded."""

    def __init__(
        self,
        actual: ActualState,
        allow_writes: bool,
        writes: list[tuple[str, ...]],
        fail_on: str | None,
    ) -> None:
        self._actual = actual
        self._allow_writes = allow_writes
        self._writes = writes
        self._fail_on = fail_on

    def fetch_actual(
        self, orgs: Iterable[str], managed_teams: Mapping[str, Iterable[str]] | None = None
    ) -> ActualState:
        return self._actual

    def invite(
        self, org: str, *, email: str, role: Role, team_ids: Sequence[int] = ()
    ) -> Invitation:
        if not self._allow_writes:
            raise WriteDisabledError("read-only")
        self._writes.append(("invite", org, email))
        if email == self._fail_on:
            raise GitHubAuthError("403: check the App permission")
        return Invitation(id=len(self._writes), email=email, role=role)

    def set_role(self, org: str, login: str, role: Role) -> None:
        raise AssertionError("not used")

    def add_to_team(self, org: str, team_slug: str, login: str) -> None:
        raise AssertionError("not used")


class World:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        names: tuple[str, ...] = ("jane", "sam"),
        actual_problems: list[Problem] | None = None,
        fail_on: str | None = None,
    ) -> None:
        desired = DesiredState(
            people=people(*names),
            orgs={"org-a": DesiredOrg(roles={n: Role.MEMBER for n in names})},
        )
        actual = ActualState(orgs={"org-a": ActualOrg()}, problems=actual_problems or [])
        self.writes: list[tuple[str, ...]] = []
        self.write_clients: list[bool] = []

        class Identity:
            def fetch_desired(self) -> DesiredState:
                return desired

        def github(*, allow_writes: bool) -> FakeGitHub:
            self.write_clients.append(allow_writes)
            return FakeGitHub(actual, allow_writes, self.writes, fail_on)

        monkeypatch.setattr(cli, "_identity_source", lambda orgs: Identity())
        monkeypatch.setattr(cli, "_github_orgs", github)


ARGS = ["--org", "org-a"]


def plan_hash(output: str) -> str:
    return output.split("Plan hash: ")[1].split()[0]


# ---- plan -----------------------------------------------------------------------------


def test_plan_prints_the_plan_and_never_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)

    result = runner.invoke(cli.app, ["plan", *ARGS])

    assert result.exit_code == 0
    assert "invite jane@corp.com as member" in result.output
    assert "invite sam@corp.com as member" in result.output
    assert "Plan: 2 action(s) (2 invite)" in result.output
    assert world.writes == []
    assert world.write_clients == [False]


def test_plan_writes_json_summary_and_github_outputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    World(monkeypatch)
    out = tmp_path / "out"
    summary = tmp_path / "summary.md"
    summary.write_text("existing\n")

    result = runner.invoke(
        cli.app,
        [
            "plan",
            *ARGS,
            "--json",
            str(tmp_path / "plan.json"),
            "--summary",
            str(summary),
            "--github-output",
            str(out),
        ],
    )

    assert result.exit_code == 0
    digest = plan_hash(result.output)
    data = json.loads((tmp_path / "plan.json").read_text())
    assert data["plan_hash"] == digest
    assert len(data["actions"]) == 2
    assert summary.read_text().startswith("existing\n")  # appended, not overwritten
    assert "## GitHub provisioning plan" in summary.read_text()
    assert out.read_text().splitlines() == [
        "has_changes=true",
        f"plan_hash={digest}",
        "action_count=2",
    ]


def test_plan_reports_no_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    World(monkeypatch, names=())
    out = tmp_path / "out"

    result = runner.invoke(cli.app, ["plan", *ARGS, "--github-output", str(out)])

    assert result.exit_code == 0
    assert "Plan: nothing to do." in result.output
    assert "has_changes=false" in out.read_text()


def test_plan_still_prints_everything_but_exits_1_when_an_org_could_not_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = Problem(severity=Severity.ERROR, code="read_failed", message="org-b broke", org="org-b")
    World(monkeypatch, actual_problems=[error])

    result = runner.invoke(cli.app, ["plan", *ARGS])

    assert result.exit_code == 1
    assert "Plan: 2 action(s)" in result.output
    assert "[error] org-b: read_failed: org-b broke" in result.output


def test_max_invites_per_org_option_defers_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    World(monkeypatch, names=("amy", "bob", "cat"))

    result = runner.invoke(cli.app, ["plan", *ARGS, "--max-invites-per-org", "1"])

    assert "Plan: 1 action(s)" in result.output
    assert "2 invitation(s) deferred" in result.output


# ---- apply ----------------------------------------------------------------------------


def test_apply_writes_only_with_a_write_enabled_client_and_audits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch)
    audit = tmp_path / "audit.jsonl"
    summary = tmp_path / "summary.md"

    result = runner.invoke(
        cli.app,
        ["apply", *ARGS, "--yes", "--audit-log", str(audit), "--summary", str(summary)],
    )

    assert result.exit_code == 0
    assert world.writes == [
        ("invite", "org-a", "jane@corp.com"),
        ("invite", "org-a", "sam@corp.com"),
    ]
    assert world.write_clients == [False, True]  # read with a read-only client, then write
    assert "Applied: 2 ok." in result.output
    assert len(audit.read_text().splitlines()) == 2
    assert "## Apply result" in summary.read_text()


def test_apply_asks_for_confirmation_and_stops_on_no(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)

    result = runner.invoke(cli.app, ["apply", *ARGS], input="n\n")

    assert result.exit_code == 1
    assert "Apply 2 action(s)?" in result.output
    assert world.writes == []
    assert world.write_clients == [False]  # a write client was never even created


def test_apply_confirms_then_writes_on_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)

    result = runner.invoke(cli.app, ["apply", *ARGS], input="y\n")

    assert result.exit_code == 0
    assert len(world.writes) == 2


def test_apply_with_the_reviewed_hash_proceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)
    reviewed = plan_hash(runner.invoke(cli.app, ["plan", *ARGS]).output)

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes", "--expect-plan-hash", reviewed])

    assert result.exit_code == 0
    assert len(world.writes) == 2


def test_apply_refuses_a_plan_that_changed_since_review(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes", "--expect-plan-hash", "0" * 64])

    assert result.exit_code == 2
    assert "changed since it was reviewed" in result.output
    assert "nothing was applied" in result.output
    assert world.writes == []
    assert world.write_clients == [False]


def test_apply_refuses_a_plan_over_the_action_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, names=("a", "b", "c"))

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes", "--max-actions", "2"])

    assert result.exit_code == 2
    assert "3 actions, more than the limit of 2" in result.output
    assert world.writes == []


def test_a_max_actions_of_zero_means_no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, names=("a", "b", "c"))

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes", "--max-actions", "0"])

    assert result.exit_code == 0
    assert len(world.writes) == 3


def test_the_action_limit_can_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, names=("a", "b", "c"))

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes"], env={"GHPROV_MAX_ACTIONS": "1"})

    assert result.exit_code == 2
    assert world.writes == []


def test_apply_with_nothing_to_do_does_not_create_a_write_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(monkeypatch, names=())

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes"])

    assert result.exit_code == 0
    assert "Nothing to apply." in result.output
    assert world.write_clients == [False]


def test_a_failed_action_is_reported_and_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch, fail_on="jane@corp.com")

    result = runner.invoke(cli.app, ["apply", *ARGS, "--yes"])

    assert result.exit_code == 1
    assert "Applied: 1 failed, 1 not_attempted." in result.output
    assert "action_failed" in result.output
    assert "1 later action(s) in this org were not attempted" in result.output
    assert len(world.writes) == 1


# ---- status ---------------------------------------------------------------------------


def test_status_lists_invitations_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)
    actual = ActualState(
        orgs={"org-a": ActualOrg(invitations=[Invitation(id=1, email="jane@corp.com")])}
    )
    monkeypatch.setattr(
        cli, "_github_orgs", lambda *, allow_writes: FakeGitHub(actual, allow_writes, [], None)
    )

    result = runner.invoke(cli.app, ["status", *ARGS])

    assert result.exit_code == 0
    assert "org-a: 1 pending, 0 failed" in result.output
    assert "jane@corp.com" in result.output
    assert world.writes == []


# ---- match ----------------------------------------------------------------------------


def install_match(
    monkeypatch: pytest.MonkeyPatch, problems: list[Problem] | None = None
) -> list[bool]:
    desired = DesiredState(
        people=people("jane", "sam"),
        orgs={
            "org-a": DesiredOrg(roles={"jane": Role.MEMBER, "sam": Role.MEMBER}),
            "org-only-entra": DesiredOrg(roles={"jane": Role.MEMBER}),
        },
    )
    actual = ActualState(
        orgs={
            "org-a": ActualOrg(
                members={"jane-gh": Role.MEMBER, "sam-gh": Role.MEMBER},
                member_identities={
                    "jane-gh": MemberIdentity(name_id="jane@corp.com"),
                    "sam-gh": MemberIdentity(name_id="E1002"),
                },
            )
        },
        problems=problems or [],
    )
    write_clients: list[bool] = []

    class Identity:
        def fetch_desired(self) -> DesiredState:
            return desired

    def github(*, allow_writes: bool) -> FakeGitHub:
        write_clients.append(allow_writes)
        return FakeGitHub(actual, allow_writes, [], None)

    monkeypatch.setattr(cli, "_identity_source", lambda orgs: Identity())
    monkeypatch.setattr(cli, "_github_orgs", github)
    return write_clients


def test_match_shows_both_sides_and_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    write_clients = install_match(monkeypatch)

    result = runner.invoke(cli.app, ["match", *ARGS])

    assert result.exit_code == 0
    assert "org-a: 2 GitHub member(s), 2 with a linked SAML identity, 1 matched" in result.output
    assert "sam-gh (member): not matched" in result.output
    assert "GitHub holds: NameID=e1002" in result.output
    assert "sam@corp.com (wanted as member): not matched" in result.output
    assert "None of the values is email-like" in result.output
    assert "jane-gh (member): matched" not in result.output
    assert write_clients == [False]


def test_match_all_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    install_match(monkeypatch)

    everything = runner.invoke(cli.app, ["match", *ARGS, "--all"])
    only_jane = runner.invoke(cli.app, ["match", *ARGS, "--login", "jane-gh"])
    only_sam = runner.invoke(cli.app, ["match", *ARGS, "--person", "sam@corp.com"])

    assert "jane-gh (member): matched to jane@corp.onmicrosoft.com" in everything.output
    assert "sam-gh" in everything.output
    assert "jane-gh (member): matched" in only_jane.output
    assert "sam-gh" not in only_jane.output
    # sam-gh's identifier (an opaque ID) shares no name with sam@corp.com, so it isn't a candidate
    assert "sam@corp.com (wanted as member): not matched" in only_sam.output
    assert "sam-gh" not in only_sam.output
    assert "jane-gh" not in only_sam.output


def test_match_names_orgs_it_could_not_compare_and_exits_1_on_read_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = Problem(severity=Severity.ERROR, code="read_failed", message="org-x broke", org="org-x")
    install_match(monkeypatch, [error])

    result = runner.invoke(cli.app, ["match", *ARGS])

    assert result.exit_code == 1
    assert "Not compared (only read on one side" in result.output
    assert "org-only-entra" in result.output
    assert "[error] org-x: read_failed: org-x broke" in result.output
    assert "org-a: 2 GitHub member(s)" in result.output  # the healthy org is still explained


# ---- the org list ---------------------------------------------------------------------


class OrgRecorder:
    """Captures the orgs each stage was asked to read, and counts how often it was called."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entra: list[list[str]] = []
        self.github: list[list[str]] = []
        recorder = self

        class Identity:
            def fetch_desired(self) -> DesiredState:
                return DesiredState()

        class GitHub:
            def fetch_actual(
                self, orgs: Iterable[str], managed_teams: Mapping[str, Iterable[str]] | None = None
            ) -> ActualState:
                recorder.github.append(list(orgs))
                return ActualState()

        def identity(orgs: Sequence[str]) -> Identity:
            self.entra.append(list(orgs))
            return Identity()

        monkeypatch.setattr(cli, "_identity_source", identity)
        monkeypatch.setattr(cli, "_github_orgs", lambda *, allow_writes: GitHub())


@pytest.mark.parametrize(
    "value",
    ["org-a org-b", "org-a,org-b", "org-a, org-b", "org-a,org-b,", "ORG-A, Org-B , org-a"],
)
def test_the_org_variable_accepts_spaces_and_commas(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    seen = OrgRecorder(monkeypatch)

    result = runner.invoke(cli.app, ["plan"], env={"GHPROV_ORGS": value})

    assert result.exit_code == 0
    assert seen.entra == [["org-a", "org-b"]]
    assert seen.github == [["org-a", "org-b"]]


def test_repeated_flags_may_themselves_contain_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = OrgRecorder(monkeypatch)

    result = runner.invoke(cli.app, ["plan", "--org", "org-a,org-b", "--org", "org-c"])

    assert result.exit_code == 0
    assert seen.entra == [["org-a", "org-b", "org-c"]]


@pytest.mark.parametrize("command", ["plan", "apply", "status", "match"])
def test_a_bad_org_list_stops_every_command_before_anything_is_read(
    monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    seen = OrgRecorder(monkeypatch)

    result = runner.invoke(
        cli.app, [command], env={"GHPROV_ORGS": "org-a;org-b https://github.com/org-c"}
    )

    assert result.exit_code == 2
    assert "Error: Invalid org name(s): 'org-a;org-b', 'https://github.com/org-c'" in result.output
    assert "separate several orgs with spaces or commas" in result.output
    assert seen.entra == []
    assert seen.github == []


def test_a_blank_org_list_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = OrgRecorder(monkeypatch)

    result = runner.invoke(cli.app, ["plan"], env={"GHPROV_ORGS": " , "})

    assert result.exit_code == 2
    assert "No orgs configured" in result.output
    assert seen.entra == []


def test_a_bad_org_never_reaches_a_write(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(monkeypatch)

    result = runner.invoke(cli.app, ["apply", "--yes"], env={"GHPROV_ORGS": "org-a,org_b"})

    assert result.exit_code == 2
    assert world.writes == []
    assert world.write_clients == []
