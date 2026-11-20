from datetime import UTC, datetime, timedelta

from ghprov.apply.audit import AuditLog
from ghprov.apply.engine import ApplyResult
from ghprov.diff.actions import InviteAction, Plan
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredState,
    Invitation,
    Problem,
    Role,
    Severity,
)
from ghprov.pipeline import Snapshot
from ghprov.report import (
    action_line,
    has_errors,
    plan_json,
    plan_summary_line,
    problem_line,
    sort_problems,
    status_lines,
    summary_markdown,
)

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def invite(email: str, org: str = "org-a") -> InviteAction:
    return InviteAction(
        org=org,
        person_id=email.split("@")[0],
        email=email,
        role=Role.MEMBER,
        team_slugs=("platform",),
        team_ids=(7,),
        reason="not a member of the org",
    )


def snapshot(plan: Plan, problems: list[Problem] | None = None) -> Snapshot:
    return Snapshot(DesiredState(problems=problems or []), ActualState(), plan)


def problem(severity: Severity, code: str, org: str | None = None) -> Problem:
    return Problem(severity=severity, code=code, message=f"{code} message", org=org)


def test_plan_lines_and_summary() -> None:
    plan = Plan(actions=[invite("jane@corp.com"), invite("sam@corp.com", org="org-b")])

    assert action_line(plan.actions[0]).startswith("org-a")
    assert "+ invite jane@corp.com as member, teams: platform" in action_line(plan.actions[0])
    summary = plan_summary_line(plan)
    assert "2 action(s) (2 invite)" in summary
    assert plan.digest() in summary
    assert plan_summary_line(Plan()) == "Plan: nothing to do."


def test_problems_are_sorted_errors_first_and_stay_stable() -> None:
    problems = [
        problem(Severity.INFO, "i1"),
        problem(Severity.ERROR, "e1", "org-a"),
        problem(Severity.WARNING, "w1"),
        problem(Severity.ERROR, "e2"),
        problem(Severity.INFO, "i2"),
    ]

    assert [p.code for p in sort_problems(problems)] == ["e1", "e2", "w1", "i1", "i2"]
    assert has_errors(problems)
    assert not has_errors([problem(Severity.WARNING, "w")])
    assert problem_line(problems[1]) == "[error] org-a: e1: e1 message"
    assert problem_line(problems[2]) == "[warning] w1: w1 message"


def test_plan_json_has_the_hash_actions_and_all_problems() -> None:
    plan = Plan(actions=[invite("jane@corp.com")])
    result = plan_json(snapshot(plan, [problem(Severity.INFO, "from-entra")]))

    assert result["plan_hash"] == plan.digest()
    assert result["counts"] == {"invite": 1}
    assert result["actions"][0]["email"] == "jane@corp.com"
    assert result["actions"][0]["kind"] == "invite"
    assert [p["code"] for p in result["problems"]] == ["from-entra"]


def test_markdown_summary_for_an_empty_and_a_real_plan() -> None:
    assert "**Nothing to do.**" in summary_markdown(snapshot(Plan()))

    text = summary_markdown(
        snapshot(
            Plan(actions=[invite("jane@corp.com")]), [problem(Severity.ERROR, "boom", "org-a")]
        )
    )

    assert "**1 action(s)**: 1 invite." in text
    assert "| org-a | invite jane@corp.com as member, teams: platform" in text
    assert "**error** org-a: boom: boom message" in text


def test_markdown_summary_truncates_long_lists_and_escapes_pipes() -> None:
    plan = Plan(actions=[invite(f"user{i}@corp.com") for i in range(150)])
    problems = [
        Problem(severity=Severity.WARNING, code=f"w{i}", message="a | b") for i in range(80)
    ]

    text = summary_markdown(snapshot(plan, problems))

    assert "Showing 100 of 150 actions" in text
    assert "Showing 50 of 80 problems" in text
    assert "a \\| b" in text
    assert "user149@corp.com" not in text


def test_markdown_summary_includes_apply_results() -> None:
    plan = Plan(actions=[invite("jane@corp.com")])
    applied = ApplyResult()
    audit = AuditLog(clock=lambda: NOW)
    applied.entries.append(audit.record(plan.actions[0], "failed", "403"))

    text = summary_markdown(snapshot(plan), applied)

    assert "## Apply result" in text
    assert "1 failed" in text
    assert "action_failed" in text


def test_status_shows_invitation_ages_and_failures() -> None:
    state = ActualState(
        orgs={
            "org-a": ActualOrg(
                invitations=[
                    Invitation(
                        id=1,
                        email="old@corp.com",
                        role=Role.MEMBER,
                        created_at=NOW - timedelta(days=5),
                    ),
                    Invitation(
                        id=2,
                        email="new@corp.com",
                        role=Role.ADMIN,
                        created_at=NOW - timedelta(days=1),
                    ),
                    Invitation(
                        id=3,
                        email="gone@corp.com",
                        failed=True,
                        failed_reason="expired",
                        created_at=None,
                    ),
                ]
            ),
            "org-b": ActualOrg(),
        }
    )

    lines = status_lines(state, NOW)

    assert lines[0] == "org-a: 2 pending (oldest 5d), 1 failed"
    assert any("pending" in line and "old@corp.com" in line and "5d" in line for line in lines)
    assert any("new@corp.com" in line and "admin" in line and "1d" in line for line in lines)
    assert any("failed (expired)" in line and "age unknown" in line for line in lines)
    assert "org-b: 0 pending, 0 failed" in lines
