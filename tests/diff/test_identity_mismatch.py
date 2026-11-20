"""When SAML identities exist but match no Entra person, say why, and hold invites if hopeless."""

from ghprov.diff.actions import InviteAction
from ghprov.diff.planner import build_plan
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Role,
    Severity,
)
from tests.factories import actual, codes, desired, ident, message_of, person

EMPLOYEE_IDS = {"jane-gh": ident("E1001"), "sam-gh": ident("E1002")}
MEMBERS = {"jane-gh": Role.MEMBER, "sam-gh": Role.MEMBER, "bot": Role.MEMBER}


def entra_people() -> DesiredState:
    return desired(
        [person("jane"), person("sam"), person("amy")],
        {"jane": Role.MEMBER, "sam": Role.MEMBER, "amy": Role.MEMBER},
    )


def test_opaque_identifiers_hold_invites_and_explain_why() -> None:
    plan = build_plan(entra_people(), actual(members=MEMBERS, identities=EMPLOYEE_IDS))

    assert plan.actions == []
    message = message_of(plan, "saml_identifiers_do_not_match")
    assert "2 member(s) of 'org-a' have a linked SAML identity, but none matches" in message
    assert "`e1001`, `e1002` (shown lowercased)" in message  # what GitHub holds
    assert "`amy@corp.com`" in message  # what Entra has
    assert "on purpose, so nothing was guessed" in message
    assert "employee ID" in message
    assert "3 invitation(s) for this org are held back" in message
    assert "Nothing was removed" in message
    assert "saml_identifiers_do_not_match" in codes(plan, Severity.WARNING)


def test_the_hold_is_per_org() -> None:
    state = DesiredState(
        people={p.id: p for p in [person("jane"), person("sam")]},
        orgs={
            "org-a": DesiredOrg(roles={"jane": Role.MEMBER}),
            "org-b": DesiredOrg(roles={"sam": Role.MEMBER}),
        },
    )
    current = ActualState(
        orgs={
            "org-a": ActualOrg(members={"x": Role.MEMBER}, member_identities={"x": ident("E9")}),
            "org-b": ActualOrg(
                members={"y": Role.MEMBER}, member_identities={"y": ident("sam@corp.com")}
            ),
        }
    )

    plan = build_plan(state, current)

    assert plan.actions == []  # org-a held, and org-b's sam is already a matched member
    assert [p.org for p in plan.problems if p.code == "saml_identifiers_do_not_match"] == ["org-a"]


def test_a_new_org_where_only_an_owner_has_signed_in_is_not_held() -> None:
    # Email-like but not in the Entra groups: that is not a format problem.
    plan = build_plan(
        entra_people(),
        actual(
            members={"owner-gh": Role.ADMIN},
            identities={"owner-gh": ident("owner@corp.com")},
        ),
    )

    assert [type(a) for a in plan.actions] == [InviteAction] * 3
    message = message_of(plan, "saml_identifiers_do_not_match")
    assert "different address" in message
    assert "already a member" in message
    assert "held back" not in message


def test_nothing_is_flagged_when_at_least_one_identity_matches() -> None:
    plan = build_plan(
        entra_people(),
        actual(
            members={"jane-gh": Role.MEMBER, "sam-gh": Role.MEMBER},
            identities={"jane-gh": ident("jane@corp.com"), "sam-gh": ident("E1002")},
        ),
    )

    assert "saml_identifiers_do_not_match" not in codes(plan)
    assert [a.email for a in plan.actions if isinstance(a, InviteAction)] == [
        "amy@corp.com",
        "sam@corp.com",
    ]


def test_nothing_is_flagged_when_entra_wants_nobody_in_the_org() -> None:
    plan = build_plan(
        desired([person("jane")], {}),
        actual(members=MEMBERS, identities=EMPLOYEE_IDS),
    )

    assert "saml_identifiers_do_not_match" not in codes(plan)


def test_an_org_with_no_linked_identities_still_gets_the_older_warning_and_invites() -> None:
    plan = build_plan(entra_people(), actual(members=MEMBERS, identities={}))

    assert len([a for a in plan.actions if isinstance(a, InviteAction)]) == 3
    assert "matching_unavailable" in codes(plan)
    assert "saml_identifiers_do_not_match" not in codes(plan)


def test_the_hold_does_not_hide_pending_invitations_or_missing_emails() -> None:
    state = desired(
        [person("jane"), person("sam", email=None), person("amy")],
        {"jane": Role.MEMBER, "sam": Role.MEMBER, "amy": Role.MEMBER},
    )
    current = actual(
        members={"x": Role.MEMBER},
        identities={"x": ident("E1")},
        invitations=[Invitation(id=1, email="jane@corp.com", role=Role.MEMBER)],
    )

    plan = build_plan(state, current)

    assert plan.actions == []
    assert "invitations_pending" in codes(plan)  # jane
    assert "cannot_invite_no_email" in codes(plan)  # sam
    assert "1 invitation(s) for this org are held back" in message_of(
        plan, "saml_identifiers_do_not_match"
    )  # amy


def test_examples_are_limited_to_three_distinct_values() -> None:
    identities = {f"user{i}": ident(f"E100{i}") for i in range(1, 6)}

    plan = build_plan(
        entra_people(),
        actual(members={k: Role.MEMBER for k in identities}, identities=identities),
    )

    message = message_of(plan, "saml_identifiers_do_not_match")
    assert "`e1001`, `e1002`, `e1003`" in message
    assert "e1004" not in message


def test_username_and_email_attributes_count_as_identifiers_for_the_email_like_check() -> None:
    identities = {"x": MemberIdentity(name_id="E1", emails=frozenset({"x@elsewhere.com"}))}

    plan = build_plan(entra_people(), actual(members={"x": Role.MEMBER}, identities=identities))

    assert len([a for a in plan.actions if isinstance(a, InviteAction)]) == 3  # not held
    assert "different address" in message_of(plan, "saml_identifiers_do_not_match")
