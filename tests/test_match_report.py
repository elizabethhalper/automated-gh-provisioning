from ghprov.diff.explain import explain
from ghprov.models import (
    ActualOrg,
    ActualState,
    DesiredOrg,
    DesiredState,
    Invitation,
    MemberIdentity,
    Person,
    Role,
)
from ghprov.report import match_lines


def people(*names: str) -> dict[str, Person]:
    return {
        n: Person(id=n, email=f"{n}@corp.com", user_principal_name=f"{n}@corp.onmicrosoft.com")
        for n in names
    }


def scenario() -> tuple[DesiredState, ActualState]:
    desired = DesiredState(
        people=people("jane", "sam", "amy", "kim"),
        orgs={"org-a": DesiredOrg(roles={n: Role.MEMBER for n in ("jane", "sam", "amy", "kim")})},
    )
    actual = ActualState(
        orgs={
            "org-a": ActualOrg(
                members={
                    "jane-gh": Role.MEMBER,
                    "sam-gh": Role.MEMBER,
                    "amy-gh": Role.MEMBER,
                    "bot": Role.MEMBER,
                },
                member_identities={
                    "jane-gh": MemberIdentity(name_id="jane@corp.com"),
                    "sam-gh": MemberIdentity(name_id="E1002"),
                    "amy-gh": MemberIdentity(name_id="amy", username="amy"),
                },
                invitations=[Invitation(id=1, email="kim@corp.com", role=Role.MEMBER)],
            )
        }
    )
    return desired, actual


def render(**kwargs: object) -> str:
    desired, actual = scenario()
    return "\n".join(match_lines(explain(desired, actual), **kwargs))  # type: ignore[arg-type]


def test_the_summary_says_what_is_compared_and_how_much_matched() -> None:
    text = render()

    assert "org-a: 4 GitHub member(s), 3 with a linked SAML identity, 1 matched" in text
    assert "Entra wants 4 person/people here: 1 matched, 1 invited, 2 not matched." in text
    assert (
        "Compared: the Entra email and UPN against the GitHub NameID, username and emails" in text
    )
    assert "Identifiers on GitHub: 1 email-like, 2 not email-like." in text


def test_by_default_only_rows_that_need_attention_are_shown() -> None:
    text = render()

    assert "sam-gh (member): not matched" in text
    assert "GitHub holds: NameID=e1002" in text
    assert "amy-gh (member): not matched" in text
    assert "sam@corp.com (wanted as member): not matched" in text
    assert "Entra holds: email=sam@corp.com, UPN=sam@corp.onmicrosoft.com" in text
    assert "jane-gh (member): matched" not in text
    assert "(1 matched member(s) not shown. Use --all to include them.)" in text


def test_members_without_an_identity_are_collapsed_into_one_line() -> None:
    text = render()

    assert "No linked SAML identity (1): bot" in text
    assert "bot (member)" not in text


def test_an_invited_person_is_labelled_invited_and_not_a_mismatch() -> None:
    text = render(show_all=True)

    assert "kim@corp.com (wanted as member): invited" in text
    assert "Invited, and has not accepted yet." in text


def test_all_includes_matches_with_the_reason_they_matched() -> None:
    text = render(show_all=True)

    assert (
        "jane-gh (member): matched to jane@corp.onmicrosoft.com [GitHub NameID = Entra email]"
    ) in text
    assert "jane@corp.com (wanted as member): matched to GitHub member jane-gh" in text
    assert "not shown" not in text
    assert "bot (member): no linked SAML identity" in text


def test_a_login_filter_shows_just_that_member_even_if_it_matched() -> None:
    text = render(login="JANE-GH")

    assert "jane-gh (member): matched to" in text
    assert "sam-gh" not in text
    assert "amy-gh" not in text
    assert "not shown" not in text


def test_a_person_filter_accepts_email_upn_or_id() -> None:
    for wanted in ("sam@corp.com", "SAM@corp.onmicrosoft.com", "sam"):
        text = render(person=wanted)

        assert "sam@corp.com (wanted as member): not matched" in text
        assert "amy@corp.com" not in text


def test_a_person_filter_also_shows_the_member_that_person_matched() -> None:
    text = render(person="jane@corp.com")

    assert "jane-gh (member): matched to" in text
    assert "jane@corp.com (wanted as member): matched to GitHub member jane-gh" in text


def test_a_person_filter_also_shows_unmatched_members_with_the_same_name() -> None:
    text = render(person="amy@corp.com")

    assert "amy@corp.com (wanted as member): not matched" in text
    assert "amy-gh (member): not matched" in text  # NameID `amy` shares the name, so a candidate
    assert "sam-gh" not in text  # an opaque ID is not a candidate for anyone
    assert "jane-gh" not in text


def test_a_long_list_of_members_without_an_identity_is_truncated() -> None:
    desired = DesiredState(
        people=people("jane"), orgs={"org-a": DesiredOrg(roles={"jane": Role.MEMBER})}
    )
    actual = ActualState(
        orgs={"org-a": ActualOrg(members={f"bot{i:02d}": Role.MEMBER for i in range(20)})}
    )

    text = "\n".join(match_lines(explain(desired, actual)))

    assert "No linked SAML identity (20): bot00" in text
    assert "and 5 more" in text
    assert "bot19" not in text


def test_nothing_needing_attention_says_so_by_omission() -> None:
    desired = DesiredState(
        people=people("jane"), orgs={"org-a": DesiredOrg(roles={"jane": Role.MEMBER})}
    )
    actual = ActualState(
        orgs={
            "org-a": ActualOrg(
                members={"jane-gh": Role.MEMBER},
                member_identities={"jane-gh": MemberIdentity(name_id="jane@corp.com")},
            )
        }
    )

    text = "\n".join(match_lines(explain(desired, actual)))

    assert "1 matched to an Entra person" in text
    assert "GitHub members:" not in text
    assert "Entra people:" not in text
