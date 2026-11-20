"""respx mock builders for GitHub's REST and GraphQL responses."""

from __future__ import annotations

import httpx
import respx
from githubkit import GitHub

from ghprov.github.app import GitHubClient
from ghprov.github.client import GitHubOrgs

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
