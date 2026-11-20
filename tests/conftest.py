import os
from collections.abc import Iterator
from pathlib import Path

import pytest

_OWN_PREFIXES = ("ENTRA_", "GH_APP_", "GHPROV_")


@pytest.fixture(autouse=True, scope="session")
def hermetic_environment(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Keep a developer's real settings and `.env` file out of every test."""
    with pytest.MonkeyPatch.context() as patch:
        for name in [n for n in os.environ if n.startswith(_OWN_PREFIXES)]:
            patch.delenv(name)
        cwd: Path = tmp_path_factory.mktemp("cwd")
        patch.chdir(cwd)
        yield
