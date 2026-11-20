from collections.abc import Iterator
from typing import Any

import pytest

from ghprov.identity.entra import EntraEmptyError, EntraSource
from ghprov.identity.graph import GraphAuthError, GraphError
from ghprov.models import Role, Severity


class FakeGraph:
    """Serves /groups and /groups/{id}/transitiveMembers from in-memory data."""

    def __init__(self, groups: list[dict[str, Any]], members: dict[str, list[dict[str, Any]]]):
        self.groups = groups
        self.members = members
        self.fail_on: str | None = None
        self.fail_listing = False

    def get_paged(
        self, path: str, params: dict[str, str] | None = None
    ) -> Iterator[dict[str, Any]]:
        if path == "/groups":
            if self.fail_listing:
                raise GraphAuthError("403 forbidden", status=403)
            yield from self.groups
            return
        group_id = path.split("/")[2]
        if group_id == self.fail_on:
            raise GraphError("boom", status=500)
        yield from self.members.get(group_id, [])


def group(
    gid: str, name: str, *, security: bool = True, types: list[str] | None = None
) -> dict[str, Any]:
    return {"id": gid, "displayName": name, "securityEnabled": security, "groupTypes": types or []}


def user(
    uid: str, mail: str | None = None, *, enabled: bool = True, kind: str = "Member"
) -> dict[str, Any]:
    return {
        "id": uid,
        "displayName": uid,
        "mail": mail if mail is not None else f"{uid}@corp.com",
        "userPrincipalName": f"{uid}@corp.com",
        "accountEnabled": enabled,
        "userType": kind,
    }


def codes(state: Any, severity: Severity | None = None) -> set[str]:
    return {p.code for p in state.problems if severity is None or p.severity == severity}


def source(graph: FakeGraph, orgs: list[str] | None = None, **kwargs: Any) -> EntraSource:
    return EntraSource(graph, orgs or ["org-a", "org-b"], **kwargs)


def test_builds_roles_and_teams_with_admin_winning() -> None:
    graph = FakeGraph(
        [
            group("g1", "gh-org-a-members"),
            group("g2", "gh-org-a-admins"),
            group("g3", "gh-org-a-team-platform"),
        ],
        {
            "g1": [user("jane"), user("sam")],
            "g2": [user("sam")],
            "g3": [user("jane")],
        },
    )

    state = source(graph).fetch_desired()

    org = state.orgs["org-a"]
    assert org.roles == {"jane": Role.MEMBER, "sam": Role.ADMIN}
    assert org.teams == {"platform": frozenset({"jane"})}
    assert state.people["jane"].email == "jane@corp.com"
    assert "org-b" not in state.orgs
    assert "no_groups" in codes(state, Severity.WARNING)


def test_disabled_users_are_recorded_but_never_desired() -> None:
    graph = FakeGraph(
        [group("g1", "gh-org-a-members"), group("g2", "gh-org-a-team-x")],
        {"g1": [user("jane"), user("gone", enabled=False)], "g2": [user("gone", enabled=False)]},
    )

    state = source(graph).fetch_desired()

    assert set(state.orgs["org-a"].roles) == {"jane"}
    assert state.orgs["org-a"].teams["x"] == frozenset()
    assert state.people["gone"].account_enabled is False
    assert "disabled_user" in codes(state)


def test_guests_are_excluded_by_default_and_included_on_request() -> None:
    graph = FakeGraph(
        [group("g1", "gh-org-a-members")], {"g1": [user("jane"), user("ext", kind="Guest")]}
    )

    assert set(source(graph).fetch_desired().orgs["org-a"].roles) == {"jane"}
    assert set(source(graph, include_guests=True).fetch_desired().orgs["org-a"].roles) == {
        "jane",
        "ext",
    }


def test_email_attribute_is_configurable_and_normalized() -> None:
    raw = user("jane", mail="Other@Corp.com")
    graph = FakeGraph([group("g1", "gh-org-a-members")], {"g1": [raw]})

    assert source(graph).fetch_desired().people["jane"].email == "other@corp.com"
    upn = source(graph, email_attribute="userPrincipalName").fetch_desired().people["jane"]
    assert upn.email == "jane@corp.com"


def test_user_without_email_is_kept_but_reported() -> None:
    raw = user("jane")
    raw["mail"] = None
    graph = FakeGraph([group("g1", "gh-org-a-members")], {"g1": [raw]})

    state = source(graph).fetch_desired()

    assert state.people["jane"].email is None
    assert "missing_email" in codes(state, Severity.WARNING)


def test_non_security_group_excludes_its_org_only() -> None:
    graph = FakeGraph(
        [
            group("g1", "gh-org-a-admins", security=False, types=["Unified"]),
            group("g2", "gh-org-a-members"),
            group("g3", "gh-org-b-members"),
        ],
        {"g2": [user("jane")], "g3": [user("sam")]},
    )

    state = source(graph).fetch_desired()

    assert set(state.orgs) == {"org-b"}
    assert "not_security_group" in codes(state, Severity.ERROR)


def test_duplicate_group_names_exclude_the_org() -> None:
    graph = FakeGraph(
        [
            group("g1", "gh-org-a-admins"),
            group("g2", "gh-org-a-admins"),
            group("g3", "gh-org-b-members"),
        ],
        {"g3": [user("sam")]},
    )

    state = source(graph).fetch_desired()

    assert set(state.orgs) == {"org-b"}
    assert "duplicate_group" in codes(state, Severity.ERROR)
    message = next(p.message for p in state.problems if p.code == "duplicate_group")
    assert "id g1" in message
    assert "id g2" in message
    graph = FakeGraph(
        [group("g1", "gh-a-team-b-members"), group("g2", "gh-c-members")],
        {"g2": [user("sam")]},
    )

    state = EntraSource(graph, ["a", "a-team-b", "c"]).fetch_desired()

    assert set(state.orgs) == {"c"}
    assert "ambiguous_group" in codes(state, Severity.ERROR)


def test_org_with_only_team_groups_is_not_managed() -> None:
    graph = FakeGraph(
        [group("g1", "gh-org-a-team-x"), group("g2", "gh-org-b-members")],
        {"g1": [user("jane")], "g2": [user("sam")]},
    )

    state = source(graph).fetch_desired()

    assert set(state.orgs) == {"org-b"}
    assert "missing_org_group" in codes(state, Severity.ERROR)


def test_team_member_outside_org_groups_is_warned() -> None:
    graph = FakeGraph(
        [group("g1", "gh-org-a-members"), group("g2", "gh-org-a-team-x")],
        {"g1": [user("jane")], "g2": [user("jane"), user("sam")]},
    )

    assert "team_member_not_in_org" in codes(source(graph).fetch_desired(), Severity.WARNING)


def test_group_for_unconfigured_org_is_only_a_warning() -> None:
    graph = FakeGraph(
        [
            group("g1", "gh-org-z-members"),
            group("g2", "gh-org-a-members"),
            group("g3", "unrelated"),
        ],
        {"g2": [user("jane")]},
    )

    state = source(graph).fetch_desired()

    assert "org-a" in state.orgs
    assert "unrecognized_group" in codes(state, Severity.WARNING)
    assert not codes(state, Severity.ERROR)


def test_typo_in_members_group_excludes_org_instead_of_managing_only_admins() -> None:
    graph = FakeGraph(
        [
            group("g1", "gh-org-a-membres"),
            group("g2", "gh-org-a-admins"),
            group("g3", "gh-org-b-members"),
        ],
        {"g1": [user("jane")], "g2": [user("sam")], "g3": [user("kim")]},
    )

    state = source(graph).fetch_desired()

    assert set(state.orgs) == {"org-b"}
    message = next(p.message for p in state.problems if p.code == "malformed_group_name")
    assert "gh-org-a-membres" in message
    assert "'membres' is not a known role" in message
    assert "gh-org-a-members" in message


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("gh-org-a-team-Bad_Slug", "team slug 'bad_slug' must use only"),
        ("gh-org-a-team-", "team slug after 'team-' is empty"),
        ("gh-org-a-", "no role suffix"),
    ],
)
def test_malformed_group_message_explains_why(name: str, reason: str) -> None:
    graph = FakeGraph([group("g1", name), group("g2", "gh-org-b-members")], {"g2": [user("sam")]})

    state = source(graph).fetch_desired()

    message = next(p.message for p in state.problems if p.code == "malformed_group_name")
    assert reason in message


def test_no_manageable_orgs_error_lists_every_problem() -> None:
    graph = FakeGraph([group("g1", "gh-org-a-membres"), group("g2", "gh-org-z-members")], {})

    with pytest.raises(EntraEmptyError) as excinfo:
        source(graph).fetch_desired()

    text = str(excinfo.value)
    assert "['org-a', 'org-b']" in text
    assert "malformed_group_name" in text
    assert "unrecognized_group" in text
    assert {p.code for p in excinfo.value.problems} == {
        "malformed_group_name",
        "unrecognized_group",
        "no_groups",
    }


def test_no_groups_at_all_error_suggests_what_to_check() -> None:
    with pytest.raises(EntraEmptyError, match=r"returned no groups.*GroupMember\.Read\.All"):
        source(FakeGraph([], {})).fetch_desired()


def test_member_read_failure_names_the_group_and_keeps_the_error_details() -> None:
    graph = FakeGraph(
        [group("g1", "gh-org-a-members"), group("g2", "gh-org-b-members")],
        {"g1": [user("jane")], "g2": [user("sam")]},
    )
    graph.fail_on = "g2"

    with pytest.raises(GraphError) as excinfo:
        source(graph).fetch_desired()

    assert "gh-org-b-members" in str(excinfo.value)
    assert "id g2" in str(excinfo.value)
    assert "boom" in str(excinfo.value)
    assert excinfo.value.status == 500


def test_group_listing_failure_keeps_error_type() -> None:
    graph = FakeGraph([], {})
    graph.fail_listing = True

    with pytest.raises(GraphAuthError, match=r"Failed to list Entra groups.*403 forbidden"):
        source(graph).fetch_desired()


def test_user_without_id_fails_loudly_with_the_group_name() -> None:
    graph = FakeGraph([group("g1", "gh-org-a-members")], {"g1": [{"mail": "x@corp.com"}]})

    with pytest.raises(GraphError, match=r"member without an id in group 'gh-org-a-members'"):
        source(graph).fetch_desired()
