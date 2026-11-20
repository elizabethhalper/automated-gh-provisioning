"""Shared settings loading, so every settings class reports bad config the same way."""

from __future__ import annotations

from pydantic import ValidationError
from pydantic_settings import BaseSettings

from ghprov.errors import ConfigError


def load_settings[S: BaseSettings](settings_class: type[S]) -> S:
    """Load settings from the environment, turning validation failures into a ConfigError."""
    try:
        return settings_class()
    except ValidationError as exc:
        # Show each bad setting with its reason, but never echo values (they may be secrets).
        prefix = str(settings_class.model_config.get("env_prefix", "")).upper()
        lines = ["Invalid configuration:"]
        for error in exc.errors():
            name = f"{prefix}{str(error['loc'][0]).upper()}"
            reason = "is required but not set" if error["type"] == "missing" else error["msg"]
            lines.append(f"  - {name}: {reason}")
        raise ConfigError("\n".join(lines)) from exc
