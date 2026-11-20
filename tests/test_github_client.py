import httpx
import pytest
import respx
from githubkit import GitHub

from ghprov.github.app import GitHubClient
from ghprov.github.client import GitHubOrgs
from ghprov.github.errors import (
    AppNotInstalledError,
    GitHubAuthError,
    GitHubError,
    GitHubRateLimitError,
    GitHubValidationError,
    WriteDisabledError,
)
from ghprov.models import MemberIdentity, Role, Severity

API = "https://api.github.com"


def simple_user(login: str, uid: int = 1) -> dict[str, object]:
    return {
        "login": login,
        "id": uid,
        "node_id": f"N{uid}",
        "avatar_url": "https://a/x",
        "gravatar_id": "",
        "url": "https://a/x",
        "html_url": "https://a/x",
        "followers_url": "https://a/x",
        "following_url": "https://a/x",
        "gists_url": "https://a/x",
        "starred_url": "https://a/x",
        "subscriptions_url": "https://a/x",
        "organizations_url": "https://a/x",
        "repos_url": "https://a/x",
        "events_url": "https://a/x",
        "received_events_url": "https://a/x",
        "type": "User",
        "site_admin": False,
    }


def invitation(
    inv_id: int,
    *,
    email: str | None = None,
    login: str | None = None,
    role: str = "direct_member",
    failed_reason: str | None = None,
) -> dict[str, object]:
    return {
        "id": inv_id,
        "login": login,
        "email": email,
        "role": role,
        "created_at": "2026-11-01T12:00:00Z",
        "failed_at": "2026-11-09T12:00:00Z" if failed_reason else None,
        "failed_reason": failed_reason,
        "inviter": simple_user("owner"),
        "team_count": 0,
        "node_id": f"I{inv_id}",
        "invitation_teams_url": "https://a/x",
    }


def team(team_id: int, slug: str) -> dict[str, object]:
    return {
        "id": team_id,
        "node_id": f"T{team_id}",
        "name": slug,
        "slug": slug,
        "description": None,
        "privacy": "closed",
        "permission": "pull",
        "url": "https://a/x",
        "html_url": "https://a/x",
        "members_url": "https://a/x",
        "repositories_url": "https://a/x",
        "type": "organization",
        "organization_id": 1,
        "parent": None,
    }


def make_client() -> GitHubClient:
    return GitHub("tok", http_cache=False, auto_retry=False)


def orgs_client(**kwargs: object) -> GitHubOrgs:
    gh = make_client()
    return GitHubOrgs(lambda org: gh, **kwargs)  # type: ignore[arg-type]


def saml_identity(
    login: str | None, name_id: str, *, username: str | None = None, emails: tuple[str, ...] = ()
) -> dict[str, object]:
    """A GraphQL externalIdentities node. `login=None` is an identity not linked to a user."""
    return {
        "user": {"login": login} if login else None,
        "samlIdentity": {
            "nameId": name_id,
            "username": username,
            "emails": [{"value": e} for e in emails],
        },
    }


def saml_response(
    nodes: list[dict[str, object]], *, has_next: bool = False, cursor: str = "c"
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": {
                "organization": {
                    "samlIdentityProvider": {
                        "externalIdentities": {
                            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
                            "nodes": nodes,
                        }
                    }
                }
            }
        },
    )


NO_SAML_PROVIDER = httpx.Response(
    200, json={"data": {"organization": {"samlIdentityProvider": None}}}
)


def mock_org(
    org: str = "org-a",
    *,
    members: list[str] | None = None,
    admins: list[str] | None = None,
    teams: list[dict[str, object]] | None = None,
    pending: list[dict[str, object]] | None = None,
    failed: list[dict[str, object]] | None = None,
    identities: list[dict[str, object]] | None = None,
) -> None:
    respx.get(f"{API}/orgs/{org}/members", params={"role": "member"}).mock(
        return_value=httpx.Response(200, json=[simple_user(m) for m in members or []])
    )
    respx.get(f"{API}/orgs/{org}/members", params={"role": "admin"}).mock(
        return_value=httpx.Response(200, json=[simple_user(a) for a in admins or []])
    )
    respx.get(f"{API}/orgs/{org}/invitations").mock(
        return_value=httpx.Response(200, json=pending or [])
    )
    respx.get(f"{API}/orgs/{org}/failed_invitations").mock(
        return_value=httpx.Response(200, json=failed or [])
    )
    respx.get(f"{API}/orgs/{org}/teams").mock(return_value=httpx.Response(200, json=teams or []))
    respx.post(f"{API}/graphql").mock(return_value=saml_response(identities or []))


@respx.mock
def test_reads_members_roles_invitations_teams_and_saml_identities() -> None:
    mock_org(
        members=["Jane"],
        admins=["Sam"],
        teams=[team(7, "platform"), team(8, "sre")],
        pending=[
            invitation(1, email="new@corp.com"),
            invitation(2, email="boss@corp.com", role="admin"),
            invitation(3, login="x", role="billing_manager"),
        ],
        failed=[invitation(4, email="old@corp.com", failed_reason="Invitation expired")],
        identities=[
            saml_identity("Jane", "Jane.Doe@Corp.com", username="jdoe", emails=("Jane@Corp.com",))
        ],
    )
    respx.get(f"{API}/orgs/org-a/teams/platform/members").mock(
        return_value=httpx.Response(200, json=[simple_user("Jane")])
    )

    state = orgs_client().fetch_actual(["ORG-A"], {"org-a": ["platform"]})

    org = state.orgs["org-a"]
    assert org.members == {"jane": Role.MEMBER, "sam": Role.ADMIN}
    assert org.member_identities == {
        "jane": MemberIdentity(
            name_id="jane.doe@corp.com", username="jdoe", emails=frozenset({"jane@corp.com"})
        )
    }
    assert org.member_identities["jane"].identifiers() == {
        "jane.doe@corp.com",
        "jdoe",
        "jane@corp.com",
    }
    assert org.teams["platform"].id == 7
    assert org.teams["platform"].members == frozenset({"jane"})
    assert org.teams["sre"].members is None  # not managed, so members were not loaded
    by_id = {i.id: i for i in org.invitations}
    assert by_id[1].email == "new@corp.com"
    assert by_id[1].role is Role.MEMBER
    assert by_id[2].role is Role.ADMIN
    assert by_id[3].role is None
    assert by_id[4].failed is True
    assert by_id[4].failed_reason == "Invitation expired"
    assert not state.problems


@respx.mock
def test_saml_identities_are_paged_and_unlinked_ones_are_skipped() -> None:
    mock_org(members=["jane", "sam"])
    route = respx.post(f"{API}/graphql").mock(
        side_effect=[
            saml_response(
                [saml_identity("jane", "jane@corp.com"), saml_identity(None, "ghost@corp.com")],
                has_next=True,
                cursor="c1",
            ),
            saml_response([saml_identity("sam", "sam@corp.com")]),
        ]
    )

    state = orgs_client().fetch_actual(["org-a"])

    assert set(state.orgs["org-a"].member_identities) == {"jane", "sam"}
    assert route.call_count == 2
    assert b'"cursor":"c1"' in route.calls[1].request.read()
    assert not state.problems


@respx.mock
def test_org_without_a_saml_provider_warns_and_mentions_enterprise_level_saml() -> None:
    mock_org(members=["jane"])
    respx.post(f"{API}/graphql").mock(return_value=NO_SAML_PROVIDER)

    state = orgs_client().fetch_actual(["org-a"])

    assert "org-a" in state.orgs
    problem = next(p for p in state.problems if p.code == "saml_not_configured")
    assert problem.severity is Severity.WARNING
    assert "enterprise" in problem.message
    assert "Members' permission" in problem.message


@respx.mock
def test_saml_paging_that_does_not_advance_stops_with_a_warning() -> None:
    mock_org(members=["jane"])
    respx.post(f"{API}/graphql").mock(
        return_value=saml_response([saml_identity("jane", "j@corp.com")], has_next=True, cursor="c")
    )

    state = orgs_client().fetch_actual(["org-a"])

    problem = next(p for p in state.problems if p.code == "identities_unavailable")
    assert "did not advance" in problem.message


@respx.mock
def test_missing_managed_team_is_reported_not_created() -> None:
    mock_org(members=["jane"], identities=[saml_identity("jane", "jane@corp.com")])

    state = orgs_client().fetch_actual(["org-a"], {"org-a": ["platform"]})

    problem = next(p for p in state.problems if p.code == "team_not_found")
    assert problem.severity is Severity.WARNING
    assert "never created automatically" in problem.message
    assert "org-a" in state.orgs


@respx.mock
def test_identity_lookup_failure_only_warns_and_keeps_the_org() -> None:
    mock_org(members=["jane"])
    respx.post(f"{API}/graphql").mock(
        return_value=httpx.Response(200, json={"errors": [{"message": "Forbidden"}]})
    )

    state = orgs_client().fetch_actual(["org-a"])

    assert state.orgs["org-a"].members == {"jane": Role.MEMBER}
    problem = next(p for p in state.problems if p.code == "identities_unavailable")
    assert problem.severity is Severity.WARNING
    assert "Forbidden" in problem.message


@respx.mock
def test_members_without_any_linked_identity_explain_the_likely_cause() -> None:
    mock_org(members=["jane"], identities=[])

    state = orgs_client().fetch_actual(["org-a"])

    message = next(p.message for p in state.problems if p.code == "no_saml_identities")
    assert "sign in through SSO" in message


@respx.mock
def test_org_with_no_visible_members_is_flagged() -> None:
    mock_org()

    state = orgs_client().fetch_actual(["org-a"])

    assert "no_members_visible" in {p.code for p in state.problems}


@respx.mock
def test_one_failing_org_is_skipped_and_the_others_are_still_read() -> None:
    mock_org("org-b", members=["sam"], identities=[saml_identity("sam", "sam@corp.com")])
    respx.get(f"{API}/orgs/org-a/members").mock(
        return_value=httpx.Response(403, json={"message": "Resource not accessible"})
    )

    state = orgs_client().fetch_actual(["org-a", "org-b"])

    assert set(state.orgs) == {"org-b"}
    problem = next(p for p in state.problems if p.org == "org-a")
    assert problem.severity is Severity.ERROR
    assert problem.code == "read_failed"
    assert "GET /orgs/org-a/members returned 403" in problem.message
    assert "Resource not accessible" in problem.message
    assert "Members' permission" in problem.message


def test_org_without_an_installation_is_reported_and_skipped() -> None:
    def client_for(org: str) -> GitHubClient:
        raise AppNotInstalledError(f"not installed on '{org}'")

    state = GitHubOrgs(client_for).fetch_actual(["org-a"])

    assert not state.orgs
    assert state.problems[0].code == "app_not_installed"
    assert state.problems[0].severity is Severity.ERROR


@respx.mock
def test_unexpected_response_shape_is_a_clear_error() -> None:
    mock_org(members=["jane"])
    respx.get(f"{API}/orgs/org-a/members", params={"role": "member"}).mock(
        return_value=httpx.Response(200, json=[{"login": "jane"}])
    )

    state = orgs_client().fetch_actual(["org-a"])

    assert not state.orgs
    assert "unexpected shape" in state.problems[0].message


@respx.mock
def test_writes_are_refused_by_default_without_any_request() -> None:
    client = orgs_client()

    with pytest.raises(WriteDisabledError, match="read-only"):
        client.invite("org-a", email="new@corp.com", role=Role.MEMBER)
    with pytest.raises(WriteDisabledError):
        client.set_role("org-a", "jane", Role.ADMIN)
    with pytest.raises(WriteDisabledError):
        client.add_to_team("org-a", "platform", "jane")

    assert not respx.calls


@respx.mock
def test_invite_sends_email_role_and_team_ids() -> None:
    route = respx.post(f"{API}/orgs/org-a/invitations").mock(
        return_value=httpx.Response(201, json=invitation(9, email="new@corp.com", role="admin"))
    )

    result = orgs_client(allow_writes=True).invite(
        "org-a", email="new@corp.com", role=Role.ADMIN, team_ids=[7, 8]
    )

    assert route.calls.last.request.read() == (
        b'{"email":"new@corp.com","role":"admin","team_ids":[7,8]}'
    )
    assert result.id == 9
    assert result.role is Role.ADMIN


@respx.mock
def test_set_role_and_team_add_send_the_expected_requests() -> None:
    membership = respx.put(f"{API}/orgs/org-a/memberships/jane").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://a/x",
                "state": "active",
                "role": "admin",
                "organization_url": "https://a/x",
                "organization": {
                    "login": "org-a",
                    "id": 1,
                    "node_id": "O1",
                    "url": "https://a/x",
                    "repos_url": "https://a/x",
                    "events_url": "https://a/x",
                    "hooks_url": "https://a/x",
                    "issues_url": "https://a/x",
                    "members_url": "https://a/x",
                    "public_members_url": "https://a/x",
                    "avatar_url": "https://a/x",
                    "description": None,
                },
                "user": None,
            },
        )
    )
    team_add = respx.put(f"{API}/orgs/org-a/teams/platform/memberships/jane").mock(
        return_value=httpx.Response(
            200, json={"url": "https://a/x", "role": "member", "state": "active"}
        )
    )
    client = orgs_client(allow_writes=True)

    client.set_role("org-a", "jane", Role.ADMIN)
    client.add_to_team("org-a", "platform", "jane")

    assert membership.calls.last.request.read() == b'{"role":"admin"}'
    assert team_add.calls.last.request.read() == b'{"role":"member"}'


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@respx.mock
def test_writes_are_paced() -> None:
    respx.post(f"{API}/orgs/org-a/invitations").mock(
        return_value=httpx.Response(201, json=invitation(9, email="a@corp.com"))
    )
    clock = FakeClock()
    client = orgs_client(
        allow_writes=True,
        write_interval=2.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    for _ in range(3):
        client.invite("org-a", email="a@corp.com", role=Role.MEMBER)

    assert clock.sleeps == [2.0, 2.0]


@respx.mock
def test_invite_validation_error_includes_github_details_and_the_cap_hint() -> None:
    respx.post(f"{API}/orgs/org-a/invitations").mock(
        return_value=httpx.Response(
            422,
            json={
                "message": "Validation Failed",
                "errors": [{"message": "Invitee is already a part of this organization"}],
            },
        )
    )

    with pytest.raises(GitHubValidationError) as excinfo:
        orgs_client(allow_writes=True).invite("org-a", email="x@corp.com", role=Role.MEMBER)

    text = str(excinfo.value)
    assert "Failed to invite x@corp.com to org 'org-a'" in text
    assert "POST /orgs/org-a/invitations returned 422" in text
    assert excinfo.value.details == ["Invitee is already a part of this organization"]
    assert "50 invitations per org per 24 hours" in text


@respx.mock
def test_primary_rate_limit_is_translated_with_retry_after() -> None:
    respx.post(f"{API}/orgs/org-a/invitations").mock(
        return_value=httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "4102444800"},
            json={"message": "API rate limit exceeded"},
        )
    )

    with pytest.raises(GitHubRateLimitError) as excinfo:
        orgs_client(allow_writes=True).invite("org-a", email="x@corp.com", role=Role.MEMBER)

    assert excinfo.value.retry_after is not None
    assert excinfo.value.retry_after > 0
    assert "POST /orgs/org-a/invitations" in str(excinfo.value)


@respx.mock
def test_server_error_names_the_request() -> None:
    respx.put(f"{API}/orgs/org-a/memberships/jane").mock(return_value=httpx.Response(500))

    with pytest.raises(GitHubError, match=r"Failed to set jane.*PUT /orgs/org-a/memberships/jane"):
        orgs_client(allow_writes=True).set_role("org-a", "jane", Role.ADMIN)


@respx.mock
def test_forbidden_write_points_at_app_permissions() -> None:
    respx.put(f"{API}/orgs/org-a/teams/x/memberships/jane").mock(
        return_value=httpx.Response(403, json={"message": "Must have admin rights"})
    )

    with pytest.raises(GitHubAuthError, match="Members' permission"):
        orgs_client(allow_writes=True).add_to_team("org-a", "x", "jane")
