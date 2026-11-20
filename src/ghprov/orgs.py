"""Parses and validates the list of orgs to manage, before anything is read or written."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ghprov.errors import ConfigError

# GitHub org names: letters, digits and hyphens, 1 to 39 characters, and no leading or trailing
# hyphen. Consecutive hyphens are allowed here, since rejecting a real org would be worse than
# accepting an odd one.
_ORG_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_SEPARATORS = re.compile(r"[,\s]+")


def parse_orgs(values: Iterable[str]) -> list[str]:
    """Split on commas and whitespace, validate every name, lowercase and de-duplicate.

    A comma can never be part of an org name, so accepting it as a separator is unambiguous. Any
    other stray character (a semicolon, a URL, a quote) is rejected, not guessed at, because an
    org list with a typo in it would silently manage fewer orgs than intended.
    """
    tokens = [token for value in values for token in _SEPARATORS.split(value) if token]
    invalid = [token for token in dict.fromkeys(tokens) if not _ORG_NAME.match(token)]
    if invalid:
        listed = ", ".join(repr(token) for token in invalid)
        raise ConfigError(
            f"Invalid org name(s): {listed}. An org name is 1 to 39 letters, digits or hyphens, "
            "and doesn't start or end with a hyphen. Give the name only (not a URL), and "
            "separate several orgs with spaces or commas, in --org or GHPROV_ORGS."
        )
    orgs = list(dict.fromkeys(token.lower() for token in tokens))
    if not orgs:
        raise ConfigError(
            "No orgs configured. Set GHPROV_ORGS or pass --org, for example 'org-a org-b'."
        )
    return orgs
