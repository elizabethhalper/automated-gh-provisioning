import pytest

from ghprov.errors import ConfigError
from ghprov.orgs import parse_orgs


@pytest.mark.parametrize(
    "value",
    [
        "org-a org-b",
        "org-a,org-b",
        "org-a, org-b",
        "org-a ,org-b",
        "org-a,  org-b",
        "org-a,org-b,",
        ",org-a,,org-b",
        "  org-a\torg-b\n",
        "org-a , org-b ,",
    ],
)
def test_commas_and_whitespace_both_separate_orgs(value: str) -> None:
    assert parse_orgs([value]) == ["org-a", "org-b"]


def test_several_values_are_combined_in_order() -> None:
    assert parse_orgs(["org-a,org-b", "org-c", "org-d org-e"]) == [
        "org-a",
        "org-b",
        "org-c",
        "org-d",
        "org-e",
    ]


def test_names_are_lowercased_and_duplicates_removed_keeping_the_first() -> None:
    assert parse_orgs(["Org-A,org-b", "ORG-A", "org-B"]) == ["org-a", "org-b"]


@pytest.mark.parametrize(
    "name",
    ["a", "9", "org-a", "a" * 39, "my--org", "Org1-Two3"],
)
def test_valid_org_names_are_accepted(name: str) -> None:
    assert parse_orgs([name]) == [name.lower()]


@pytest.mark.parametrize(
    "name",
    [
        "org;org",
        "org_a",
        "org.a",
        "-org",
        "org-",
        "a" * 40,
        "https://github.com/org-a",
        "github.com/org-a",
        "org/a",
        "'org-a'",
        '"org-a"',
        "org@a",
        "org-a:org-b",
    ],
)
def test_invalid_org_names_are_rejected(name: str) -> None:
    with pytest.raises(ConfigError, match="Invalid org name"):
        parse_orgs([name])


def test_every_invalid_name_is_listed_once_and_the_fix_is_explained() -> None:
    with pytest.raises(ConfigError) as excinfo:
        parse_orgs(["org-a;org-b", "good-org", "https://github.com/x", "org-a;org-b"])

    text = str(excinfo.value)
    assert text.count("'org-a;org-b'") == 1
    assert "'https://github.com/x'" in text
    assert "good-org" not in text
    assert "separate several orgs with spaces or commas" in text
    assert "not a URL" in text
    assert "GHPROV_ORGS" in text


def test_one_bad_name_rejects_the_whole_list_instead_of_managing_fewer_orgs() -> None:
    with pytest.raises(ConfigError):
        parse_orgs(["org-a org-b;org-c"])


@pytest.mark.parametrize("values", [[], [""], ["  "], [",", ", ,"], ["", " , "]])
def test_an_empty_list_is_an_error(values: list[str]) -> None:
    with pytest.raises(ConfigError, match="No orgs configured"):
        parse_orgs(values)
