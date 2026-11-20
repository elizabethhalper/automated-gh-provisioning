"""Identity sources: where the desired state comes from."""

from typing import Protocol

from ghprov.models import DesiredState


class IdentitySource(Protocol):
    def fetch_desired(self) -> DesiredState: ...
