"""Reads Entra groups named gh-<org>-members|admins|team-<slug> into a DesiredState.

This file only talks to Microsoft Graph. The rules for what the groups mean live in groups.py.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ghprov.errors import GhprovError, error_context
from ghprov.identity.graph import GraphReader
from ghprov.identity.groups import (
    EmailAttribute,
    assemble_orgs,
    empty_message,
    read_people,
    scan_groups,
)
from ghprov.identity.naming import GroupRef
from ghprov.models import DesiredState, Person, Problem

_GROUP_SELECT = "id,displayName,securityEnabled,groupTypes"
_USER_SELECT = "id,displayName,mail,userPrincipalName,accountEnabled,userType"


class EntraEmptyError(GhprovError):
    """No manageable org was found. Fail closed rather than plan mass removals.

    The message already lists every problem; `problems` is kept for programmatic use.
    """

    def __init__(self, message: str, problems: list[Problem]) -> None:
        super().__init__(message)
        self.problems = problems


class EntraSource:
    def __init__(
        self,
        client: GraphReader,
        orgs: Iterable[str],
        *,
        email_attribute: EmailAttribute = "mail",
        include_guests: bool = False,
        group_prefix: str = "gh-",
        require_security_groups: bool = True,
    ) -> None:
        self._client = client
        self._orgs = sorted({org.lower() for org in orgs})
        self._email_attribute = email_attribute
        self._include_guests = include_guests
        self._prefix = group_prefix.lower()
        self._require_security_groups = require_security_groups

    def fetch_desired(self) -> DesiredState:
        scan = scan_groups(
            self._list_groups(),
            self._orgs,
            self._prefix,
            require_security_groups=self._require_security_groups,
        )
        problems = scan.problems

        people: dict[str, Person] = {}
        members_by_ref: dict[GroupRef, set[str]] = {}
        reported: set[tuple[str, str]] = set()
        for ref, group in scan.found.items():
            if ref.org in scan.excluded:
                continue
            members_by_ref[ref] = read_people(
                self._list_members(group.id, group.name),
                group,
                people,
                problems,
                reported,
                email_attribute=self._email_attribute,
                include_guests=self._include_guests,
            )

        orgs = assemble_orgs(self._orgs, members_by_ref, scan.excluded, people, problems)
        if not orgs:
            raise EntraEmptyError(empty_message(self._prefix, self._orgs, problems), problems)
        return DesiredState(people=people, orgs=orgs, problems=problems)

    def _list_groups(self) -> list[dict[str, Any]]:
        safe_prefix = self._prefix.replace("'", "''")
        with error_context(f"Failed to list Entra groups starting with '{self._prefix}'"):
            return list(
                self._client.get_paged(
                    "/groups",
                    {
                        "$filter": f"startswith(displayName,'{safe_prefix}')",
                        "$select": _GROUP_SELECT,
                        "$top": "999",
                    },
                )
            )

    def _list_members(self, group_id: str, group_name: str) -> list[dict[str, Any]]:
        # API errors propagate on purpose: a partially read group must never reach the diff.
        with error_context(f"Failed to read members of group '{group_name}' (id {group_id})"):
            return list(
                self._client.get_paged(
                    f"/groups/{group_id}/transitiveMembers/microsoft.graph.user",
                    {"$select": _USER_SELECT, "$top": "999"},
                )
            )
