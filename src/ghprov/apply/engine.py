"""Applies a Plan. The only code that calls OrgWriter."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from ghprov.apply.audit import AuditEntry, AuditLog
from ghprov.diff.actions import Action, AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.errors import GhprovError
from ghprov.github.base import OrgWriter
from ghprov.github.errors import GitHubValidationError, WriteDisabledError
from ghprov.models import Problem, Severity

DEFAULT_MAX_ACTIONS = 100


class TooManyActionsError(GhprovError):
    """The plan is larger than the circuit breaker allows."""


class PlanChangedError(GhprovError):
    """The plan being applied is not the plan that was reviewed."""


def ensure_within_cap(plan: Plan, max_actions: int | None) -> None:
    """Refuse a plan that is suspiciously large, before anything is written."""
    if max_actions is not None and len(plan.actions) > max_actions:
        raise TooManyActionsError(
            f"The plan has {len(plan.actions)} actions, more than the limit of {max_actions}. "
            "This usually means an Entra group is broader than intended. Check the plan, then "
            "raise --max-actions (GHPROV_MAX_ACTIONS) if it is correct."
        )


def ensure_expected_plan(plan: Plan, expected_digest: str) -> None:
    """Refuse to apply anything other than exactly what was reviewed."""
    actual = plan.digest()
    if actual != expected_digest:
        raise PlanChangedError(
            "The plan changed since it was reviewed, so nothing was applied. Entra or GitHub "
            f"changed in between. Reviewed plan: {expected_digest[:12]}, current plan: "
            f"{actual[:12]}. Run plan again and review the new result."
        )


@dataclass
class ApplyResult:
    entries: list[AuditEntry] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return dict(Counter(entry.result for entry in self.entries))

    @property
    def has_failures(self) -> bool:
        return any(entry.result == "failed" for entry in self.entries)

    def problems(self) -> list[Problem]:
        """One error per failed action, so failures flow through the normal reporting."""
        problems: list[Problem] = []
        for entry in self.entries:
            if entry.result == "failed":
                skipped = sum(
                    1 for e in self.entries if e.org == entry.org and e.result == "not_attempted"
                )
                tail = (
                    f" {skipped} later action(s) in this org were not attempted." if skipped else ""
                )
                problems.append(
                    Problem(
                        severity=Severity.ERROR,
                        code="action_failed",
                        message=f"{entry.kind} {entry.target} failed: {entry.detail}.{tail}",
                        org=entry.org,
                    )
                )
        return problems


def apply_plan(
    plan: Plan,
    writer: OrgWriter,
    audit: AuditLog,
    *,
    max_actions: int | None = DEFAULT_MAX_ACTIONS,
) -> ApplyResult:
    """Execute every action in order.

    The first real failure in an org stops that org's remaining actions (a rate limit or the
    invitation cap would just repeat), and other orgs carry on. "Already a member" on an invite
    is a skip, not a failure.
    """
    ensure_within_cap(plan, max_actions)

    result = ApplyResult()
    stopped_orgs: set[str] = set()
    for action in plan.actions:
        if action.org in stopped_orgs:
            result.entries.append(
                audit.record(action, "not_attempted", "an earlier action in this org failed")
            )
            continue
        try:
            detail = _execute(writer, action)
        except WriteDisabledError:
            raise  # a programming error: apply was handed a read-only client
        except GitHubValidationError as exc:
            if isinstance(action, InviteAction) and _already_a_member(exc):
                result.entries.append(audit.record(action, "skipped", "already a member"))
                continue
            stopped_orgs.add(action.org)
            result.entries.append(audit.record(action, "failed", str(exc)))
        except GhprovError as exc:
            stopped_orgs.add(action.org)
            result.entries.append(audit.record(action, "failed", str(exc)))
        else:
            result.entries.append(audit.record(action, "ok", detail))
    return result


def _execute(writer: OrgWriter, action: Action) -> str | None:
    if isinstance(action, InviteAction):
        invitation = writer.invite(
            action.org, email=action.email, role=action.role, team_ids=action.team_ids
        )
        return f"invitation {invitation.id}"
    if isinstance(action, SetRoleAction):
        writer.set_role(action.org, action.login, action.role)
        return None
    if isinstance(action, AddToTeamAction):
        writer.add_to_team(action.org, action.team_slug, action.login)
        return None
    raise AssertionError(f"unknown action {action!r}")  # pragma: no cover


def _already_a_member(exc: GitHubValidationError) -> bool:
    """Whether GitHub's 422 says the invitee is already in the org.

    The exact wording is not confirmed against the live API, so this matches loosely.
    """
    text = " ".join(exc.details).lower()
    return "already" in text and ("member" in text or "part of" in text)
