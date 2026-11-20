"""Reads a member's SAML identity from GitHub's GraphQL API (organization-level SAML only)."""

from __future__ import annotations

from typing import Any

from ghprov.github.app import GitHubClient
from ghprov.github.errors import GitHubError, GitHubNotFoundError
from ghprov.models import MemberIdentity

# GitHub documents this field as visible to a GitHub App whose installation token has Members
# read or write. For enterprise-level SAML the identities live on the enterprise instead, and
# Apps cannot read them.
_QUERY = """
query($org: String!, $cursor: String) {
  organization(login: $org) {
    samlIdentityProvider {
      externalIdentities(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          user { login }
          samlIdentity { nameId username emails { value } }
        }
      }
    }
  }
}
"""


def read_saml_identities(gh: GitHubClient, org: str) -> dict[str, MemberIdentity] | None:
    """Return login to SAML identity, or None if the org has no SAML provider visible to us.

    Paginates by hand, because githubkit's paginator fails on a null provider and the null
    case is exactly what we need to report.
    """
    identities: dict[str, MemberIdentity] = {}
    cursor: str | None = None
    while True:
        data = gh.graphql.request(_QUERY, {"org": org, "cursor": cursor})
        organization = data["organization"]
        if organization is None:
            raise GitHubNotFoundError(f"GraphQL returned no organization named '{org}'.")
        provider = organization["samlIdentityProvider"]
        if provider is None:
            return None

        connection = provider["externalIdentities"]
        for node in connection["nodes"] or []:
            login = (node.get("user") or {}).get("login")
            saml = node.get("samlIdentity")
            # An identity with no GitHub user is not linked yet, so it can't be matched.
            if login and saml:
                identities[login.lower()] = _to_identity(saml)

        page = connection["pageInfo"]
        if not page["hasNextPage"]:
            return identities
        if page["endCursor"] == cursor:
            raise GitHubError("GraphQL pagination did not advance; stopping to avoid a loop.")
        cursor = page["endCursor"]


def _to_identity(saml: dict[str, Any]) -> MemberIdentity:
    # MemberIdentity normalizes case and whitespace itself.
    return MemberIdentity(
        name_id=saml.get("nameId"),
        username=saml.get("username"),
        emails=frozenset(
            str(item["value"]) for item in saml.get("emails") or [] if item.get("value")
        ),
    )
