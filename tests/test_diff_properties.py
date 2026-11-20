"""Property tests: invariants that must hold for any desired and actual state."""

from hypothesis import given, settings
from hypothesis import strategies as st

from ghprov.diff.actions import AddToTeamAction, InviteAction, SetRoleAction
from ghprov.diff.planner import PlanOptions, build_plan
from ghprov.models import (
    ActualOrg,
    ActualState,
    ActualTeam,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Person,
    Role,
)

PEOPLE = [f"p{i}" for i in range(5)]
ORGS = ["org-a", "org-b"]
SLUGS = ["t1", "t2"]


def make_person(index: int, *, has_email: bool, enabled: bool) -> Person:
    pid = PEOPLE[index]
    return Person(
        id=pid,
        email=f"{pid}@corp.com" if has_email else None,
        user_principal_name=f"{pid}@corp.onmicrosoft.com",
        account_enabled=enabled,
    )


@st.composite
def worlds(draw: st.DrawFn) -> tuple[DesiredState, ActualState]:
    people = {
        person.id: person
        for person in (
            make_person(i, has_email=draw(st.booleans()), enabled=draw(st.booleans()))
            for i in range(len(PEOPLE))
        )
    }
    enabled = [pid for pid, person in people.items() if person.account_enabled]

    desired_orgs: dict[str, DesiredOrg] = {}
    for org in draw(st.sets(st.sampled_from(ORGS))):
        roles = {pid: draw(st.sampled_from(list(Role))) for pid in enabled if draw(st.booleans())}
        teams = {
            slug: frozenset(pid for pid in roles if draw(st.booleans()))
            for slug in SLUGS
            if draw(st.booleans())
        }
        desired_orgs[org] = DesiredOrg(roles=roles, teams=teams)

    logins = [f"l{i}" for i in range(len(PEOPLE))]
    actual_orgs: dict[str, ActualOrg] = {}
    for org in draw(st.sets(st.sampled_from(ORGS))):
        members = {
            login: draw(st.sampled_from(list(Role))) for login in logins if draw(st.booleans())
        }
        identities: dict[str, MemberIdentity] = {}
        for login in logins:
            # Sometimes point at another person, so shared and ambiguous matches are generated.
            owner = people[PEOPLE[draw(st.integers(0, len(PEOPLE) - 1))]]
            choice = draw(st.sampled_from(["none", "email", "upn", "opaque"]))
            if choice == "email" and owner.email:
                identities[login] = MemberIdentity(name_id=owner.email)
            elif choice == "upn":
                identities[login] = MemberIdentity(username=owner.user_principal_name)
            elif choice == "opaque":
                identities[login] = MemberIdentity(name_id=f"emp-{login}")
        invitations = []
        for number, person in enumerate(people.values()):
            kind = draw(st.sampled_from(["none", "pending", "failed"]))
            if kind != "none" and person.email:
                invitations.append(
                    Invitation(
                        id=number,
                        email=person.email,
                        role=draw(st.sampled_from(list(Role))),
                        failed=kind == "failed",
                    )
                )
        actual_teams = {
            slug: ActualTeam(
                id=number,
                slug=slug,
                members=(
                    frozenset(login for login in logins if draw(st.booleans()))
                    if draw(st.booleans())
                    else None
                ),
            )
            for number, slug in enumerate(SLUGS, start=100)
            if draw(st.booleans())
        }
        actual_orgs[org] = ActualOrg(
            members=members,
            member_identities=identities,
            invitations=invitations,
            teams=actual_teams,
        )

    return (
        DesiredState(people=people, orgs=desired_orgs),
        ActualState(orgs=actual_orgs),
    )


def simulate_apply(state: ActualState, actions: list) -> ActualState:  # type: ignore[type-arg]
    """What GitHub would look like after the actions succeed."""
    result = state.model_copy(deep=True)
    for number, action in enumerate(actions, start=1000):
        org = result.orgs[action.org]
        if isinstance(action, InviteAction):
            org.invitations.append(Invitation(id=number, email=action.email, role=action.role))
        elif isinstance(action, SetRoleAction):
            org.members[action.login] = action.role
        elif isinstance(action, AddToTeamAction):
            team = org.teams[action.team_slug]
            org.teams[action.team_slug] = ActualTeam(
                id=team.id, slug=team.slug, members=(team.members or frozenset()) | {action.login}
            )
    return result


UNCAPPED = PlanOptions(max_invites_per_org=None, plan_promotions=True)


@settings(max_examples=300, deadline=None)
@given(worlds())
def test_applying_a_plan_leaves_nothing_more_to_do(world: tuple[DesiredState, ActualState]) -> None:
    desired, actual = world
    plan = build_plan(desired, actual, UNCAPPED)

    after = simulate_apply(actual, plan.actions)

    assert build_plan(desired, after, UNCAPPED).actions == []


@settings(max_examples=300, deadline=None)
@given(worlds(), st.integers(0, 3), st.booleans())
def test_every_action_is_justified_by_the_inputs(
    world: tuple[DesiredState, ActualState], cap: int, promotions: bool
) -> None:
    desired, actual = world
    plan = build_plan(
        desired, actual, PlanOptions(max_invites_per_org=cap, plan_promotions=promotions)
    )

    invites_per_org: dict[str, int] = {}
    for action in plan.actions:
        # Only orgs present on both sides are ever planned.
        assert action.org in desired.orgs
        assert action.org in actual.orgs
        want, have = desired.orgs[action.org], actual.orgs[action.org]
        # Only people Entra wants in this org, and never a disabled one.
        assert action.person_id in want.roles
        assert desired.people[action.person_id].account_enabled

        if isinstance(action, InviteAction):
            invites_per_org[action.org] = invites_per_org.get(action.org, 0) + 1
            assert action.email == desired.people[action.person_id].email
            assert action.role == want.roles[action.person_id]
            # Never invites someone who already has a pending invitation.
            assert not any(i.email == action.email and not i.failed for i in have.invitations)
            assert set(action.team_slugs) <= set(have.teams)
            assert action.team_ids == tuple(have.teams[s].id for s in action.team_slugs)
        elif isinstance(action, AddToTeamAction):
            team = have.teams[action.team_slug]
            assert team.members is not None
            assert action.login in have.members
            assert action.login not in team.members
        elif isinstance(action, SetRoleAction):
            assert promotions
            assert action.role is Role.ADMIN
            assert have.members[action.login] is Role.MEMBER

    assert all(count <= cap for count in invites_per_org.values())
    assert len(plan.actions) == len({action.model_dump_json() for action in plan.actions})


@settings(max_examples=100, deadline=None)
@given(worlds())
def test_planning_is_deterministic(world: tuple[DesiredState, ActualState]) -> None:
    desired, actual = world

    assert build_plan(desired, actual) == build_plan(desired.model_copy(deep=True), actual)
