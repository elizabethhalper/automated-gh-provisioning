"""Builds a Plan from Entra's desired state and GitHub's actual state. Pure: no I/O.

Contracts this relies on:
- An org absent from DesiredState or ActualState is not planned. We never treat "missing" as
  "empty", so a failed read can't turn into mass changes.
- Only additions are planned. Anything that would be a removal, demotion or cancellation is a
  finding (a Problem), never an action.

This file decides which actions to create. What to say about the rest lives in `findings.py`.
"""

from __future__ import annotations

from dataclasses import dataclass

from ghprov.diff import findings
from ghprov.diff.actions import Action, AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.diff.findings import OrgContext
from ghprov.diff.matching import (
    DEFAULT_MATCH_ON,
    MatchAttribute,
    identity_mismatch,
    match_people,
    person_sort_key,
)
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    Person,
    Problem,
    Role,
    info,
    warning,
)


@dataclass(frozen=True)
class PlanOptions:
    # Which Entra attributes may equal an identifier on the member's SAML identity.
    match_on: tuple[MatchAttribute, ...] = DEFAULT_MATCH_ON
    # GitHub allows 50 invitations per org per 24 hours (500 for older or paid orgs). The rest
    # are deferred to the next run. None means no cap.
    max_invites_per_org: int | None = 50
    # Promoting to org owner is a privilege escalation, so it is reported unless enabled.
    plan_promotions: bool = False


def build_plan(
    desired: DesiredState, actual: ActualState, options: PlanOptions | None = None
) -> Plan:
    options = options or PlanOptions()
    plan = Plan()

    desired_orgs, actual_orgs = set(desired.orgs), set(actual.orgs)
    for org in sorted(desired_orgs - actual_orgs):
        plan.problems.append(
            warning(
                "org_not_planned",
                f"Org '{org}' has Entra groups but was not read from GitHub, so nothing is "
                "planned for it. See the GitHub problems for the reason.",
                org=org,
            )
        )
    for org in sorted(actual_orgs - desired_orgs):
        plan.problems.append(
            warning(
                "org_not_planned",
                f"Org '{org}' was read from GitHub but has no usable Entra groups, so nothing "
                "is planned for it. See the Entra problems for the reason.",
                org=org,
            )
        )

    for org in sorted(desired_orgs & actual_orgs):
        planner = _OrgPlanner(org, desired.orgs[org], actual.orgs[org], desired.people, options)
        planner.run()
        plan.actions.extend(planner.actions)
        plan.problems.extend(planner.problems)
    return plan


class _OrgPlanner:
    def __init__(
        self,
        org: str,
        want: DesiredOrg,
        have: ActualOrg,
        people: dict[str, Person],
        options: PlanOptions,
    ) -> None:
        self.org = org
        self.want = want
        self.have = have
        self.people = people
        self.options = options
        self.matching = match_people(people, have.member_identities, options.match_on)
        self.ctx = OrgContext(org, want, have, people, self.matching, options.match_on)
        self._mismatch = identity_mismatch(
            have.member_identities, self.matching, anyone_wanted=bool(want.roles)
        )

        self.actions: list[Action] = []
        self.problems: list[Problem] = []
        self._invites: list[InviteAction] = []
        self._held: list[str] = []
        self._pending_people: list[str] = []
        self._unloaded_teams: set[str] = set()

        pending = [i for i in have.invitations if not i.failed]
        failed = [i for i in have.invitations if i.failed]
        self._pending_by_email = {i.email.lower(): i for i in pending if i.email}
        self._pending_by_login = {i.login.lower(): i for i in pending if i.login}
        self._failed_by_email = {i.email.lower(): i for i in failed if i.email}
        self._failed_by_login = {i.login.lower(): i for i in failed if i.login}

    def run(self) -> None:
        self._report(findings.matching_unavailable(self.ctx))

        for person_id in sorted(self.want.roles, key=lambda pid: person_sort_key(self.people[pid])):
            self._plan_person(person_id)

        if self._mismatch is not None:
            self._report(
                findings.identity_mismatch_problem(self.ctx, self._mismatch, len(self._held))
            )
        self._cap_invites()
        self._report(findings.pending_problem(self.ctx, self._pending_people))
        self.problems.extend(findings.unmanaged_member_problems(self.ctx))
        self.problems.extend(findings.team_drift_problems(self.ctx))

    # ---- per person --------------------------------------------------------------------

    def _plan_person(self, person_id: str) -> None:
        person = self.people[person_id]
        if person_id in self.matching.ambiguous:
            self._warn(
                "ambiguous_match",
                f"{person.user_principal_name} {self.matching.ambiguous[person_id]}. Nothing is "
                "planned for them until this is resolved.",
            )
            return

        login = self.matching.login_by_person.get(person_id)
        if login is not None and login in self.have.members:
            self._plan_existing_member(person_id, person, login)
        else:
            self._plan_non_member(person_id, person, login)

    def _plan_existing_member(self, person_id: str, person: Person, login: str) -> None:
        wanted = self.want.roles[person_id]
        current = self.have.members[login]
        if wanted is Role.ADMIN and current is Role.MEMBER:
            if self.options.plan_promotions:
                self.actions.append(
                    SetRoleAction(
                        org=self.org,
                        person_id=person_id,
                        login=login,
                        role=Role.ADMIN,
                        current_role=current,
                        reason="Entra lists them as an admin",
                    )
                )
            else:
                self._warn(
                    "promotion_needed",
                    f"{person.user_principal_name} ({login}) is an admin in Entra but a member "
                    "in GitHub. Promotions are not automated; promote them in GitHub, or enable "
                    "promotions in the plan options.",
                )
        elif wanted is Role.MEMBER and current is Role.ADMIN:
            self._report(
                info(
                    "role_mismatch",
                    f"{person.user_principal_name} ({login}) is an owner in GitHub but only a "
                    "member in Entra. Demotions are not automated.",
                    org=self.org,
                )
            )

        for slug in self._team_slugs(person_id):
            team = self.have.teams.get(slug)
            if team is None:
                continue  # the GitHub client already reported the missing team
            if team.members is None:
                if slug not in self._unloaded_teams:
                    self._unloaded_teams.add(slug)
                    self._warn(
                        "team_members_not_loaded",
                        f"Members of team '{slug}' were not read, so nobody is added to it. "
                        "Pass the team slugs as managed_teams when reading GitHub.",
                    )
            elif login not in team.members:
                self.actions.append(
                    AddToTeamAction(
                        org=self.org,
                        person_id=person_id,
                        login=login,
                        team_slug=slug,
                        reason="in the Entra team group",
                    )
                )

    def _plan_non_member(self, person_id: str, person: Person, login: str | None) -> None:
        pending = _find(person, login, self._pending_by_email, self._pending_by_login)
        if pending is not None:
            self._pending_people.append(person.user_principal_name)
            wanted = self.want.roles[person_id]
            if pending.role is not None and pending.role is not wanted:
                self._warn(
                    "pending_invitation_role_differs",
                    f"{person.user_principal_name} has a pending invitation as {pending.role} "
                    f"but Entra says {wanted}. Invitations can't be edited; promote or "
                    "re-invite after they accept.",
                )
            return  # teams are added on a later run, once they have accepted

        if not person.email:
            self._warn(
                "cannot_invite_no_email",
                f"{person.user_principal_name} has no email in Entra, so they can't be invited.",
            )
            return

        failed = _find(person, login, self._failed_by_email, self._failed_by_login)
        reason = (
            f"previous invitation failed ({failed.failed_reason or 'no reason given'})"
            if failed is not None
            else "not a member of the org"
        )
        if self._mismatch == "opaque":
            # Matching can't work for this org, so we can't tell new people from existing members.
            self._held.append(person.user_principal_name)
            return

        slugs = tuple(slug for slug in self._team_slugs(person_id) if slug in self.have.teams)
        self._invites.append(
            InviteAction(
                org=self.org,
                person_id=person_id,
                email=person.email,
                role=self.want.roles[person_id],
                team_slugs=slugs,
                team_ids=tuple(self.have.teams[slug].id for slug in slugs),
                reason=reason,
            )
        )

    def _cap_invites(self) -> None:
        cap = self.options.max_invites_per_org
        kept = self._invites if cap is None else self._invites[:cap]
        self.actions.extend(kept)
        deferred = len(self._invites) - len(kept)
        if deferred:
            self._warn(
                "invites_deferred",
                f"{deferred} invitation(s) deferred to the next run: the cap is {cap} per org "
                "per run (GitHub allows 50 per org per 24 hours, 500 for older or paid orgs).",
            )

    def _team_slugs(self, person_id: str) -> list[str]:
        return sorted(slug for slug, ids in self.want.teams.items() if person_id in ids)

    def _warn(self, code: str, message: str) -> None:
        self.problems.append(warning(code, message, org=self.org))

    def _report(self, problem: Problem | None) -> None:
        if problem is not None:
            self.problems.append(problem)


def _find(
    person: Person,
    login: str | None,
    by_email: dict[str, Invitation],
    by_login: dict[str, Invitation],
) -> Invitation | None:
    if person.email and person.email.lower() in by_email:
        return by_email[person.email.lower()]
    if login is not None:
        return by_login.get(login)
    return None
