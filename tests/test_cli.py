from pathlib import Path

import pytest
from typer.testing import CliRunner

from ghprov import cli
from ghprov.identity.entra import EntraEmptyError
from ghprov.models import Problem, Severity

runner = CliRunner()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("TENANT_ID", "CLIENT_ID", "AUTH_METHOD", "CLIENT_SECRET", "CERTIFICATE_PATH"):
        monkeypatch.delenv(f"ENTRA_{name}", raising=False)
    monkeypatch.chdir(tmp_path)  # keep a developer's real .env out of the test


def test_missing_settings_are_listed_with_reasons() -> None:
    result = runner.invoke(cli.app, ["entra", "check", "--org", "org-a"])

    assert result.exit_code == 2
    assert "ENTRA_TENANT_ID: is required but not set" in result.output
    assert "ENTRA_CLIENT_ID: is required but not set" in result.output


def test_invalid_setting_explains_the_problem_without_echoing_the_value() -> None:
    result = runner.invoke(
        cli.app,
        ["entra", "check", "--org", "org-a"],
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

    monkeypatch.setattr(cli, "EntraSource", StubSource)
    monkeypatch.setattr(cli, "build_credential", lambda settings: object())
    monkeypatch.setattr(cli, "graph_token_provider", lambda credential: lambda: "tok")

    result = runner.invoke(
        cli.app,
        ["entra", "check", "--org", "org-a"],
        env={"ENTRA_TENANT_ID": "t", "ENTRA_CLIENT_ID": "c"},
    )

    assert result.exit_code == 2
    assert "malformed_group_name" in result.output
    assert "typo in gh-org-a-membres" in result.output
