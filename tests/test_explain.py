"""The explanation must agree with the planner's matching, and hints must stay hints."""

from ghprov.diff.actions import InviteAction
from ghprov.diff.explain import MemberRow, OrgExplanation, PersonRow, explain
from ghprov.diff.matching import match_people
from ghprov.diff.planner import PlanOptions, build_plan
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Role,
)
from test_diff import actual, desired, ident, person


def one(*people: str, roles: dict[str, Role] | None = None) -> DesiredState:
    return desired([person(p) for p in people], roles or {p: Role.MEMBER for p in people})


def explanation(state: DesiredState, current: ActualState) -> OrgExplanation:
    (result,) = explain(state, current)
    return result


def member(result: OrgExplanation, login: str) -> MemberRow:
    return next(row for row in result.members if row.login == login)


def person_row(result: OrgExplanation, pid: str) -> PersonRow:
    return next(row for row in result.people if row.person.id == pid)


def test_a_match_says_which_values_were_equal() -> None:
    result = explanation(
        one("jane", "sam", "amy", "kim"),
        actual(
            members={m: Role.MEMBER for m in ("jane-gh", "sam-gh", "amy-gh", "kim-gh")},
            identities={
                "jane-gh": ident("jane@corp.com"),
                "sam-gh": ident("x", username="sam@corp.onmicrosoft.com"),
                "amy-gh": ident("x", emails=frozenset({"amy@corp.com"})),
                "kim-gh": ident("kim@corp.onmicrosoft.com"),
            },
        ),
    )

    assert member(result, "jane-gh").via == "GitHub NameID = Entra email"
    assert member(result, "sam-gh").via == "GitHub username = Entra UPN"
    assert member(result, "amy-gh").via == "GitHub email = Entra email"
    assert member(result, "kim-gh").via == "GitHub NameID = Entra UPN"
    assert {row.status for row in result.members} == {"matched"}
    assert person_row(result, "jane").status == "matched"
    assert person_row(result, "jane").login == "jane-gh"
    assert result.count_members("matched") == 4
    assert result.linked == 4


def test_every_identifier_github_holds_is_listed_with_its_label() -> None:
    result = explanation(
        one("jane"),
        actual(
            members={"jane-gh": Role.MEMBER},
            identities={
                "jane-gh": MemberIdentity(
                    name_id="e1", username="jdoe", emails=frozenset({"b@x.com", "a@x.com"})
                )
            },
        ),
    )

    assert member(result, "jane-gh").identifiers == (
        ("NameID", "e1"),
        ("username", "jdoe"),
        ("email", "a@x.com"),
        ("email", "b@x.com"),
    )


def test_an_opaque_id_is_called_out() -> None:
    result = explanation(
        one("sam"),
        actual(members={"sam-gh": Role.MEMBER}, identities={"sam-gh": ident("E1002")}),
    )

    row = member(result, "sam-gh")
    assert row.status == "unmatched"
    assert "None of the values is email-like" in (row.note or "")
    assert "ID instead of the email or UPN" in (row.note or "")


def test_a_username_that_is_the_name_part_of_the_email_is_called_out() -> None:
    result = explanation(
        one("amy"),
        actual(
            members={"amy-gh": Role.MEMBER}, identities={"amy-gh": ident("amy", username="amy")}
        ),
    )

    note = member(result, "amy-gh").note or ""
    assert "equals the part before the @ of Entra email `amy@corp.com`" in note
    assert "username instead of the email or UPN" in note
    assert "amy-gh" in (person_row(result, "amy").note or "")


def test_the_same_name_in_a_different_domain_is_called_out() -> None:
    result = explanation(
        one("kim"),
        actual(members={"kim-gh": Role.MEMBER}, identities={"kim-gh": ident("kim@contoso.com")}),
    )

    assert "same name as Entra email `kim@corp.com` but a different domain" in (
        member(result, "kim-gh").note or ""
    )
    assert "`kim@contoso.com`" in (person_row(result, "kim").note or "")


def test_hints_never_change_the_matching() -> None:
    state = one("amy", "kim")
    current = actual(
        members={"amy-gh": Role.MEMBER, "kim-gh": Role.MEMBER},
        identities={"amy-gh": ident("amy"), "kim-gh": ident("kim@contoso.com")},
    )

    result = explanation(state, current)

    assert {row.status for row in result.members} == {"unmatched"}
    assert (
        match_people(
            state.people, current.orgs["org-a"].member_identities, ("email", "upn")
        ).login_by_person
        == {}
    )


def test_a_member_with_no_linked_identity_is_reported_as_such() -> None:
    result = explanation(one("jane"), actual(members={"bot": Role.MEMBER}, identities={}))

    assert member(result, "bot").status == "no_identity"
    assert result.linked == 0
    assert "nobody can be matched" in (person_row(result, "jane").note or "")


def test_a_match_to_someone_outside_this_orgs_groups_is_flagged() -> None:
    state = DesiredState(
        people={p.id: p for p in [person("jane"), person("sam")]},
        orgs={"org-a": DesiredOrg(roles={"jane": Role.MEMBER})},
    )
    current = actual(members={"sam-gh": Role.MEMBER}, identities={"sam-gh": ident("sam@corp.com")})

    row = member(explanation(state, current), "sam-gh")

    assert row.status == "not_in_entra_groups"
    assert row.person is not None
    assert "not in this org's Entra groups" in (row.note or "")


def test_a_disabled_person_is_noted() -> None:
    gone = person("gone", enabled=False)
    state = DesiredState(
        people={"gone": gone, "jane": person("jane")},
        orgs={"org-a": DesiredOrg(roles={"jane": Role.MEMBER, "gone": Role.MEMBER})},
    )
    current = actual(
        members={"gone-gh": Role.MEMBER}, identities={"gone-gh": ident("gone@corp.com")}
    )

    assert "disabled in Entra" in (member(explanation(state, current), "gone-gh").note or "")


def test_ambiguity_is_explained_on_both_sides() -> None:
    result = explanation(
        one("jane"),
        actual(
            members={"a-gh": Role.MEMBER, "b-gh": Role.MEMBER},
            identities={
                "a-gh": ident("jane@corp.com"),
                "b-gh": ident("x", username="jane@corp.com"),
            },
        ),
    )

    assert person_row(result, "jane").status == "ambiguous"
    assert "several GitHub logins" in (person_row(result, "jane").note or "")
    assert {row.status for row in result.members} == {"ambiguous"}


def test_an_invited_person_is_not_a_mismatch() -> None:
    result = explanation(
        one("jane", "sam"),
        actual(invitations=[Invitation(id=1, email="JANE@corp.com", role=Role.MEMBER)]),
    )

    assert person_row(result, "jane").status == "invited"
    assert person_row(result, "sam").status == "unmatched"
    assert result.count_people("invited") == 1


def test_a_person_with_no_matching_identity_gets_the_reason() -> None:
    result = explanation(
        one("jane"),
        actual(members={"x": Role.MEMBER}, identities={"x": ident("zed@elsewhere.com")}),
    )

    note = person_row(result, "jane").note or ""
    assert "`jane@corp.com` or `jane@corp.onmicrosoft.com`" in note
    assert "may not have accepted the invitation or signed in through SSO yet" in note


def test_a_stale_identity_for_a_non_member_is_explained() -> None:
    result = explanation(
        one("jane"),
        actual(members={"other": Role.MEMBER}, identities={"jane-gh": ident("jane@corp.com")}),
    )

    assert "not a member of this org" in (person_row(result, "jane").note or "")


def test_only_orgs_present_on_both_sides_are_explained() -> None:
    state = DesiredState(
        people={"jane": person("jane")},
        orgs={"only-entra": DesiredOrg(roles={"jane": Role.MEMBER})},
    )

    assert explain(state, ActualState(orgs={"only-github": ActualOrg()})) == []


def test_match_attributes_follow_the_options() -> None:
    state = one("jane")
    current = actual(members={"j": Role.MEMBER}, identities={"j": ident("jane@corp.com")})

    result = explain(state, current, PlanOptions(match_on=("upn",)))[0]

    assert result.match_on == ("upn",)
    assert person_row(result, "jane").keys == (("UPN", "jane@corp.onmicrosoft.com"),)
    assert member(result, "j").status == "unmatched"


def test_the_explanation_always_agrees_with_the_plan() -> None:
    state = one("jane", "sam", "amy", "kim")
    current = actual(
        members={m: Role.MEMBER for m in ("jane-gh", "sam-gh", "amy-gh")},
        identities={
            "jane-gh": ident("jane@corp.com"),
            "sam-gh": ident("sam@elsewhere.com"),
            "amy-gh": ident("amy@corp.com"),
        },
    )

    result = explanation(state, current)
    plan = build_plan(state, current)

    invited = {a.person_id for a in plan.actions if isinstance(a, InviteAction)}
    not_matched = {row.person.id for row in result.people if row.status != "matched"}
    assert invited == not_matched == {"sam", "kim"}
    assert {row.person.id for row in result.people if row.status == "matched"} == {"jane", "amy"}
