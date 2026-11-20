"""Builds a Plan from Entra's desired state and GitHub's actual state. Pure: no I/O.

Contracts this relies on:
- An org absent from DesiredState or ActualState is not planned. We never treat "missing" as
  "empty", so a failed read can't turn into mass changes.
- Only additions are planned. Anything that would be a removal, demotion or cancellation is a
  finding (a Problem), never an action.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ghprov.diff.actions import Action, AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.diff.matching import MatchAttribute, match_people, person_keys
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    Person,
    Problem,
    Role,
    Severity,
)


@dataclass(frozen=True)
class PlanOptions:
    # Which Entra attributes may equal an identifier on the member's SAML identity.
    match_on: tuple[MatchAttribute, ...] = ("email", "upn")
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
            _problem(
                Severity.WARNING,
                "org_not_planned",
                f"Org '{org}' has Entra groups but was not read from GitHub, so nothing is "
                "planned for it. See the GitHub problems for the reason.",
                org,
            )
        )
    for org in sorted(actual_orgs - desired_orgs):
        plan.problems.append(
            _problem(
                Severity.WARNING,
                "org_not_planned",
                f"Org '{org}' was read from GitHub but has no usable Entra groups, so nothing "
                "is planned for it. See the Entra problems for the reason.",
                org,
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
        self._mismatch = self._identity_mismatch()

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
        if self.have.members and not self.have.member_identities:
            self._add(
                Severity.WARNING,
                "matching_unavailable",
                f"Existing members of '{self.org}' can't be matched to Entra people (no linked "
                "SAML identities), so people who are already members may be planned for an "
                "invitation. Apply treats GitHub's 'already a member' response as a skip.",
            )

        for person_id in sorted(self.want.roles, key=self._sort_key):
            self._plan_person(person_id)

        self._report_identity_mismatch()
        self._cap_invites()
        self._report_pending()
        self._report_unmanaged_members()
        self._report_team_drift()

    # ---- per person --------------------------------------------------------------------

    def _plan_person(self, person_id: str) -> None:
        person = self.people[person_id]
        if person_id in self.matching.ambiguous:
            self._add(
                Severity.WARNING,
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
                self._add(
                    Severity.WARNING,
                    "promotion_needed",
                    f"{person.user_principal_name} ({login}) is an admin in Entra but a member "
                    "in GitHub. Promotions are not automated; promote them in GitHub, or enable "
                    "promotions in the plan options.",
                )
        elif wanted is Role.MEMBER and current is Role.ADMIN:
            self._add(
                Severity.INFO,
                "role_mismatch",
                f"{person.user_principal_name} ({login}) is an owner in GitHub but only a member "
                "in Entra. Demotions are not automated.",
            )

        for slug in self._team_slugs(person_id):
            team = self.have.teams.get(slug)
            if team is None:
                continue  # the GitHub client already reported the missing team
            if team.members is None:
                if slug not in self._unloaded_teams:
                    self._unloaded_teams.add(slug)
                    self._add(
                        Severity.WARNING,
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
        pending = self._find(person, login, self._pending_by_email, self._pending_by_login)
        if pending is not None:
            self._pending_people.append(person.user_principal_name)
            wanted = self.want.roles[person_id]
            if pending.role is not None and pending.role is not wanted:
                self._add(
                    Severity.WARNING,
                    "pending_invitation_role_differs",
                    f"{person.user_principal_name} has a pending invitation as {pending.role} "
                    f"but Entra says {wanted}. Invitations can't be edited; promote or "
                    "re-invite after they accept.",
                )
            return  # teams are added on a later run, once they have accepted

        if not person.email:
            self._add(
                Severity.WARNING,
                "cannot_invite_no_email",
                f"{person.user_principal_name} has no email in Entra, so they can't be invited.",
            )
            return

        failed = self._find(person, login, self._failed_by_email, self._failed_by_login)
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

    # ---- org-level findings ------------------------------------------------------------

    def _identity_mismatch(self) -> Literal["opaque", "email_like"] | None:
        """Whether linked SAML identities exist but none matches any Entra person.

        "opaque" means no identifier looks like an email address, so Oracle is almost certainly
        sending something else (an employee ID, say) and matching can never work. "email_like"
        means they look like emails but match nobody, which is also what a brand-new org looks
        like when only an owner who isn't in the Entra groups has signed in. Only "opaque" is
        treated as broken, so a new org can still get its first invitations.
        """
        identities = self.have.member_identities
        if not identities or not self.want.roles:
            return None
        if self.matching.login_by_person or self.matching.ambiguous:
            return None  # at least one match, so matching works
        identifiers = {i for identity in identities.values() for i in identity.identifiers()}
        return "email_like" if any("@" in i for i in identifiers) else "opaque"

    def _report_identity_mismatch(self) -> None:
        if self._mismatch is None:
            return
        github_examples = _examples(
            sorted(
                i
                for identity in self.have.member_identities.values()
                for i in identity.identifiers()
            )
        )
        entra_examples = _examples(
            [
                value
                for person_id in sorted(self.want.roles, key=self._sort_key)[:3]
                for value in sorted(person_keys(self.people[person_id], self.options.match_on))
            ]
        )
        linked = len(self.have.member_identities)
        shared = (
            f"{linked} member(s) of '{self.org}' have a linked SAML identity, but none matches "
            "any Entra person. Matching compares only the Entra email and UPN, on purpose, so "
            f"nothing was guessed. GitHub holds values like {github_examples} (shown lowercased). "
            f"Entra has values "
            f"like {entra_examples}."
        )
        if self._mismatch == "opaque":
            self._add(
                Severity.WARNING,
                "saml_identifiers_do_not_match",
                f"{shared} The GitHub values are not email-like, so Oracle most likely sends "
                "something other than the email or UPN (such as an employee ID) as the SAML "
                "NameID. Ask the identity team to send the email or UPN, or extend matching to "
                f"another attribute. {len(self._held)} invitation(s) for this org are held back "
                "until matching works. Nothing was removed. Run "
                f"`ghprov match --org {self.org}` to compare both sides in detail.",
            )
        else:
            self._add(
                Severity.WARNING,
                "saml_identifiers_do_not_match",
                f"{shared} Either these members are not in this org's Entra groups, or Oracle "
                "sends a different address (another domain or alias) than Entra's email and UPN. "
                "People who are already members may be planned for an invitation; apply treats "
                "GitHub's 'already a member' response as a skip. Nothing was removed. Run "
                f"`ghprov match --org {self.org}` to compare both sides in detail.",
            )

    def _cap_invites(self) -> None:
        cap = self.options.max_invites_per_org
        kept = self._invites if cap is None else self._invites[:cap]
        self.actions.extend(kept)
        deferred = len(self._invites) - len(kept)
        if deferred:
            self._add(
                Severity.WARNING,
                "invites_deferred",
                f"{deferred} invitation(s) deferred to the next run: the cap is {cap} per org "
                "per run (GitHub allows 50 per org per 24 hours, 500 for older or paid orgs).",
            )

    def _report_pending(self) -> None:
        if self._pending_people:
            self._add(
                Severity.INFO,
                "invitations_pending",
                f"{len(self._pending_people)} invited person(s) have not accepted yet "
                f"({_summarize(self._pending_people)}). Teams are added after they accept.",
            )

    def _report_unmanaged_members(self) -> None:
        expected = {
            self.matching.login_by_person[person_id]
            for person_id in self.want.roles
            if person_id in self.matching.login_by_person
        }
        ambiguous_logins = self.matching.ambiguous_logins
        unexpected: list[str] = []
        unmatched: list[str] = []
        for login in sorted(self.have.members):
            if login in expected or login in ambiguous_logins:
                continue
            person_id = self.matching.person_by_login.get(login)
            if person_id is None:
                unmatched.append(login)
            else:
                person = self.people[person_id]
                state = "disabled in Entra" if not person.account_enabled else "not in the groups"
                unexpected.append(f"{login} ({state})")

        if unexpected:
            self._add(
                Severity.INFO,
                "unexpected_members",
                f"{len(unexpected)} GitHub member(s) match Entra people who should not be in "
                f"this org ({_summarize(unexpected)}). Removals are not automated.",
            )
        if unmatched:
            self._add(
                Severity.INFO,
                "unmatched_members",
                f"{len(unmatched)} GitHub member(s) could not be matched to an Entra person "
                f"({_summarize(unmatched)}). They have no linked SAML identity, or it matches "
                f"nobody in Entra. They are left alone. Run `ghprov match --org {self.org}` to "
                "see why.",
            )

    def _report_team_drift(self) -> None:
        for slug, team_ids in sorted(self.want.teams.items()):
            team = self.have.teams.get(slug)
            if team is None or team.members is None:
                continue
            wanted_logins = {
                self.matching.login_by_person[person_id]
                for person_id in team_ids
                if person_id in self.matching.login_by_person
            }
            drift = sorted(
                login
                for login in team.members
                if login in self.matching.person_by_login and login not in wanted_logins
            )
            if drift:
                self._add(
                    Severity.INFO,
                    "team_drift",
                    f"{len(drift)} member(s) of GitHub team '{slug}' are not in its Entra group "
                    f"({_summarize(drift)}). Teams are additive, so they are left in place.",
                )

    # ---- helpers -----------------------------------------------------------------------

    def _team_slugs(self, person_id: str) -> list[str]:
        return sorted(slug for slug, ids in self.want.teams.items() if person_id in ids)

    def _sort_key(self, person_id: str) -> tuple[str, str]:
        person = self.people[person_id]
        return (person.email or person.user_principal_name, person_id)

    @staticmethod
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

    def _add(self, severity: Severity, code: str, message: str) -> None:
        self.problems.append(_problem(severity, code, message, self.org))


def _problem(severity: Severity, code: str, message: str, org: str) -> Problem:
    return Problem(severity=severity, code=code, message=message, org=org)


def _summarize(items: list[str], limit: int = 5) -> str:
    shown = ", ".join(items[:limit])
    return f"{shown} and {len(items) - limit} more" if len(items) > limit else shown


def _examples(values: list[str], limit: int = 3) -> str:
    """A few distinct values for a message, in a stable order."""
    distinct = list(dict.fromkeys(values))[:limit]
    return ", ".join(f"`{value}`" for value in distinct) or "(none)"
