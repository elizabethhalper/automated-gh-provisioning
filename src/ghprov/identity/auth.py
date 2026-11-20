"""Entra credentials: federated (GitHub OIDC) in CI, secret or certificate locally."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

import httpx
from azure.core.credentials import TokenCredential
from azure.core.exceptions import ClientAuthenticationError
from azure.identity import (
    CertificateCredential,
    ClientAssertionCredential,
    ClientSecretCredential,
)
from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghprov.errors import ConfigError

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
GITHUB_OIDC_AUDIENCE = "api://AzureADTokenExchange"

AuthMethod = Literal["auto", "secret", "certificate", "github_oidc"]


class CredentialError(ConfigError):
    """Entra or GitHub OIDC refused to issue a token."""


class EntraSettings(BaseSettings):
    """Read from ENTRA_* environment variables (and an optional .env file)."""

    model_config = SettingsConfigDict(env_prefix="ENTRA_", env_file=".env", extra="ignore")

    tenant_id: str
    client_id: str
    auth_method: AuthMethod = "auto"
    client_secret: SecretStr | None = None
    certificate_path: Path | None = None
    certificate_password: SecretStr | None = None
    email_attribute: Literal["mail", "userPrincipalName"] = "mail"
    include_guests: bool = False
    group_prefix: str = "gh-"


def load_settings() -> EntraSettings:
    """Load settings from the environment, turning validation failures into a ConfigError."""
    try:
        return EntraSettings()
    except ValidationError as exc:
        # Show each bad setting with its reason, but never echo values (they may be secrets).
        lines = ["Invalid configuration:"]
        for error in exc.errors():
            name = f"ENTRA_{str(error['loc'][0]).upper()}"
            reason = "is required but not set" if error["type"] == "missing" else error["msg"]
            lines.append(f"  - {name}: {reason}")
        raise ConfigError("\n".join(lines)) from exc


def resolve_auth_method(
    settings: EntraSettings, env: Mapping[str, str] | None = None
) -> Literal["secret", "certificate", "github_oidc"]:
    env = os.environ if env is None else env
    method = settings.auth_method
    if method != "auto":
        return method

    has_secret = settings.client_secret is not None
    has_cert = settings.certificate_path is not None
    if has_secret and has_cert:
        raise ConfigError(
            "Both ENTRA_CLIENT_SECRET and ENTRA_CERTIFICATE_PATH are set; "
            "set ENTRA_AUTH_METHOD to choose one."
        )
    if has_cert:
        return "certificate"
    if has_secret:
        return "secret"
    if env.get("ACTIONS_ID_TOKEN_REQUEST_URL") and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
        return "github_oidc"
    raise ConfigError(
        "No Entra credential configured. Set ENTRA_CLIENT_SECRET, ENTRA_CERTIFICATE_PATH, "
        "or run in GitHub Actions with `permissions: id-token: write`."
    )


def fetch_github_oidc_token(
    env: Mapping[str, str] | None = None, client: httpx.Client | None = None
) -> str:
    """Request a GitHub Actions OIDC token to present to Entra as a client assertion."""
    env = os.environ if env is None else env
    try:
        url = env["ACTIONS_ID_TOKEN_REQUEST_URL"]
        request_token = env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
    except KeyError as exc:
        raise ConfigError(
            "GitHub OIDC is unavailable. Add `permissions: id-token: write` to the workflow."
        ) from exc

    http = client or httpx.Client(timeout=30.0)
    # The request URL already has a query string; merge instead of replacing it.
    request_url = httpx.URL(url).copy_merge_params({"audience": GITHUB_OIDC_AUDIENCE})
    try:
        response = http.get(request_url, headers={"Authorization": f"Bearer {request_token}"})
        response.raise_for_status()
        token = response.json()["value"]
    except httpx.HTTPStatusError as exc:
        raise CredentialError(
            f"GitHub refused the OIDC token request (HTTP {exc.response.status_code}). "
            "Check that the job has `permissions: id-token: write`."
        ) from exc
    except httpx.HTTPError as exc:
        raise CredentialError(
            f"Could not reach GitHub's OIDC endpoint: {type(exc).__name__}: {exc}"
        ) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise CredentialError(
            "GitHub's OIDC response did not contain a token in the expected 'value' field."
        ) from exc
    if not isinstance(token, str) or not token:
        raise CredentialError("GitHub's OIDC response contained an empty token.")
    return token


def build_credential(
    settings: EntraSettings, env: Mapping[str, str] | None = None
) -> TokenCredential:
    method = resolve_auth_method(settings, env)
    if method == "secret":
        if settings.client_secret is None:
            raise ConfigError("ENTRA_AUTH_METHOD=secret requires ENTRA_CLIENT_SECRET.")
        return ClientSecretCredential(
            settings.tenant_id, settings.client_id, settings.client_secret.get_secret_value()
        )
    if method == "certificate":
        path = settings.certificate_path
        if path is None:
            raise ConfigError("ENTRA_AUTH_METHOD=certificate requires ENTRA_CERTIFICATE_PATH.")
        if not path.is_file():
            raise ConfigError(f"ENTRA_CERTIFICATE_PATH '{path}' does not exist or is not a file.")
        password = (
            settings.certificate_password.get_secret_value()
            if settings.certificate_password
            else None
        )
        try:
            return CertificateCredential(
                settings.tenant_id,
                settings.client_id,
                certificate_path=str(path),
                password=password,
            )
        except (ValueError, OSError) as exc:
            raise ConfigError(
                f"Could not load the certificate at '{path}': {exc}. Check the file is a "
                "PEM or PKCS12 certificate with a private key, and that "
                "ENTRA_CERTIFICATE_PASSWORD is correct."
            ) from exc
    return ClientAssertionCredential(
        settings.tenant_id, settings.client_id, lambda: fetch_github_oidc_token(env)
    )


def graph_token_provider(credential: TokenCredential) -> Callable[[], str]:
    """azure-identity caches and refreshes tokens, so calling this per request is cheap."""

    def provide() -> str:
        try:
            return credential.get_token(GRAPH_SCOPE).token
        except ClientAuthenticationError as exc:
            raise CredentialError(
                f"Could not get a Microsoft Graph token from Entra: {exc.message} "
                "Check ENTRA_TENANT_ID and ENTRA_CLIENT_ID, that the secret or certificate has "
                "not expired, and (for GitHub Actions) that the app's federated credential "
                "subject matches this repository and environment."
            ) from exc

    return provide
