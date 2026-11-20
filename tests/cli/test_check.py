import pytest
from typer.testing import CliRunner

from ghprov.cli import app, context
from ghprov.github.app import GitHubAppClients
from ghprov.github.client import GitHubOrgs
from ghprov.identity.entra import EntraEmptyError
from ghprov.identity.graph import GraphError
from ghprov.models import (
    ActualOrg,
    ActualState,
    ActualTeam,
    DesiredState,
    Invitation,
    MemberIdentity,
    Problem,
    Role,
    Severity,
)

runner = CliRunner()


def test_missing_settings_are_listed_with_reasons() -> None:
    result = runner.invoke(app, ["check", "--org", "org-a"])

    assert result.exit_code == 2
    assert "ENTRA_TENANT_ID: is required but not set" in result.output
    assert "ENTRA_CLIENT_ID: is required but not set" in result.output
    assert "GH_APP_ID: is required but not set" in result.output  # GitHub is checked as well


def test_invalid_setting_explains_the_problem_without_echoing_the_value() -> None:
    result = runner.invoke(
        app,
        ["check", "--org", "org-a"],
        env={
            "ENTRA_TENANT_ID": "t",
            "ENTRA_CLIENT_ID": "c",
            "ENTRA_AUTH_METHOD": "hunter2-not-a-method",
        },
    )

    assert result.exit_code == 2
    assert "ENTRA_AUTH_METHOD" in result.output
    assert "Input should be" in result.output
    assert "hunter2" not in result.output


def test_empty_result_prints_the_full_explanation(monkeypatch: pytest.MonkeyPatch) -> None:
    problem = Problem(
        severity=Severity.ERROR, code="malformed_group_name", message="typo in gh-org-a-membres"
    )

    class StubSource:
        def __init__(self, *args: object, **kwargs: object) -> None: ...

        def fetch_desired(self) -> None:
            raise EntraEmptyError(
                "No manageable orgs found.\nProblems found:\n  - [error] malformed_group_name: "
                "typo in gh-org-a-membres",
                [problem],
            )

    monkeypatch.setattr(context, "EntraSource", StubSource)
    monkeypatch.setattr(context, "build_credential", lambda settings: object())
    monkeypatch.setattr(context, "graph_token_provider", lambda credential: lambda: "tok")

    result = runner.invoke(
        app,
        ["check", "--org", "org-a"],
        env={"ENTRA_TENANT_ID": "t", "ENTRA_CLIENT_ID": "c"},
    )

    assert result.exit_code == 2
    assert "malformed_group_name" in result.output
    assert "typo in gh-org-a-membres" in result.output


def stub_failing_source(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    class StubSource:
        def __init__(self, *args: object, **kwargs: object) -> None: ...

        def fetch_desired(self) -> None:
            raise error

    monkeypatch.setattr(context, "EntraSource", StubSource)
    monkeypatch.setattr(context, "build_credential", lambda settings: object())
    monkeypatch.setattr(context, "graph_token_provider", lambda credential: lambda: "tok")


ENV = {"ENTRA_TENANT_ID": "t", "ENTRA_CLIENT_ID": "c"}


def test_any_ghprov_error_is_reported_once_with_its_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_failing_source(monkeypatch, GraphError("boom", status=500).add_context("reading group g"))

    result = runner.invoke(app, ["check", "--org", "org-a"], env=ENV)

    assert result.exit_code == 2
    assert "Error: reading group g: boom" in result.output
    assert "Traceback" not in result.output


def test_unexpected_exceptions_are_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_failing_source(monkeypatch, RuntimeError("a real bug"))

    result = runner.invoke(app, ["check", "--org", "org-a"], env=ENV)

    assert isinstance(result.exception, RuntimeError)
    assert result.exit_code != 2


GITHUB_ENV = {"GH_APP_ID": "1", "GH_APP_PRIVATE_KEY": "unused"}


def stub_github(monkeypatch: pytest.MonkeyPatch) -> None:
    state = ActualState(
        orgs={
            "org-a": ActualOrg(
                members={"jane": Role.MEMBER, "sam": Role.ADMIN},
                member_identities={"jane": MemberIdentity(name_id="jane@corp.com")},
                invitations=[
                    Invitation(id=1, email="a@corp.com"),
                    Invitation(id=2, email="b@corp.com", failed=True),
                ],
                teams={"platform": ActualTeam(id=7, slug="platform")},
            )
        },
        problems=[
            Problem(
                severity=Severity.ERROR,
                code="app_not_installed",
                message="Org 'org-b' was not read",
                org="org-b",
            )
        ],
    )

    class StubOrgs:
        def fetch_actual(self, orgs: object) -> ActualState:
            return state

    monkeypatch.setattr(GitHubAppClients, "from_settings", lambda settings: object())
    monkeypatch.setattr(GitHubOrgs, "from_app", lambda clients, **kwargs: StubOrgs())


def test_check_prints_the_github_summary_and_exits_1_on_org_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class StubSource:
        def fetch_desired(self) -> DesiredState:
            return DesiredState()

    stub_github(monkeypatch)
    monkeypatch.setattr(context, "identity_source", lambda orgs: StubSource())

    result = runner.invoke(app, ["check", "--org", "org-a"], env=GITHUB_ENV)

    assert result.exit_code == 1
    assert (
        "org-a: 2 members (1 admins), 1 pending and 1 failed invitations, 1 teams, "
        "SAML identities for 1/2 members"
    ) in result.output
    assert "[error] org-b: app_not_installed" in result.output


def test_a_failing_entra_check_does_not_hide_the_github_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_github(monkeypatch)

    result = runner.invoke(app, ["check", "--org", "org-a"], env=GITHUB_ENV)  # no Entra settings

    assert result.exit_code == 2
    assert "ENTRA_TENANT_ID: is required but not set" in result.output
    assert "org-a: 2 members (1 admins)" in result.output
