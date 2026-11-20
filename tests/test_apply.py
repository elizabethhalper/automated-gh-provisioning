import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghprov.apply.audit import AuditLog
from ghprov.apply.engine import (
    ApplyResult,
    PlanChangedError,
    TooManyActionsError,
    apply_plan,
    ensure_expected_plan,
    ensure_within_cap,
)
from ghprov.diff.actions import AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.errors import GhprovError
from ghprov.github.errors import (
    GitHubAuthError,
    GitHubRateLimitError,
    GitHubValidationError,
    WriteDisabledError,
)
from ghprov.models import Invitation, Problem, Role, Severity

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def invite(org: str, email: str, *, team_ids: tuple[int, ...] = ()) -> InviteAction:
    return InviteAction(
        org=org,
        person_id=email.split("@")[0],
        email=email,
        role=Role.MEMBER,
        team_ids=team_ids,
        reason="not a member of the org",
    )


def add_to_team(org: str, login: str, slug: str = "platform") -> AddToTeamAction:
    return AddToTeamAction(org=org, person_id=login, login=login, team_slug=slug, reason="r")


def set_role(org: str, login: str) -> SetRoleAction:
    return SetRoleAction(
        org=org,
        person_id=login,
        login=login,
        role=Role.ADMIN,
        current_role=Role.MEMBER,
        reason="r",
    )


class FakeWriter:
    """Records writes. `fail` maps (method, target) to the exception to raise."""

    def __init__(self, fail: dict[tuple[str, str], Exception] | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fail = fail or {}
        self._next_id = 1

    def _maybe_fail(self, method: str, target: str) -> None:
        if (method, target) in self.fail:
            raise self.fail[(method, target)]

    def invite(
        self, org: str, *, email: str, role: Role, team_ids: Sequence[int] = ()
    ) -> Invitation:
        self.calls.append(("invite", org, email, str(role), str(list(team_ids))))
        self._maybe_fail("invite", email)
        self._next_id += 1
        return Invitation(id=self._next_id, email=email, role=role)

    def set_role(self, org: str, login: str, role: Role) -> None:
        self.calls.append(("set_role", org, login, str(role)))
        self._maybe_fail("set_role", login)

    def add_to_team(self, org: str, team_slug: str, login: str) -> None:
        self.calls.append(("add_to_team", org, team_slug, login))
        self._maybe_fail("add_to_team", login)


def run(plan: Plan, writer: FakeWriter, max_actions: int | None = 100) -> ApplyResult:
    audit = AuditLog(clock=lambda: NOW)
    return apply_plan(plan, writer, audit, max_actions=max_actions)


def test_every_action_type_is_executed_in_plan_order_and_recorded() -> None:
    plan = Plan(
        actions=[
            invite("org-a", "jane@corp.com", team_ids=(7, 8)),
            set_role("org-a", "sam-gh"),
            add_to_team("org-b", "kim-gh"),
        ]
    )
    writer = FakeWriter()

    result = run(plan, writer)

    assert writer.calls == [
        ("invite", "org-a", "jane@corp.com", "member", "[7, 8]"),
        ("set_role", "org-a", "sam-gh", "admin"),
        ("add_to_team", "org-b", "platform", "kim-gh"),
    ]
    assert result.counts() == {"ok": 3}
    assert [e.target for e in result.entries] == ["jane@corp.com", "sam-gh", "kim-gh -> platform"]
    assert result.entries[0].detail == "invitation 2"
    assert not result.has_failures
    assert result.problems() == []


def test_already_a_member_is_a_skip_not_a_failure() -> None:
    error = GitHubValidationError(
        "POST /orgs/org-a/invitations returned 422",
        details=["Invitee is already a part of this organization"],
    )
    writer = FakeWriter({("invite", "jane@corp.com"): error})

    result = run(
        Plan(actions=[invite("org-a", "jane@corp.com"), invite("org-a", "sam@corp.com")]), writer
    )

    assert result.counts() == {"skipped": 1, "ok": 1}
    assert result.entries[0].detail == "already a member"
    assert not result.has_failures  # and the next action in the same org still ran
    assert len(writer.calls) == 2


def test_other_validation_errors_are_failures() -> None:
    error = GitHubValidationError("422", details=["Invitation limit reached"])
    writer = FakeWriter({("invite", "jane@corp.com"): error})

    result = run(Plan(actions=[invite("org-a", "jane@corp.com")]), writer)

    assert result.counts() == {"failed": 1}


def test_a_failure_stops_that_org_but_other_orgs_carry_on() -> None:
    plan = Plan(
        actions=[
            invite("org-a", "a1@corp.com"),
            invite("org-a", "a2@corp.com"),
            add_to_team("org-a", "a3"),
            invite("org-b", "b1@corp.com"),
        ]
    )
    rate_limit = GitHubRateLimitError("hit the limit", retry_after=60.0, status=403)
    writer = FakeWriter({("invite", "a2@corp.com"): rate_limit})

    result = run(plan, writer)

    assert [e.result for e in result.entries] == ["ok", "failed", "not_attempted", "ok"]
    assert [call[2] for call in writer.calls] == ["a1@corp.com", "a2@corp.com", "b1@corp.com"]
    assert "hit the limit" in (result.entries[1].detail or "")
    (problem,) = result.problems()
    assert problem.severity is Severity.ERROR
    assert problem.code == "action_failed"
    assert problem.org == "org-a"
    assert "1 later action(s) in this org were not attempted" in problem.message


def test_any_ghprov_error_counts_as_a_failure_for_its_org() -> None:
    writer = FakeWriter({("add_to_team", "kim"): GitHubAuthError("403: check the permission")})

    result = run(Plan(actions=[add_to_team("org-a", "kim"), add_to_team("org-a", "lee")]), writer)

    assert result.counts() == {"failed": 1, "not_attempted": 1}


def test_a_read_only_client_is_a_programming_error_not_a_failure() -> None:
    writer = FakeWriter({("invite", "jane@corp.com"): WriteDisabledError("read-only")})

    with pytest.raises(WriteDisabledError):
        run(Plan(actions=[invite("org-a", "jane@corp.com")]), writer)


def test_unexpected_exceptions_are_bugs_and_propagate() -> None:
    writer = FakeWriter({("invite", "jane@corp.com"): RuntimeError("bug")})

    with pytest.raises(RuntimeError):
        run(Plan(actions=[invite("org-a", "jane@corp.com")]), writer)


# ---- safety checks --------------------------------------------------------------------


def test_the_circuit_breaker_trips_before_any_write() -> None:
    plan = Plan(actions=[invite("org-a", f"u{i}@corp.com") for i in range(3)])
    writer = FakeWriter()

    with pytest.raises(
        TooManyActionsError, match=r"3 actions, more than the limit of 2.*--max-actions"
    ):
        run(plan, writer, max_actions=2)

    assert writer.calls == []
    run(plan, writer, max_actions=3)  # exactly at the limit is fine
    run(plan, FakeWriter(), max_actions=None)  # no limit


def test_ensure_within_cap_is_a_noop_when_unlimited() -> None:
    ensure_within_cap(Plan(actions=[invite("org-a", "a@corp.com")]), None)


def test_only_the_reviewed_plan_may_be_applied() -> None:
    reviewed = Plan(actions=[invite("org-a", "jane@corp.com")])
    changed = Plan(actions=[invite("org-a", "jane@corp.com"), invite("org-a", "sam@corp.com")])

    ensure_expected_plan(reviewed, reviewed.digest())
    with pytest.raises(PlanChangedError) as excinfo:
        ensure_expected_plan(changed, reviewed.digest())

    text = str(excinfo.value)
    assert "nothing was applied" in text
    assert reviewed.digest()[:12] in text
    assert changed.digest()[:12] in text
    assert isinstance(excinfo.value, GhprovError)


def test_digest_depends_on_actions_only() -> None:
    first = Plan(actions=[invite("org-a", "jane@corp.com")])
    same_actions_with_findings = first.model_copy(deep=True)
    same_actions_with_findings.problems.append(
        Problem(severity=Severity.INFO, code="x", message="y")
    )

    assert first.digest() == same_actions_with_findings.digest()
    assert first.digest() != Plan(actions=[invite("org-a", "other@corp.com")]).digest()
    assert first.digest() != Plan(actions=[invite("org-b", "jane@corp.com")]).digest()
    assert len(first.digest()) == 64


# ---- audit log ------------------------------------------------------------------------


def test_audit_log_appends_one_json_line_per_action_as_it_happens(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    plan = Plan(actions=[invite("org-a", "a1@corp.com"), invite("org-a", "a2@corp.com")])
    writer = FakeWriter({("invite", "a2@corp.com"): GitHubAuthError("nope")})

    apply_plan(plan, writer, AuditLog(path, clock=lambda: NOW))

    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(line["target"], line["result"]) for line in lines] == [
        ("a1@corp.com", "ok"),
        ("a2@corp.com", "failed"),
    ]
    assert lines[0]["time"].startswith("2026-11-20T12:00:00")
    assert lines[0]["org"] == "org-a"
    assert lines[0]["person_id"] == "a1"
    assert "nope" in lines[1]["detail"]


def test_audit_log_appends_across_runs(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    for _ in range(2):
        apply_plan(Plan(actions=[invite("org-a", "a@corp.com")]), FakeWriter(), AuditLog(path))

    assert len(path.read_text().splitlines()) == 2
