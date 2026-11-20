import pytest

from ghprov.diff.actions import AddToTeamAction, InviteAction, Plan, SetRoleAction
from ghprov.diff.matching import match_people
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
    Severity,
)

ORG = "org-a"


def person(
    pid: str, *, email: str | None = "", upn: str | None = None, enabled: bool = True
) -> Person:
    """`email=""` means <pid>@corp.com; pass None for a person with no email."""
    return Person(
        id=pid,
        email=f"{pid}@corp.com" if email == "" else email,
        user_principal_name=upn or f"{pid}@corp.onmicrosoft.com",
        account_enabled=enabled,
    )


def desired(
    people: list[Person],
    roles: dict[str, Role],
    teams: dict[str, set[str]] | None = None,
    org: str = ORG,
) -> DesiredState:
    return DesiredState(
        people={p.id: p for p in people},
        orgs={
            org: DesiredOrg(
                roles=roles, teams={slug: frozenset(ids) for slug, ids in (teams or {}).items()}
            )
        },
    )


def actual(
    members: dict[str, Role] | None = None,
    identities: dict[str, MemberIdentity] | None = None,
    invitations: list[Invitation] | None = None,
    teams: dict[str, ActualTeam] | None = None,
    org: str = ORG,
) -> ActualState:
    return ActualState(
        orgs={
            org: ActualOrg(
                members=members or {},
                member_identities=identities or {},
                invitations=invitations or [],
                teams=teams or {},
            )
        }
    )


def team(team_id: int, slug: str, members: set[str] | None = None) -> ActualTeam:
    return ActualTeam(
        id=team_id, slug=slug, members=None if members is None else frozenset(members)
    )


def ident(name_id: str | None = None, **kwargs: object) -> MemberIdentity:
    return MemberIdentity(name_id=name_id, **kwargs)


def codes(plan: Plan, severity: Severity | None = None) -> list[str]:
    return [p.code for p in plan.problems if severity is None or p.severity == severity]


def problem(plan: Plan, code: str) -> str:
    return next(p.message for p in plan.problems if p.code == code)


# ---- invitations ----------------------------------------------------------------------


def test_missing_person_is_invited_with_role_and_team_ids() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.ADMIN}, {"platform": {"jane"}, "sre": {"jane"}}),
        actual(teams={"platform": team(7, "platform", set()), "sre": team(8, "sre", set())}),
    )

    assert plan.actions == [
        InviteAction(
            org=ORG,
            person_id="jane",
            email="jane@corp.com",
            role=Role.ADMIN,
            team_slugs=("platform", "sre"),
            team_ids=(7, 8),
            reason="not a member of the org",
        )
    ]


def test_teams_missing_in_github_are_left_out_of_the_invite() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}, {"platform": {"jane"}, "ghost": {"jane"}}),
        actual(teams={"platform": team(7, "platform", set())}),
    )

    (action,) = plan.actions
    assert isinstance(action, InviteAction)
    assert action.team_slugs == ("platform",)
    assert action.team_ids == (7,)


def test_pending_invitation_means_no_action_and_one_summary_finding() -> None:
    plan = build_plan(
        desired(
            [person("jane"), person("sam")],
            {"jane": Role.MEMBER, "sam": Role.MEMBER},
            {"platform": {"jane"}},
        ),
        actual(
            invitations=[
                Invitation(id=1, email="JANE@corp.com", role=Role.MEMBER),
                Invitation(id=2, email="sam@corp.com", role=Role.MEMBER),
            ],
            teams={"platform": team(7, "platform", set())},
        ),
    )

    assert plan.actions == []
    assert codes(plan) == ["invitations_pending"]
    assert "2 invited person(s)" in problem(plan, "invitations_pending")


def test_pending_invitation_with_a_different_role_is_reported_not_changed() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.ADMIN}),
        actual(invitations=[Invitation(id=1, email="jane@corp.com", role=Role.MEMBER)]),
    )

    assert plan.actions == []
    assert "pending_invitation_role_differs" in codes(plan, Severity.WARNING)


def test_failed_invitation_is_reinvited_with_the_reason() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(
            invitations=[
                Invitation(id=1, email="jane@corp.com", failed=True, failed_reason="expired")
            ]
        ),
    )

    (action,) = plan.actions
    assert isinstance(action, InviteAction)
    assert action.reason == "previous invitation failed (expired)"


def test_a_pending_invitation_wins_over_an_old_failed_one() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(
            invitations=[
                Invitation(id=1, email="jane@corp.com", failed=True),
                Invitation(id=2, email="jane@corp.com"),
            ]
        ),
    )

    assert plan.actions == []


def test_person_without_an_email_cannot_be_invited() -> None:
    plan = build_plan(desired([person("jane", email=None)], {"jane": Role.MEMBER}), actual())

    assert plan.actions == []
    assert "cannot_invite_no_email" in codes(plan, Severity.WARNING)


def test_invites_are_capped_per_org_and_the_rest_deferred_in_a_stable_order() -> None:
    people = [person(name) for name in ("dan", "amy", "cat", "bob")]
    state = desired(people, {p.id: Role.MEMBER for p in people})

    plan = build_plan(state, actual(), PlanOptions(max_invites_per_org=2))

    assert [a.email for a in plan.actions if isinstance(a, InviteAction)] == [
        "amy@corp.com",
        "bob@corp.com",
    ]
    assert "2 invitation(s) deferred" in problem(plan, "invites_deferred")
    uncapped = build_plan(state, actual(), PlanOptions(max_invites_per_org=None))
    assert len(uncapped.actions) == 4


def test_stale_identity_for_someone_who_is_not_a_member_still_gets_an_invite() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(identities={"jane-gh": ident("jane@corp.com")}),
    )

    assert [type(a) for a in plan.actions] == [InviteAction]


# ---- matching existing members --------------------------------------------------------


@pytest.mark.parametrize(
    "identity",
    [
        ident("jane@corp.com"),  # NameID equals Entra email
        ident("jane@corp.onmicrosoft.com"),  # NameID equals Entra UPN
        ident("opaque-123", username="Jane@Corp.com"),
        ident("opaque-123", emails=frozenset({"jane@corp.com"})),
    ],
)
def test_existing_member_is_matched_on_any_identifier_and_not_invited(
    identity: MemberIdentity,
) -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(members={"jane-gh": Role.MEMBER}, identities={"jane-gh": identity}),
    )

    assert plan.actions == []
    assert not codes(plan)


def test_matching_attributes_are_configurable() -> None:
    state = desired([person("jane")], {"jane": Role.MEMBER})
    current = actual(
        members={"jane-gh": Role.MEMBER}, identities={"jane-gh": ident("jane@corp.com")}
    )

    upn_only = build_plan(state, current, PlanOptions(match_on=("upn",)))

    assert [type(a) for a in upn_only.actions] == [InviteAction]  # email no longer matches


def test_no_guessing_from_local_parts() -> None:
    matching = match_people(
        {"jane": person("jane")}, {"jane-gh": ident("jane", username="jane")}, ("email", "upn")
    )

    assert matching.login_by_person == {}


def test_person_matching_two_logins_is_ambiguous_and_left_alone() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(
            members={"jane-1": Role.MEMBER, "jane-2": Role.MEMBER},
            identities={
                "jane-1": ident("jane@corp.com"),
                "jane-2": ident("x", username="jane@corp.com"),
            },
        ),
    )

    assert plan.actions == []
    assert "ambiguous_match" in codes(plan, Severity.WARNING)
    assert "unmatched_members" not in codes(plan)  # contested logins aren't "unmatched"


def test_two_people_sharing_a_login_are_both_left_alone() -> None:
    plan = build_plan(
        desired(
            [person("jane"), person("janet", email="janet@corp.com")],
            {"jane": Role.MEMBER, "janet": Role.MEMBER},
        ),
        actual(
            members={"shared": Role.MEMBER},
            identities={
                "shared": ident("x", emails=frozenset({"jane@corp.com", "janet@corp.com"}))
            },
        ),
    )

    assert plan.actions == []
    assert codes(plan).count("ambiguous_match") == 2


def test_org_whose_members_cannot_be_matched_still_plans_invites_with_a_warning() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        actual(members={"someone": Role.MEMBER}, identities={}),
    )

    assert [type(a) for a in plan.actions] == [InviteAction]
    assert "already a member" in problem(plan, "matching_unavailable")


# ---- roles ----------------------------------------------------------------------------


def members_with(role: Role) -> ActualState:
    return actual(members={"jane-gh": role}, identities={"jane-gh": ident("jane@corp.com")})


def test_promotion_is_reported_by_default() -> None:
    plan = build_plan(desired([person("jane")], {"jane": Role.ADMIN}), members_with(Role.MEMBER))

    assert plan.actions == []
    assert "promotion_needed" in codes(plan, Severity.WARNING)


def test_promotion_is_planned_when_enabled() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.ADMIN}),
        members_with(Role.MEMBER),
        PlanOptions(plan_promotions=True),
    )

    assert plan.actions == [
        SetRoleAction(
            org=ORG,
            person_id="jane",
            login="jane-gh",
            role=Role.ADMIN,
            current_role=Role.MEMBER,
            reason="Entra lists them as an admin",
        )
    ]


@pytest.mark.parametrize("plan_promotions", [False, True])
def test_demotion_is_never_planned(plan_promotions: bool) -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}),
        members_with(Role.ADMIN),
        PlanOptions(plan_promotions=plan_promotions),
    )

    assert plan.actions == []
    assert "role_mismatch" in codes(plan, Severity.INFO)


# ---- teams ----------------------------------------------------------------------------


def test_existing_member_is_added_only_to_teams_they_are_missing_from() -> None:
    plan = build_plan(
        desired(
            [person("jane")],
            {"jane": Role.MEMBER},
            {"platform": {"jane"}, "sre": {"jane"}, "data": {"jane"}},
        ),
        actual(
            members={"jane-gh": Role.MEMBER},
            identities={"jane-gh": ident("jane@corp.com")},
            teams={
                "platform": team(7, "platform", {"jane-gh"}),
                "sre": team(8, "sre", set()),
            },  # "data" does not exist in GitHub
        ),
    )

    assert plan.actions == [
        AddToTeamAction(
            org=ORG,
            person_id="jane",
            login="jane-gh",
            team_slug="sre",
            reason="in the Entra team group",
        )
    ]


def test_unloaded_team_members_warn_once_and_add_nobody() -> None:
    plan = build_plan(
        desired(
            [person("jane"), person("sam")],
            {"jane": Role.MEMBER, "sam": Role.MEMBER},
            {"platform": {"jane", "sam"}},
        ),
        actual(
            members={"jane-gh": Role.MEMBER, "sam-gh": Role.MEMBER},
            identities={"jane-gh": ident("jane@corp.com"), "sam-gh": ident("sam@corp.com")},
            teams={"platform": team(7, "platform", None)},
        ),
    )

    assert plan.actions == []
    assert codes(plan).count("team_members_not_loaded") == 1


def test_team_drift_is_reported_and_never_corrected() -> None:
    plan = build_plan(
        desired(
            [person("jane"), person("sam")],
            {"jane": Role.MEMBER, "sam": Role.MEMBER},
            {"platform": {"jane"}},
        ),
        actual(
            members={"jane-gh": Role.MEMBER, "sam-gh": Role.MEMBER, "bot": Role.MEMBER},
            identities={"jane-gh": ident("jane@corp.com"), "sam-gh": ident("sam@corp.com")},
            teams={"platform": team(7, "platform", {"jane-gh", "sam-gh", "bot"})},
        ),
    )

    assert plan.actions == []
    message = problem(plan, "team_drift")
    assert "1 member(s)" in message
    assert "sam-gh" in message  # matched person not in the Entra group
    assert "bot" not in message  # unmatched logins can't be judged


# ---- findings about members we don't manage -------------------------------------------


def test_unexpected_and_unmatched_members_are_reported_never_removed() -> None:
    gone = person("gone", enabled=False)
    plan = build_plan(
        desired([person("jane"), gone], {"jane": Role.MEMBER}),
        actual(
            members={"jane-gh": Role.MEMBER, "gone-gh": Role.MEMBER, "bot": Role.MEMBER},
            identities={"jane-gh": ident("jane@corp.com"), "gone-gh": ident("gone@corp.com")},
        ),
    )

    assert plan.actions == []
    assert "gone-gh (disabled in Entra)" in problem(plan, "unexpected_members")
    assert "bot" in problem(plan, "unmatched_members")


def test_long_lists_in_findings_are_summarized() -> None:
    members = {f"user{i}": Role.MEMBER for i in range(8)}
    plan = build_plan(desired([person("jane")], {}), actual(members=members, identities={}))

    assert "and 3 more" in problem(plan, "unmatched_members")


# ---- orgs -----------------------------------------------------------------------------


def test_orgs_missing_from_either_side_are_not_planned() -> None:
    plan = build_plan(
        DesiredState(
            people={"jane": person("jane")},
            orgs={"only-entra": DesiredOrg(roles={"jane": Role.MEMBER})},
        ),
        ActualState(orgs={"only-github": ActualOrg()}),
    )

    assert plan.actions == []
    messages = [p.message for p in plan.problems if p.code == "org_not_planned"]
    assert any("only-entra" in m and "not read from GitHub" in m for m in messages)
    assert any("only-github" in m and "no usable Entra groups" in m for m in messages)


def test_each_org_is_planned_independently() -> None:
    state = DesiredState(
        people={"jane": person("jane")},
        orgs={
            "org-a": DesiredOrg(roles={"jane": Role.MEMBER}),
            "org-b": DesiredOrg(roles={"jane": Role.MEMBER}),
        },
    )
    current = ActualState(
        orgs={
            "org-a": ActualOrg(
                members={"j": Role.MEMBER}, member_identities={"j": ident("jane@corp.com")}
            ),
            "org-b": ActualOrg(),
        }
    )

    plan = build_plan(state, current)

    assert [(a.org, a.kind) for a in plan.actions] == [("org-b", "invite")]


def test_describe_reads_naturally() -> None:
    plan = build_plan(
        desired([person("jane")], {"jane": Role.MEMBER}, {"platform": {"jane"}}),
        actual(teams={"platform": team(7, "platform", set())}),
    )

    assert plan.actions[0].describe() == (
        "invite jane@corp.com as member, teams: platform (not a member of the org)"
    )
    assert plan.counts() == {"invite": 1}
    assert not plan.is_empty
