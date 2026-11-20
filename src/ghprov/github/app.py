"""GitHub App settings and per-org, installation-authenticated clients."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import jwt
from githubkit import AppAuthStrategy, AppInstallationAuthStrategy, GitHub
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ghprov.errors import ConfigError
from ghprov.github.errors import AppNotInstalledError, GitHubAuthError, github_errors

# githubkit's GitHub is generic over its auth strategy; callers don't care which.
GitHubClient = GitHub[Any]


class GitHubAppSettings(BaseSettings):
    """Read from GH_APP_* environment variables (not GITHUB_*: Actions reserves that prefix)."""

    model_config = SettingsConfigDict(env_prefix="GH_APP_", env_file=".env", extra="ignore")

    id: str
    private_key: SecretStr | None = None
    private_key_path: Path | None = None

    def read_private_key(self) -> str:
        if self.private_key is not None:
            key = self.private_key.get_secret_value()
            # Secret stores and .env files often flatten the PEM's newlines into "\n" text.
            return key.replace("\\n", "\n") if "\n" not in key else key
        if self.private_key_path is not None:
            try:
                return self.private_key_path.read_text()
            except OSError as exc:
                raise ConfigError(
                    f"GH_APP_PRIVATE_KEY_PATH '{self.private_key_path}' could not be read: {exc}."
                ) from exc
        raise ConfigError("Set GH_APP_PRIVATE_KEY (PEM contents) or GH_APP_PRIVATE_KEY_PATH.")


class GitHubAppClients:
    """Hands out one installation-authenticated client per org, discovering installations."""

    def __init__(self, app_id: str, private_key: str) -> None:
        _check_private_key(private_key)
        self._app_id = app_id
        self._private_key = private_key
        self._installations: dict[str, int] | None = None
        self._clients: dict[str, GitHubClient] = {}

    @classmethod
    def from_settings(cls, settings: GitHubAppSettings) -> GitHubAppClients:
        return cls(settings.id, settings.read_private_key())

    def installations(self) -> dict[str, int]:
        """Map lowercase org login to installation ID for every org the app is installed on."""
        if self._installations is None:
            app = _new_client(AppAuthStrategy(self._app_id, self._private_key))
            found: dict[str, int] = {}
            with github_errors("Failed to list the GitHub App's installations"):
                for installation in app.rest.paginate(
                    app.rest.apps.list_installations, per_page=100
                ):
                    login = getattr(installation.account, "login", None)
                    if installation.target_type == "Organization" and login:
                        found[login.lower()] = installation.id
            self._installations = found
        return self._installations

    def for_org(self, org: str) -> GitHubClient:
        org = org.lower()
        if org not in self._clients:
            installations = self.installations()
            if org not in installations:
                raise AppNotInstalledError(
                    f"The GitHub App (id {self._app_id}) is not installed on org '{org}'. "
                    f"It is installed on: {sorted(installations) or 'no orgs'}. "
                    "Ask an org owner to install it."
                )
            self._clients[org] = _new_client(
                AppInstallationAuthStrategy(self._app_id, self._private_key, installations[org])
            )
        return self._clients[org]


def _check_private_key(private_key: str) -> None:
    """Fail fast with a clear message instead of on the first API call."""
    try:
        jwt.encode({"test": 1}, private_key, algorithm="RS256")
    except (jwt.PyJWTError, ValueError) as exc:
        raise GitHubAuthError(
            f"GH_APP_PRIVATE_KEY is not a usable RSA private key ({exc}). Use the PEM file "
            "downloaded from the GitHub App's settings, including the BEGIN and END lines."
        ) from exc


def _new_client(auth: AppAuthStrategy | AppInstallationAuthStrategy) -> GitHubClient:
    # No HTTP cache: reads must reflect GitHub right now, and each run is a fresh process.
    return GitHub(auth, user_agent="ghprov", timeout=30.0, http_cache=False)
