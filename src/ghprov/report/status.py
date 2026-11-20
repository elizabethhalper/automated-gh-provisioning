"""Pending and failed invitations per org. Pure."""

from __future__ import annotations

from datetime import datetime

from ghprov.models import ActualState


def status_lines(state: ActualState, now: datetime) -> list[str]:
    """Pending and failed invitations per org, with their age, to spot people who never accept."""
    lines: list[str] = []
    for org, actual in sorted(state.orgs.items()):
        pending = [i for i in actual.invitations if not i.failed]
        failed = [i for i in actual.invitations if i.failed]
        ages = [_age_days(i.created_at, now) for i in pending]
        known = [age for age in ages if age is not None]
        oldest = f" (oldest {max(known)}d)" if known else ""
        lines.append(f"{org}: {len(pending)} pending{oldest}, {len(failed)} failed")
        for invitation in sorted(
            actual.invitations, key=lambda i: (i.failed, i.email or i.login or "")
        ):
            who = invitation.email or invitation.login or f"invitation {invitation.id}"
            age = _age_days(invitation.created_at, now)
            age_text = f"{age}d" if age is not None else "age unknown"
            state_text = (
                f"failed ({invitation.failed_reason or 'no reason'})"
                if invitation.failed
                else "pending"
            )
            role = invitation.role or "other role"
            lines.append(f"  {state_text:<10} {who}  {role}  {age_text}")
    return lines


def _age_days(created: datetime | None, now: datetime) -> int | None:
    return None if created is None else max((now - created).days, 0)
