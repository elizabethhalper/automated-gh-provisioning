"""Structure checks for the workflow template.

They can't prove it runs, but they pin the safety rules. The file under test is the template in
src/workflowtemplates/. A live copy in .github/workflows/ should be identical to it.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).parent.parent / "src" / "workflowtemplates" / "provision.yml"


@pytest.fixture(scope="module")
def workflow() -> dict[str, Any]:
    loaded = yaml.safe_load(WORKFLOW.read_text())
    # PyYAML reads the bare key `on` as the boolean True.
    loaded["on"] = loaded.pop(True)
    assert isinstance(loaded, dict)
    return loaded


def commands(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


def test_scheduled_runs_only_plan(workflow: dict[str, Any]) -> None:
    assert "schedule" in workflow["on"]
    apply_job = workflow["jobs"]["apply"]
    condition = apply_job["if"]
    # Applying needs a manual start, the apply input, and actual changes to apply.
    assert "workflow_dispatch" in condition
    assert "inputs.apply" in condition
    assert "has_changes" in condition
    assert "schedule" not in condition
    assert workflow["on"]["workflow_dispatch"]["inputs"]["apply"]["default"] is False


def test_plan_job_is_read_only_and_apply_is_not(workflow: dict[str, Any]) -> None:
    plan_commands = commands(workflow["jobs"]["plan"])
    apply_commands = commands(workflow["jobs"]["apply"])

    assert "ghprov plan" in plan_commands
    assert "ghprov apply" not in plan_commands
    assert "ghprov apply" in apply_commands


def test_apply_waits_for_its_own_gated_environment(workflow: dict[str, Any]) -> None:
    jobs = workflow["jobs"]

    assert jobs["apply"]["needs"] == "plan"
    assert jobs["apply"]["environment"] == "provisioning-apply"
    assert jobs["plan"]["environment"] == "provisioning-plan"
    assert jobs["apply"]["environment"] != jobs["plan"]["environment"]


def test_apply_only_runs_the_plan_that_was_reviewed(workflow: dict[str, Any]) -> None:
    plan_job, apply_job = workflow["jobs"]["plan"], workflow["jobs"]["apply"]

    assert "plan_hash" in plan_job["outputs"]
    assert "--github-output" in commands(plan_job)
    apply_commands = commands(apply_job)
    assert "--expect-plan-hash" in apply_commands
    assert "--yes" in apply_commands
    apply_step = next(s for s in apply_job["steps"] if "ghprov apply" in str(s.get("run", "")))
    # The hash comes in through the environment, not by interpolating it into the shell command.
    assert apply_step["env"]["EXPECTED_PLAN_HASH"] == "${{ needs.plan.outputs.plan_hash }}"
    assert "${{" not in apply_step["run"]


def test_entra_login_and_run_hygiene(workflow: dict[str, Any]) -> None:
    assert workflow["permissions"]["id-token"] == "write"
    assert workflow["permissions"]["contents"] == "read"
    assert workflow["concurrency"]["group"] == "provision"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    for job in workflow["jobs"].values():
        assert any("uv sync --frozen" in str(s.get("run", "")) for s in job["steps"])


def test_the_audit_log_is_kept_even_when_apply_fails(workflow: dict[str, Any]) -> None:
    upload = next(
        s for s in workflow["jobs"]["apply"]["steps"] if "upload-artifact" in str(s.get("uses"))
    )

    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "audit.jsonl"


def test_secrets_are_not_hardcoded(workflow: dict[str, Any]) -> None:
    text = WORKFLOW.read_text()

    assert "secrets.GH_APP_PRIVATE_KEY" in text
    assert "BEGIN" not in text
