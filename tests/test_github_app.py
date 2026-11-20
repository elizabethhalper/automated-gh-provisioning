from pathlib import Path

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from ghprov.errors import ConfigError
from ghprov.github.app import GitHubAppClients, GitHubAppSettings
from ghprov.github.client import GitHubOrgs
from ghprov.github.errors import AppNotInstalledError, GitHubAuthError

API = "https://api.github.com"


def make_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


PEM = make_pem()


def installation(inst_id: int, login: str, kind: str = "Organization") -> dict[str, object]:
    return {
        "id": inst_id,
        "account": {
            "login": login,
            "id": inst_id,
            "node_id": f"N{inst_id}",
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
            "type": kind,
            "site_admin": False,
        },
        "repository_selection": "all",
        "access_tokens_url": "https://a/x",
        "repositories_url": "https://a/x",
        "html_url": "https://a/x",
        "app_id": 1,
        "target_id": inst_id,
        "target_type": kind,
        "permissions": {},
        "events": [],
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "single_file_name": None,
        "app_slug": "ghprov",
        "suspended_by": None,
        "suspended_at": None,
    }


@respx.mock
def test_discovers_org_installations_and_ignores_user_installs() -> None:
    route = respx.get(f"{API}/app/installations").mock(
        return_value=httpx.Response(
            200,
            json=[
                installation(11, "Org-A"),
                installation(12, "org-b"),
                installation(13, "someone", kind="User"),
            ],
        )
    )

    clients = GitHubAppClients("123", PEM)

    assert clients.installations() == {"org-a": 11, "org-b": 12}
    clients.installations()
    assert route.call_count == 1  # cached
    assert route.calls.last.request.headers["Authorization"].startswith("Bearer ey")


@respx.mock
def test_org_without_installation_lists_where_the_app_is_installed() -> None:
    respx.get(f"{API}/app/installations").mock(
        return_value=httpx.Response(200, json=[installation(11, "org-a")])
    )

    with pytest.raises(AppNotInstalledError) as excinfo:
        GitHubAppClients("123", PEM).for_org("org-z")

    text = str(excinfo.value)
    assert "org 'org-z'" in text
    assert "['org-a']" in text
    assert "Ask an org owner" in text


@respx.mock
def test_rejected_app_credentials_explain_what_to_check() -> None:
    respx.get(f"{API}/app/installations").mock(
        return_value=httpx.Response(401, json={"message": "A JSON web token could not be decoded"})
    )

    with pytest.raises(GitHubAuthError, match=r"Failed to list the GitHub App's installations"):
        GitHubAppClients("123", PEM).installations()


def test_unusable_private_key_fails_fast_with_a_clear_message() -> None:
    with pytest.raises(GitHubAuthError, match=r"not a usable RSA private key.*BEGIN and END"):
        GitHubAppClients("123", "not a pem")


def test_private_key_with_flattened_newlines_is_restored() -> None:
    flattened = PEM.strip().replace("\n", "\\n")
    settings = GitHubAppSettings(_env_file=None, id="1", private_key=SecretStr(flattened))

    assert settings.read_private_key() == PEM.strip().replace("\\n", "\n")
    GitHubAppClients("1", settings.read_private_key())  # parses as a real key


def test_private_key_can_be_read_from_a_file(tmp_path: Path) -> None:
    key_file = tmp_path / "app.pem"
    key_file.write_text(PEM)

    settings = GitHubAppSettings(_env_file=None, id="1", private_key_path=key_file)

    assert settings.read_private_key() == PEM


def test_missing_private_key_settings_are_explained(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="GH_APP_PRIVATE_KEY"):
        GitHubAppSettings(_env_file=None, id="1").read_private_key()
    with pytest.raises(ConfigError, match=r"GH_APP_PRIVATE_KEY_PATH.*missing\.pem"):
        GitHubAppSettings(
            _env_file=None, id="1", private_key_path=tmp_path / "missing.pem"
        ).read_private_key()


@respx.mock
def test_org_reads_use_a_per_installation_token_end_to_end() -> None:
    from test_github_client import mock_org, saml_identity

    respx.get(f"{API}/app/installations").mock(
        return_value=httpx.Response(200, json=[installation(11, "org-a")])
    )
    token_route = respx.post(f"{API}/app/installations/11/access_tokens").mock(
        return_value=httpx.Response(
            201,
            json={
                "token": "ghs_installation_token",
                "expires_at": "2099-01-01T00:00:00Z",
                "permissions": {},
                "repository_selection": "all",
            },
        )
    )
    mock_org("org-a", members=["jane"], identities=[saml_identity("jane", "jane@corp.com")])

    state = GitHubOrgs.from_app(GitHubAppClients("123", PEM)).fetch_actual(["org-a"])

    assert set(state.orgs) == {"org-a"}
    assert token_route.calls.last.request.headers["Authorization"].startswith("Bearer ey")
    members_call = next(c for c in respx.calls if c.request.url.path == "/orgs/org-a/members")
    assert members_call.request.headers["Authorization"] == "token ghs_installation_token"
