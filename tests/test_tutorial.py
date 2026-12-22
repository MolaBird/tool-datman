"""The documents are kept honest: the tutorial's examples run, in order, every command they name exists,
and every command line they show can be typed into Git Bash as it stands."""

from __future__ import annotations

import argparse
import re
import tempfile
import webbrowser
from pathlib import Path
from typing import Any

import pytest

import datman
from datman import cli

REPOSITORY = Path(__file__).resolve().parents[1]
TUTORIAL = REPOSITORY / "docs" / "TUTORIAL.md"
README = REPOSITORY / "README.md"

PROMPT = re.compile(r"(?P<computer>[A-Z][A-Z-]*)?\$ (?P<command>.+)")  # "$ datman ls", "LAB-PC$ datman sync"
AN_ID = re.compile(r"\d{8}-\d{4}")  # an entry id of the tutorial's own run, or the start of one
CODE_SPACE = "~/CodeSpace/"


def blocks(path: Path) -> list[tuple[str, list[str]]]:
    """The fenced blocks of a Markdown file, in order, as (language, lines)."""
    found: list[tuple[str, list[str]]] = []
    kind: str | None = None
    lines: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("```"):
            if kind is None:
                kind, lines = line[3:].strip(), []
            else:
                found.append((kind, lines))
                kind = None
        elif kind is not None:
            lines.append(line)
    assert kind is None, f"{path.name} ends inside a code block"
    return found


def words_of(command: str) -> list[str]:
    """A command line as its words: quotes taken off, a trailing `# remark` dropped."""
    words = re.findall(r'''"[^"]*"|'[^']*'|\S+''', command)
    if "#" in words:
        words = words[: words.index("#")]
    return [word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "\"'" else word for word in words]


def typed(path: Path) -> list[tuple[str | None, list[str]]]:
    """Every command a document shows being typed: (computer, words), from the lines that begin with a prompt."""
    return [
        (match["computer"], words_of(match["command"]))
        for kind, lines in blocks(path)
        if kind != "python"
        for line in lines
        if (match := PROMPT.fullmatch(line))
    ]


def subcommands() -> dict[str, argparse.ArgumentParser]:
    (action,) = (action for action in cli._parser()._actions if isinstance(action, argparse._SubParsersAction))
    return dict(action.choices)


def command_lines(path: Path) -> list[str]:
    """Every line of a document that is there to be typed: after a prompt, or a bare command in a block without a language."""
    known = subcommands()
    found: list[str] = []
    for kind, lines in blocks(path):
        for line in lines:
            match = PROMPT.fullmatch(line)
            words = line.split()
            if match:
                found.append(match["command"])
            elif kind == "" and words and (
                words[0] in ("pip", "pytest", "python", "source", "cd", "git")
                or (words[0] == "datman" and (len(words) == 1 or words[1] in known or words[1].startswith("-")))
            ):
                found.append(line)
    return found


def test_the_tutorial_shows_commands_and_examples_at_all() -> None:
    kinds = [kind for kind, _ in blocks(TUTORIAL)]
    assert kinds.count("python") >= 12 and kinds.count("console") >= 12
    assert {words[1] for _, words in typed(TUTORIAL) if words[0] == "datman"} >= {
        "setup", "init", "status", "show", "note", "untag", "drafts", "hide", "ls", "sync", "fetch", "verify",
    }  # fmt: skip


def test_every_command_the_tutorial_types_is_understood() -> None:
    parser = cli._parser()
    for _, words in typed(TUTORIAL):
        if words[0] != "datman":
            assert words[0] in ("cd", "pip"), words
            continue
        try:
            parser.parse_args(words[1:])
        except SystemExit:
            pytest.fail(f"the tutorial shows a command that datman rejects: {' '.join(words)}")


@pytest.mark.parametrize("document", [TUTORIAL, README], ids=["tutorial", "readme"])
def test_every_command_and_option_a_document_names_exists(document: Path) -> None:
    known, general = subcommands(), cli._parser()._option_string_actions
    text = document.read_text(encoding="utf-8")
    mentions = re.findall(r"`(datman [^`]+)`", text) + [" ".join(words) for _, words in typed(document) if words[0] == "datman"]
    assert len(mentions) > 20
    for mention in mentions:
        name, *rest = mention.split()[1:]
        options = re.findall(r"(?<![\w-])--?[A-Za-z][\w-]*", " ".join(rest))
        if name.startswith("-"):
            assert name in general, f"{document.name} names `{mention}`, and datman has no option {name}"
        elif name.isupper():  # a placeholder: `datman COMMAND -h`
            assert all(option in ("-h", "--help") for option in options), mention
        else:
            assert name in known, f"{document.name} names `{mention}`, and datman has no command {name!r}"
            for option in options:
                assert option in known[name]._option_string_actions, f"{document.name}: `datman {name}` has no option {option}"
    if document == README:  # its table of commands is complete (a row may list several: `datman note ID TEXT`, `tag ID TAG...`)
        missing = [name for name in known if not re.search(rf"`(?:datman )?{name}\b", text)]
        assert not missing, f"the README does not mention: {missing}"


@pytest.mark.parametrize("document", [TUTORIAL, README], ids=["tutorial", "readme"])
def test_every_command_line_can_be_typed_into_git_bash(document: Path) -> None:
    """Git Bash removes a backslash that is not in single quotes, and takes "!" for the recall of an earlier command."""
    text = document.read_text(encoding="utf-8")
    lines = command_lines(document) + [mention.replace("\\|", "|") for mention in re.findall(r"`(datman [^`]+)`", text)]
    assert len(lines) > 20 and any(line.startswith("datman setup --local") for line in lines)
    for line in lines:
        unprotected = re.sub(r"'[^']*'", "", line)
        assert "\\" not in unprotected and "!" not in unprotected, f"{document.name}: Git Bash would not take `{line}` as it stands"


def test_the_tutorial_shows_paths_the_way_datman_prints_them() -> None:
    """What follows a prompt is what datman printed: its paths have forward slashes (Python's own messages keep theirs)."""
    for kind, lines in blocks(TUTORIAL):
        for line in lines if kind == "console" else ():
            assert "\\" not in line, line


def test_the_examples_of_the_tutorial_run_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("numpy")
    pytest.importorskip("pandas")
    pytest.importorskip("matplotlib").use("Agg")

    # A computer of its own: a home with the configuration, a data folder, a folder that plays the network drive.
    places = {"D:/Data-Storage": tmp_path / "D" / "Data-Storage", "S:/Data-Storage": tmp_path / "S" / "Data-Storage"}
    places["S:/Data-Storage"].mkdir(parents=True)  # the folder on the network drive is the user's to make
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "home" / ".datman" / "config.toml"))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(webbrowser, "open", lambda *arguments, **options: True)  # the gallery opens no browser here
    monkeypatch.setattr(cli, "_interactive", lambda: False)

    # The two projects of the tutorial, and the old files that section 8 brings in.
    for project in ("exp-cavity_scan", "sim-coupler", "ana-cavity_scan"):
        (tmp_path / "CodeSpace" / project / ".git").mkdir(parents=True)
    old = tmp_path / "CodeSpace" / "exp-cavity_scan" / "old-data" / "2025-03-14_R1-C4"
    (old / "raw").mkdir(parents=True)
    (old / "scan_te.csv").write_text("wavelength_nm,transmission\n1549.9,0.98\n1550.0,0.41\n", encoding="utf-8")
    (old / "notes.txt").write_text("first chip of the March run\n", encoding="utf-8")
    (old / "raw" / "osa_trace_001.dat").write_bytes(bytes(range(64)))
    monkeypatch.chdir(tmp_path)

    space: dict[str, Any] = {"__name__": "__main__"}
    ran = 0
    for kind, lines in blocks(TUTORIAL):
        if kind == "python":
            ran += 1
            exec(compile("\n".join(lines), f"<python block {ran} of the tutorial>", "exec"), space)
            continue
        for line in lines if kind == "console" else ():
            match = PROMPT.fullmatch(line)
            if match is None or match["computer"]:  # what datman printed, or a line typed on the second computer
                continue
            words = [str(places.get(word, word)) for word in words_of(match["command"])]
            if words[0] == "cd":
                assert words[1].startswith(CODE_SPACE), words
                monkeypatch.chdir(tmp_path / "CodeSpace" / words[1].removeprefix(CODE_SPACE))
                script = Path.cwd() / "script.py"  # the file the blocks are written into: `Path(__file__)` names it
                script.write_text("# the examples of the tutorial\n", encoding="utf-8")
                space["__file__"] = str(script)
            elif not any(AN_ID.match(word) for word in words):  # ids are those of the run the tutorial was written from
                assert cli.main(words[1:]) == 0, f"`{match['command']}` failed"
    space["plt"].close("all")

    assert ran >= 12
    names = [entry.name for entry in datman.find(project="*", hidden=True)]
    assert sorted(names) == sorted(
        ["ring R3-C2, TE sweep", "overnight drift R3-C2", "power sweep R3-C2", "ring R1-C4, TE sweep", "ring R3-C2, TM sweep"]
        + [f"coupler period {period} um" for period in ("0.60", "0.62", "0.64", "0.66")]
        + ["R3-C2 TE linewidth, Lorentz fit"]
    )
    assert datman.find(project="*")[0].priority == 1  # what was starred comes first
    assert datman.drafts() == [] and datman.verify(project="*") == {}
    assert str(datman.sync()) == "sync: nothing to do"

    # What the documents call by name is there to be called.
    text = TUTORIAL.read_text(encoding="utf-8") + README.read_text(encoding="utf-8")
    for owner, thing in (("dm", datman), ("entry", space["entry"]), ("draft", space["draft"])):
        for name in sorted(set(re.findall(rf"\b{owner}\.([a-z_]+)", text)) - {"json"}):  # entry.json is a file
            assert hasattr(thing, name), f"the documents name {owner}.{name}, which does not exist"
