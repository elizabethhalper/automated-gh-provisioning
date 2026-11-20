import pytest

from ghprov.identity.naming import GroupKind, GroupRef, parse_group_name

ORGS = ["org-a", "org-b", "my-org"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gh-org-a-members", [GroupRef("org-a", GroupKind.MEMBERS)]),
        ("gh-org-a-admins", [GroupRef("org-a", GroupKind.ADMINS)]),
        ("gh-org-a-team-platform", [GroupRef("org-a", GroupKind.TEAM, "platform")]),
        ("gh-my-org-team-data-eng", [GroupRef("my-org", GroupKind.TEAM, "data-eng")]),
        ("GH-Org-A-Members", [GroupRef("org-a", GroupKind.MEMBERS)]),
        ("  gh-org-a-members ", [GroupRef("org-a", GroupKind.MEMBERS)]),
    ],
)
def test_parses_valid_names(name: str, expected: list[GroupRef]) -> None:
    assert parse_group_name(name, ORGS) == expected


@pytest.mark.parametrize(
    "name",
    [
        "org-a-members",  # missing prefix
        "gh-org-c-members",  # unknown org
        "gh-org-a-owners",  # unknown role
        "gh-org-a-team-",  # empty slug
        "gh-org-a-team-Bad_Slug",  # invalid slug characters
        "gh-org-a",  # no role
    ],
)
def test_rejects_invalid_names(name: str) -> None:
    assert parse_group_name(name, ORGS) == []


def test_hyphenated_org_prefixes_are_reported_as_ambiguous() -> None:
    refs = parse_group_name("gh-a-team-b-members", ["a", "a-team-b"])
    assert {(r.org, r.kind, r.team_slug) for r in refs} == {
        ("a", GroupKind.TEAM, "b-members"),
        ("a-team-b", GroupKind.MEMBERS, None),
    }
