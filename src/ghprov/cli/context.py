"""Builds the Entra and GitHub objects the commands use. The one place that reads settings.

Commands call these through the module (`context.snapshot(...)`) so tests can replace them.
"""

from __future__ import annotations

from collections.abc import Sequence

from ghprov.config import load_settings
from ghprov.diff.planner import PlanOptions
from ghprov.github.app import GitHubAppClients, GitHubAppSettings
from ghprov.github.client import GitHubOrgs
from ghprov.identity.auth import EntraSettings, build_credential, graph_token_provider
from ghprov.identity.entra import EntraSource
from ghprov.identity.graph import GraphClient
from ghprov.pipeline import Snapshot, build_snapshot


def identity_source(orgs: Sequence[str]) -> EntraSource:
    settings = load_settings(EntraSettings)
    client = GraphClient(graph_token_provider(build_credential(settings)))
    return EntraSource(
        client,
        orgs,
        email_attribute=settings.email_attribute,
        include_guests=settings.include_guests,
        group_prefix=settings.group_prefix,
    )


def github_orgs(*, allow_writes: bool) -> GitHubOrgs:
    """Only `apply` ever asks for a client that can write."""
    clients = GitHubAppClients.from_settings(load_settings(GitHubAppSettings))
    return GitHubOrgs.from_app(clients, allow_writes=allow_writes)


def snapshot(orgs: Sequence[str], max_invites_per_org: int, plan_promotions: bool) -> Snapshot:
    options = PlanOptions(
        max_invites_per_org=max_invites_per_org or None, plan_promotions=plan_promotions
    )
    return build_snapshot(identity_source(orgs), github_orgs(allow_writes=False), orgs, options)
