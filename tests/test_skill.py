"""The Claude Code skill that ships in this repository stays true to datman as datman changes."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import datman
from datman import cli

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "datman" / "SKILL.md"


def parts() -> tuple[str, str]:
    """(frontmatter, body) of SKILL.md."""
    _, head, body = SKILL.read_text(encoding="utf-8").split("---\n", 2)
    return head, body


def test_the_manifests_name_the_plugin_that_holds_the_skill() -> None:
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    (listed,) = market["plugins"]
    assert listed["name"] == plugin["name"] == "datman" and listed["source"] == "./"
    assert "version" not in plugin and "version" not in listed  # without one, every push reaches the installations


def test_the_description_is_listed_whole() -> None:
    head, _ = parts()
    assert re.search(r"^name: datman$", head, flags=re.MULTILINE)
    description = " ".join(head.split("description:", 1)[1].replace(">-", "").split())
    assert 100 < len(description) < 1536  # Claude Code cuts a longer one off in the list of skills


def test_every_file_the_skill_points_to_exists() -> None:
    _, body = parts()
    paths = re.findall(r"\$\{CLAUDE_SKILL_DIR\}/([^`\s]+)", body)
    assert len(paths) >= 5
    for path in paths:
        assert (SKILL.parent / path).resolve().is_file(), f"SKILL.md points to {path}, which does not exist"


def test_every_name_the_skill_uses_exists(store: datman.Store) -> None:
    _, body = parts()
    entry = store.save("an entry", {"a.txt": "text"})
    draft = store.new("a draft")
    try:
        for owner, thing in (("dm", datman), ("entry", entry), ("raw", entry), ("draft", draft)):
            for name in set(re.findall(rf"\b{owner}\.([A-Za-z_]+)", body)):
                assert hasattr(thing, name), f"SKILL.md names {owner}.{name}, which does not exist"
    finally:
        draft.discard()


def test_every_command_the_skill_names_is_understood() -> None:
    _, body = parts()
    mentions = re.findall(r"`(datman [^`]+)`", body)
    assert len(mentions) >= 6
    parser = cli._parser()
    for mention in mentions:
        assert "\\" not in mention and "!" not in mention, f"Git Bash would not take `{mention}` as it stands"
        try:
            parser.parse_args(mention.split()[1:])
        except SystemExit:
            pytest.fail(f"SKILL.md shows a command that datman rejects: {mention}")
