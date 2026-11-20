"""The actions a plan can contain. They map one-to-one onto the OrgWriter methods.

There are deliberately no removal or cancellation actions: this version only adds.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ghprov.models import Problem, Role


class _ActionBase(BaseModel):
    model_config = ConfigDict(frozen=True)

    org: str
    person_id: str  # the Entra object ID, for the audit trail
    reason: str


class InviteAction(_ActionBase):
    """Invite by email. `team_ids` are numeric, `team_slugs` are for humans."""

    kind: Literal["invite"] = "invite"
    email: str
    role: Role
    team_slugs: tuple[str, ...] = ()
    team_ids: tuple[int, ...] = ()

    def describe(self) -> str:
        teams = f", teams: {', '.join(self.team_slugs)}" if self.team_slugs else ""
        return f"invite {self.email} as {self.role}{teams} ({self.reason})"


class SetRoleAction(_ActionBase):
    kind: Literal["set_role"] = "set_role"
    login: str
    role: Role
    current_role: Role

    def describe(self) -> str:
        return f"change {self.login} from {self.current_role} to {self.role} ({self.reason})"


class AddToTeamAction(_ActionBase):
    kind: Literal["add_to_team"] = "add_to_team"
    login: str
    team_slug: str

    def describe(self) -> str:
        return f"add {self.login} to team {self.team_slug} ({self.reason})"


Action = Annotated[InviteAction | SetRoleAction | AddToTeamAction, Field(discriminator="kind")]


class Plan(BaseModel):
    """What to do, plus what looked off but is not ours to change.

    `problems` holds only what the diff itself found. Callers print it together with the
    problems already on DesiredState and ActualState.
    """

    actions: list[Action] = Field(default_factory=list)
    problems: list[Problem] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.actions

    def counts(self) -> dict[str, int]:
        return dict(Counter(action.kind for action in self.actions))

    def digest(self) -> str:
        """A stable fingerprint of the actions, for "apply exactly what was reviewed".

        Findings are excluded: they don't change what gets executed.
        """
        payload = json.dumps(
            [action.model_dump(mode="json") for action in self.actions],
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()
