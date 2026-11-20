"""Guards against documentation drift: broken links and anchors, ragged tables, stale commands."""

import re
from pathlib import Path

import pytest
from typer.main import get_command

from ghprov.cli import app

ROOT = Path(__file__).parent.parent
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
FENCE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
INLINE_CODE = re.compile(r"`[^`\n]*`")


def prose(path: Path) -> str:
    """The document without fenced code blocks, where headings and tables are real."""
    return FENCE.sub("", path.read_text(encoding="utf-8"))


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lowercase, punctuation dropped, spaces to hyphens."""
    text = heading.strip().lower().replace("`", "")
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def anchors(path: Path) -> set[str]:
    return {slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+)$", prose(path), re.MULTILINE)}


def links(path: Path) -> list[str]:
    text = INLINE_CODE.sub("", prose(path))
    return [target for target in LINK.findall(text) if not target.startswith(("http", "mailto"))]


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_relative_links_and_anchors_resolve(doc: Path) -> None:
    broken: list[str] = []
    for target in links(doc):
        file_part, _, anchor = target.partition("#")
        resolved = doc if not file_part else (doc.parent / file_part).resolve()
        if not resolved.exists():
            broken.append(f"{target}: no such file")
        elif anchor and resolved.suffix == ".md" and anchor not in anchors(resolved):
            broken.append(f"{target}: no heading '{anchor}' in {resolved.name}")
    assert not broken, "\n".join(broken)


def cells(row: str) -> int:
    return len(re.split(r"(?<!\\)\|", row.strip().strip("|")))


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_table_row_has_the_same_number_of_cells_as_its_header(doc: Path) -> None:
    ragged: list[str] = []
    header: str | None = None
    for line in prose(doc).splitlines():
        if not line.startswith("|"):
            header = None
        elif header is None:
            header = line
        elif cells(line) != cells(header):
            ragged.append(f"{cells(line)} cells, expected {cells(header)}: {line[:70]}")
    assert not ragged, "\n".join(ragged)


def test_documented_commands_exist() -> None:
    commands = set(get_command(app).commands)  # type: ignore[attr-defined]
    mentioned = {
        match
        for doc in DOCS
        for match in re.findall(r"(?:uv run |`)ghprov ([a-z][\w-]*)", doc.read_text("utf-8"))
    }
    assert mentioned, "expected the docs to mention commands"
    assert mentioned <= commands, f"unknown commands in docs: {sorted(mentioned - commands)}"


@pytest.mark.parametrize("doc", [d for d in DOCS if d.name != "decisions.md"], ids=lambda p: p.name)
def test_removed_commands_are_not_documented(doc: Path) -> None:
    text = doc.read_text(encoding="utf-8")
    assert "entra check" not in text
    assert "github check" not in text
    assert "--dry-run" not in text
