from pathlib import Path

import httpx
import pytest
import respx
from azure.core.credentials import AccessToken
from azure.core.exceptions import ClientAuthenticationError
from pydantic import SecretStr

from ghprov.errors import ConfigError
from ghprov.identity.auth import (
    CredentialError,
    EntraSettings,
    build_credential,
    fetch_github_oidc_token,
    graph_token_provider,
    resolve_auth_method,
)


def settings(
    client_secret: SecretStr | None = None, certificate_path: Path | None = None
) -> EntraSettings:
    return EntraSettings(
        _env_file=None,
        tenant_id="t",
        client_id="c",
        client_secret=client_secret,
        certificate_path=certificate_path,
    )


CI_ENV = {
    "ACTIONS_ID_TOKEN_REQUEST_URL": "https://gh/oidc?x=1",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "rt",
}


def test_auto_prefers_configured_secret_then_ci() -> None:
    assert resolve_auth_method(settings(client_secret=SecretStr("s")), {}) == "secret"
    assert resolve_auth_method(settings(), CI_ENV) == "github_oidc"


def test_auto_with_secret_and_certificate_is_ambiguous() -> None:
    with pytest.raises(ConfigError, match="ENTRA_AUTH_METHOD"):
        resolve_auth_method(
            settings(client_secret=SecretStr("s"), certificate_path=Path("/c.pem")), {}
        )


def test_auto_without_any_credential_explains_options() -> None:
    with pytest.raises(ConfigError, match="id-token: write"):
        resolve_auth_method(settings(), {})


@respx.mock
def test_fetches_github_oidc_token_with_entra_audience() -> None:
    route = respx.get("https://gh/oidc").mock(
        return_value=httpx.Response(200, json={"value": "jwt"})
    )

    assert fetch_github_oidc_token(CI_ENV) == "jwt"

    request = route.calls.last.request
    assert request.url.params["audience"] == "api://AzureADTokenExchange"
    assert request.url.params["x"] == "1"
    assert request.headers["Authorization"] == "Bearer rt"


@respx.mock
def test_oidc_http_error_points_at_workflow_permissions() -> None:
    respx.get("https://gh/oidc").mock(return_value=httpx.Response(403))
    with pytest.raises(CredentialError, match=r"HTTP 403.*id-token: write"):
        fetch_github_oidc_token(CI_ENV)


@respx.mock
def test_oidc_network_failure_is_a_credential_error() -> None:
    respx.get("https://gh/oidc").mock(side_effect=httpx.ConnectError("no route"))
    with pytest.raises(CredentialError, match=r"Could not reach.*no route"):
        fetch_github_oidc_token(CI_ENV)


@respx.mock
@pytest.mark.parametrize("body", [{"other": 1}, {"value": ""}, ["x"]])
def test_oidc_unexpected_body_is_a_credential_error(body: object) -> None:
    respx.get("https://gh/oidc").mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(CredentialError, match="token"):
        fetch_github_oidc_token(CI_ENV)


def test_missing_certificate_file_is_reported_with_its_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope.pem"
    with pytest.raises(ConfigError, match=r"nope\.pem.*does not exist"):
        build_credential(settings(certificate_path=missing), {})


def test_unreadable_certificate_explains_what_to_check(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pem"
    bad.write_text("not a certificate")
    with pytest.raises(ConfigError, match=r"Could not load the certificate.*PEM or PKCS12"):
        build_credential(settings(certificate_path=bad), {})


class RejectingCredential:
    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        raise ClientAuthenticationError("AADSTS7000215: Invalid client secret provided.")


def test_token_failure_is_a_credential_error_with_the_aadsts_code() -> None:
    provider = graph_token_provider(RejectingCredential())
    with pytest.raises(CredentialError, match=r"AADSTS7000215.*federated credential"):
        provider()
