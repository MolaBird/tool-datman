"""The update check: what it asks the upstream, what it remembers, and what it tells the user."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import datman
from datman import cli, updates

CHANGELOG = """# Changelog

## 9.1.0 (2027-02-01)

- gallery pages load faster

## 9.0.0 (2027-01-05)

- new search syntax

## 0.1.0 (2026-12-19)

- first version
"""


def upstream(monkeypatch: pytest.MonkeyPatch, version: str | None, changelog: str = CHANGELOG) -> list[str]:
    """Pretend the upstream's newest release is `version`; returns the list of URLs that get asked."""
    asked: list[str] = []
    answer = (version, f"v{version}") if version else None
    monkeypatch.setattr(updates, "latest_tag", lambda url: asked.append(url) or answer)
    monkeypatch.setattr(updates, "fetch_changelog", lambda url, tag: changelog)
    return asked


def test_versions_compare_as_numbers() -> None:
    assert updates.parse("0.10.2") > updates.parse("0.9.9") and updates.parse("v1.2") == (1, 2)
    assert updates.is_newer("999.0") and not updates.is_newer(datman.__version__)
    assert not updates.is_newer(None) and not updates.is_newer("0.0.1")


def test_the_changelog_is_cut_into_releases() -> None:
    assert [version for version, _text in updates.sections(CHANGELOG)] == ["9.1.0", "9.0.0", "0.1.0"]
    newer = updates.changes_since(CHANGELOG, "0.1.0")
    assert newer.startswith("## 9.1.0") and "new search syntax" in newer and "first version" not in newer
    assert updates.changes_since(CHANGELOG, "9.1.0") == "" == updates.changes_since("", "0.1.0")


def test_the_installed_changelog_describes_the_installed_version() -> None:
    assert updates.sections(updates.local_changelog())[0][0] == datman.__version__


def test_the_newest_release_tag_is_picked_from_what_git_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real latest_tag, with git itself replaced
    listing = "a1\trefs/tags/v0.2.0\nb2\trefs/tags/v0.10.0\nc3\trefs/tags/v0.9.1\nd4\trefs/tags/experiment\n"
    done = subprocess.CompletedProcess([], 0, stdout=listing, stderr="")
    monkeypatch.setattr(subprocess, "run", lambda *_arguments, **_options: done)
    assert updates.latest_tag("https://example.org/r.git") == ("0.10.0", "v0.10.0")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_o: subprocess.CompletedProcess([], 128, stdout="", stderr="x"))
    assert updates.latest_tag("https://example.org/r.git") is None

    def missing(*_arguments: Any, **_options: Any) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", missing)
    assert updates.latest_tag("https://example.org/r.git") is None


def test_a_check_remembers_the_newest_release_and_what_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = upstream(monkeypatch, "9.1.0")
    found = updates.refresh()
    assert asked == [updates.UPSTREAM]  # this installation came from a folder: the upstream is asked
    assert (found["latest"], found["tag"]) == ("9.1.0", "v9.1.0") and "new search syntax" in found["changes"]
    assert json.loads(updates.cache_path().read_text(encoding="utf-8")) == found
    assert "datman 9.1.0 is available" in (updates.notice() or "") and "datman update" in (updates.notice() or "")


def test_an_unreachable_upstream_keeps_what_was_known(monkeypatch: pytest.MonkeyPatch) -> None:
    upstream(monkeypatch, "9.1.0")
    updates.refresh()
    upstream(monkeypatch, None)
    assert updates.refresh()["latest"] == "9.1.0"


def test_nothing_is_said_when_this_is_the_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    assert updates.notice() is None  # never checked
    upstream(monkeypatch, datman.__version__)
    assert updates.refresh()["changes"] == "" and updates.notice() is None


def test_first_use_reminds_once_and_checks_once_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATMAN_CHECK_UPDATES", "1")
    started: list[int] = []
    monkeypatch.setattr(updates, "_check_in_background", lambda: started.append(1))
    upstream(monkeypatch, "9.1.0")

    datman.configure(local=tmp_path / "local", remote=None)
    assert started == [1] and capsys.readouterr().err == ""  # nothing known yet: a check starts, nothing is said

    updates.refresh()  # what the background process does
    datman.configure(local=tmp_path / "local", remote=None)
    assert started == [1] and capsys.readouterr().err == ""  # the same process is told once at most

    monkeypatch.setattr(updates, "_reminded", False)  # the next script or notebook
    datman.configure(local=tmp_path / "local", remote=None)
    assert started == [1] and "datman 9.1.0 is available" in capsys.readouterr().err  # told, and no second check today

    monkeypatch.setattr(updates, "_reminded", False)
    monkeypatch.setattr(time, "time", lambda: time.monotonic() + 4e9)  # days later
    datman.configure(local=tmp_path / "local", remote=None)
    assert started == [1, 1]


@pytest.mark.parametrize("content", ['{"checked": "yesterday"}', '{"checked": [1]}', '{"checked": null}', "[]", "not json"])
def test_a_spoiled_cache_file_stops_nothing(
    content: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATMAN_CHECK_UPDATES", "1")
    started: list[int] = []
    monkeypatch.setattr(updates, "_check_in_background", lambda: started.append(1))
    updates.cache_path().parent.mkdir(parents=True, exist_ok=True)
    updates.cache_path().write_text(content, encoding="utf-8")

    datman.configure(local=tmp_path / "local", remote=None)  # the first use of datman in a process
    assert started == [1] and capsys.readouterr().err == ""  # read as "never checked": a check starts
    assert isinstance(updates.read_cache()["checked"], float)


def test_the_check_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    upstream(monkeypatch, "9.1.0")
    updates.refresh()
    monkeypatch.setattr(updates, "_check_in_background", lambda: pytest.fail("a check was started"))
    monkeypatch.setattr(time, "time", lambda: time.monotonic() + 4e9)
    datman.configure(local=tmp_path / "local", remote=None)  # DATMAN_CHECK_UPDATES=0 from the fixture
    assert capsys.readouterr().err == ""

    monkeypatch.delenv("DATMAN_CHECK_UPDATES")
    config = tmp_path / "config.toml"
    monkeypatch.setenv("DATMAN_CONFIG", str(config))
    config.write_text("check_updates = false\n", encoding="utf-8")
    assert not updates.enabled()
    config.write_text('author = "A"\n', encoding="utf-8")
    assert updates.enabled()


def test_the_background_check_is_a_process_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    started: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_options: started.append(command))
    updates._check_in_background()
    assert started == [[sys.executable, "-m", "datman.updates"]]


def from_git(monkeypatch: pytest.MonkeyPatch, url: str) -> list[list[str]]:
    commands: list[list[str]] = []
    monkeypatch.setattr(cli, "_direct_url", lambda: {"url": url, "vcs_info": {"vcs": "git"}})
    monkeypatch.setattr(cli, "_run", lambda command: commands.append(command) or 0)
    return commands


def test_update_installs_the_newest_release_and_shows_what_changed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "https://github.com/someone/fork.git"
    commands = from_git(monkeypatch, url)
    asked = upstream(monkeypatch, "9.1.0")
    assert cli.main(["update"]) == 0
    assert asked == [url] and commands[0][-1] == f"git+{url}@v9.1.0"
    assert "new search syntax" in capsys.readouterr().out


def test_update_does_nothing_when_this_is_the_newest_unless_forced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    commands = from_git(monkeypatch, "https://github.com/someone/fork.git")
    upstream(monkeypatch, datman.__version__)
    assert cli.main(["update"]) == 0 and commands == []
    assert "is the newest version" in capsys.readouterr().out
    assert cli.main(["update", "--force"]) == 0 and len(commands) == 1


def test_changelog_shows_what_is_installed_and_what_is_not_yet(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["changelog"]) == 0
    shown = capsys.readouterr().out
    assert f"## {datman.__version__}" in shown and "Not installed yet" not in shown
    upstream(monkeypatch, "9.1.0")
    updates.refresh()
    assert cli.main(["changelog"]) == 0
    shown = capsys.readouterr().out
    assert shown.index("Not installed yet") < shown.index("## 9.1.0") < shown.index(f"## {datman.__version__}")
