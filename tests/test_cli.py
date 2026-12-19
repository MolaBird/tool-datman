"""The `datman` command, run in-process against a store in temporary folders."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any

import pytest

import datman
from datman import cli
from datman._util import ENTRY_FILE, JOURNAL_FILE, ROOT_MARKER, month_of
from datman.errors import DatmanWarning

COMMANDS = (
    "setup",
    "status",
    "ls",
    "show",
    "open",
    "note",
    "tag",
    "untag",
    "star",
    "hide",
    "priority",
    "sync",
    "fetch",
    "verify",
    "drafts",
    "gallery",
    "update",
)
NOWHERE = "19990101-000000-zzzz"  # a well-formed id that no entry has


@pytest.fixture(autouse=True)
def harmless(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the real configuration, asks a question, opens a window or installs anything."""
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "config.toml"))
    for name in ("DATMAN_LOCAL", "DATMAN_REMOTE", "DATMAN_AUTHOR", "DATMAN_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", "200")  # wide enough that no table cell is cut
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    monkeypatch.setattr(cli, "_open_path", lambda path: pytest.fail(f"would have opened {path}"))
    monkeypatch.setattr(cli, "_run", lambda command: pytest.fail(f"would have run {command}"))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail(f"would have asked {prompt!r}"))


def computer(tmp_path: Path, name: str = "local", **options: Any) -> Any:
    """Make `<tmp_path>/<name>` the local root of the default store. Every computer shares one remote."""
    from datman.roots import init_root

    init_root(tmp_path / name, author="Tester")
    init_root(tmp_path / "remote", author="Tester")
    return datman.configure(local=tmp_path / name, remote=tmp_path / "remote", author="Tester", project="proj", **options)


@pytest.fixture
def default_store(tmp_path: Path) -> Any:
    """The store the command works on: local and remote root initialised, project `proj`."""
    return computer(tmp_path)


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, str, str]:
    """Exit status, standard output and standard error of `datman <arguments>`."""
    status = cli.main(list(arguments))
    captured = capsys.readouterr()
    return status, captured.out, captured.err


def save(name: str = "test device", **more: Any) -> Any:
    more.setdefault("data", {"scan.csv": "x,y\n1,2\n"})
    return datman.save(name, **more)


def remote_copy(tmp_path: Path, entry: Any) -> Path:
    return tmp_path / "remote" / entry.project / month_of(entry.id) / entry.folder.name


def listed(capsys: pytest.CaptureFixture[str], entries: list[Any], *arguments: str) -> set[str]:
    """The names of those `entries` that `datman ls <arguments>` shows."""
    status, out, _err = run(capsys, "ls", *arguments)
    assert status == 0
    return {entry.name for entry in entries if entry.id in out}


def damage(path: Path, content: bytes) -> None:
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    path.write_bytes(content)


# --- the command itself -------------------------------------------------------------------


def test_help_lists_every_command(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, "--help")
    assert status == 0 and err == ""
    assert all(f"\n    {command} " in out for command in COMMANDS)


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_explains_itself(capsys: pytest.CaptureFixture[str], command: str) -> None:
    status, out, _err = run(capsys, command, "--help")
    assert status == 0
    assert out.startswith(f"usage: datman {command}")


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "--version") == (0, f"datman {datman.__version__}\n", "")


def test_without_a_command_the_help_is_shown(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, _err = run(capsys)
    assert status == 0
    assert out.startswith("usage: datman")


@pytest.mark.parametrize(
    "arguments",
    [
        ["frobnicate"],
        ["show"],
        ["note", NOWHERE],
        ["priority", NOWHERE, "high"],
        ["ls", "--since", "yesterday"],
        ["ls", "-n", "few"],
        ["ls", "-n", "-1"],
        ["ls", "-p", "one", "-A"],
        ["sync", "--pull", "everything"],
        ["drafts", "--seal", "a", "--discard", "b"],
        ["setup", "--remote", "somewhere", "--no-remote"],
    ],
)
def test_wrong_arguments_are_a_usage_error(capsys: pytest.CaptureFixture[str], arguments: list[str]) -> None:
    status, out, err = run(capsys, *arguments)
    assert status == 2
    assert out == ""
    assert err.startswith("usage: datman")


def test_the_module_runs_as_a_program() -> None:
    done = subprocess.run([sys.executable, "-m", "datman.cli", "--version"], capture_output=True, text=True, check=False)
    assert (done.returncode, done.stdout.strip()) == (0, f"datman {datman.__version__}")


def test_output_to_a_pipe_is_utf8_whatever_the_code_page() -> None:
    code = "from datman import cli; cli._safe_output(); print('\\u2605 \\u6d4b\\u8bd5 \\u2026')"
    plain = {name: value for name, value in os.environ.items() if name not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, env=plain, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode("utf-8").strip() == "★ 测试 …"


def test_an_error_is_one_line_on_standard_error(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, "show", NOWHERE)
    assert status == 1
    assert out == ""
    assert err.startswith("datman: ") and err.count("\n") == 1


def test_without_a_configuration_the_command_fails_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    status, _out, err = run(capsys, "ls")
    assert status == 1
    assert err.startswith("datman: ")


def test_warnings_are_one_line_each(default_store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def status_with_a_warning() -> dict[str, Any]:
        for _ in range(2):
            warnings.warn("the remote copy is pending", DatmanWarning, stacklevel=2)
        return {"local": "somewhere"}

    monkeypatch.setattr(datman, "status", status_with_a_warning)
    status, out, err = run(capsys, "status")
    assert status == 0
    assert "somewhere" in out
    assert err == "datman: warning: the remote copy is pending\n" * 2


# --- ls, show, open -----------------------------------------------------------------------


def test_ls_lists_the_entries_of_the_current_project(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    first, second, elsewhere = save("first scan", tags="good"), save("second scan"), save("elsewhere", project="other")
    status, out, _err = run(capsys, "ls")
    assert status == 0
    assert all(text in out for text in (first.id, second.id, "first scan", "second scan", "good"))
    assert elsewhere.id not in out


def test_ls_of_another_project_and_of_all(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entries = [save("mine"), save("elsewhere", project="other")]
    assert listed(capsys, entries) == {"mine"}
    assert listed(capsys, entries, "-p", "other") == {"elsewhere"}
    assert listed(capsys, entries, "-A") == {"mine", "elsewhere"}
    assert listed(capsys, entries, "--all-projects", "else") == {"elsewhere"}


def test_ls_filters(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entries = [
        save("cavity scan", tags=["good", "manual"], notes="first light", meta={"power_mw": 3}),
        save("ring scan", tags="manual"),
    ]
    assert listed(capsys, entries) == {"cavity scan", "ring scan"}
    assert listed(capsys, entries, "cavity") == {"cavity scan"}
    assert listed(capsys, entries, "SCAN", "light") == {"cavity scan"}  # every word has to occur
    assert listed(capsys, entries, "scan light") == {"cavity scan"}
    assert listed(capsys, entries, "power_mw") == {"cavity scan"}
    assert listed(capsys, entries, "-t", "good") == {"cavity scan"}
    assert listed(capsys, entries, "-t", "manual") == {"cavity scan", "ring scan"}
    assert listed(capsys, entries, "--tag", "manual", "--tag", "good") == {"cavity scan"}
    assert listed(capsys, entries, "-t", "!good") == {"ring scan"}
    assert listed(capsys, entries, "--author", "tester") == {"cavity scan", "ring scan"}
    assert listed(capsys, entries, "--author", "somebody else") == set()
    assert listed(capsys, entries, "--since", "2000-01-01") == {"cavity scan", "ring scan"}
    assert listed(capsys, entries, "--since", "2000-01-01T12:30", "--until", "2000-01-02") == set()
    assert listed(capsys, entries, "--until", "2100-01-01", "ring") == {"ring scan"}


def test_ls_leaves_out_hidden_entries_unless_asked(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entries = [save("plain"), save("starred"), save("hidden")]
    entries[1].star()
    entries[2].hide()
    assert listed(capsys, entries) == {"plain", "starred"}
    assert listed(capsys, entries, "--hidden") == {"plain", "starred", "hidden"}
    assert listed(capsys, entries, "--starred") == {"starred"}
    assert listed(capsys, entries, "--starred", "--hidden") == {"starred"}


def test_ls_puts_important_entries_first_and_stops_at_the_limit(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entries = [save("the oldest, but starred"), save("second"), save("third")]
    entries[0].star()
    assert listed(capsys, entries, "-n", "1") == {"the oldest, but starred"}
    assert len(listed(capsys, entries, "-n", "2")) == 2
    assert len(listed(capsys, entries, "--limit", "0")) == 3
    assert len(listed(capsys, entries)) == 3


def test_ls_remote_also_shows_what_is_not_on_this_computer(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    computer(tmp_path, "lab")
    entries = [save("measured in the lab")]
    computer(tmp_path, "laptop")
    assert listed(capsys, entries) == set()
    assert listed(capsys, entries, "--remote") == {"measured in the lab"}


def test_show_describes_one_entry(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save("test device", meta={"lockin": {"time_constant_s": 0.3}}, tags="manual", notes="tuned by hand")
    status, out, _err = run(capsys, "show", entry.id)
    assert status == 0
    for text in (entry.id, "test device", "proj", "Tester", "manual", "tuned by hand", "time_constant_s", "0.3", "scan.csv"):
        assert text in out


def test_an_id_may_be_shortened_to_what_is_unique(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save()
    for ident in (entry.id[:-1], entry.id[:13]):
        status, out, _err = run(capsys, "show", ident)
        assert status == 0
        assert entry.id in out


def test_an_id_that_fits_several_entries_is_refused(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    first, second = save("first"), save("second")
    status, out, err = run(capsys, "show", os.path.commonprefix([first.id, second.id]))
    assert status == 1
    assert out == ""
    assert err.startswith("datman: ")


def test_open_hands_the_folder_to_the_file_manager(default_store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(cli, "_open_path", opened.append)
    entry = save()
    status, out, _err = run(capsys, "open", entry.id)
    assert status == 0
    assert opened == [entry.folder]
    assert str(entry.folder) in out


# --- note, tag, priority ------------------------------------------------------------------


def test_note_adds_to_the_notes(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save(notes="written when it was saved")
    status, out, _err = run(capsys, "note", entry.id, "looks", "good", "after all")
    assert status == 0
    assert entry.id in out
    notes = datman.get(entry.id).notes
    assert "written when it was saved" in notes and "looks good after all" in notes
    assert notes.index("written when it was saved") < notes.index("looks good after all")


def test_tag_and_untag(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save(tags="manual")
    status, out, _err = run(capsys, "tag", entry.id, "good", "calibration")
    assert status == 0
    assert entry.id in out and "calibration" in out
    assert datman.get(entry.id).tags == ("calibration", "good", "manual")
    status, out, _err = run(capsys, "untag", entry.id, "manual", "calibration", "never there")
    assert status == 0
    assert datman.get(entry.id).tags == ("good",)


def test_star_hide_and_priority(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    first, second = save("first"), save("second")
    status, out, _err = run(capsys, "star", first.id, second.id[:-1])
    assert status == 0
    assert first.id in out and second.id in out
    assert [datman.get(entry.id).priority for entry in (first, second)] == [1, 1]
    assert run(capsys, "hide", second.id)[0] == 0
    assert datman.get(second.id).priority == -1
    for level in ("3", "0", "-2"):
        assert run(capsys, "priority", first.id, level)[0] == 0
        assert datman.get(first.id).priority == int(level)


def test_nothing_is_starred_when_one_of_the_ids_is_wrong(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save()
    status, out, err = run(capsys, "star", entry.id, NOWHERE)
    assert status == 1
    assert out == ""
    assert err.startswith("datman: ")
    assert datman.get(entry.id).priority == 0


def test_annotations_are_written_to_the_remote_copy_as_well(default_store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    entry = save()
    assert run(capsys, "tag", entry.id, "good")[0] == 0
    assert run(capsys, "note", entry.id, "kept on both sides")[0] == 0
    there = (remote_copy(tmp_path, entry) / JOURNAL_FILE).read_bytes()
    assert there == (entry.folder / JOURNAL_FILE).read_bytes()
    assert "kept on both sides".encode() in there


# --- sync, fetch, verify, status ----------------------------------------------------------


def test_sync_pushes_what_is_only_on_this_computer(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    computer(tmp_path, mirror=False)
    entry = save()
    assert not remote_copy(tmp_path, entry).exists()
    status, out, _err = run(capsys, "sync")
    assert status == 0
    assert ["push", entry.id] in [line.split() for line in out.splitlines()]
    assert (remote_copy(tmp_path, entry) / ENTRY_FILE).is_file()
    status, out, _err = run(capsys, "sync")
    assert status == 0
    assert entry.id not in out  # nothing is left to do
    assert run(capsys, "sync", "--deep")[0] == 0


def test_sync_brings_stubs_and_fetch_the_data(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    computer(tmp_path, "lab")
    entry = save("measured in the lab")
    computer(tmp_path, "laptop")
    status, out, _err = run(capsys, "sync")
    assert status == 0
    assert ["pull", entry.id] in [line.split() for line in out.splitlines()]
    assert listed(capsys, [entry]) == {"measured in the lab"}
    stub = datman.get(entry.id)
    assert not stub.complete and (tmp_path / "laptop") in stub.folder.parents

    status, out, _err = run(capsys, "fetch", entry.id[:-1])
    assert status == 0
    assert entry.id in out
    fetched = datman.get(entry.id)
    assert fetched.complete and (tmp_path / "laptop") in fetched.folder.parents
    assert (fetched.folder / "data" / "scan.csv").read_bytes() == entry.path("scan.csv").read_bytes()


@pytest.mark.parametrize(("pull", "arrives", "complete"), [("full", True, True), ("stubs", True, False), ("none", False, False)])
def test_sync_pull_decides_what_comes_here(tmp_path: Path, capsys: pytest.CaptureFixture[str], pull: str, arrives: bool, complete: bool) -> None:
    computer(tmp_path, "lab")
    entry = save()
    computer(tmp_path, "laptop")
    assert run(capsys, "sync", "--pull", pull)[0] == 0
    here = tmp_path / "laptop" / entry.project / month_of(entry.id) / entry.folder.name
    assert (here / ENTRY_FILE).is_file() == arrives
    assert (here / "data" / "scan.csv").is_file() == complete


def test_sync_of_one_project_leaves_the_others(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    computer(tmp_path, mirror=False)
    mine, other = save("mine"), save("other", project="other")
    assert run(capsys, "sync", "-p", "other")[0] == 0
    assert remote_copy(tmp_path, other).is_dir() and not remote_copy(tmp_path, mine).exists()
    assert run(capsys, "sync")[0] == 0
    assert remote_copy(tmp_path, mine).is_dir()


def test_sync_without_a_remote_that_can_be_reached_fails_cleanly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from datman.roots import init_root

    init_root(tmp_path / "local", author="Tester")
    datman.configure(local=tmp_path / "local", remote=tmp_path / "unplugged", author="Tester", project="proj")
    status, _out, err = run(capsys, "sync")
    assert status == 1
    assert err.startswith("datman: ")


def test_verify_passes_sound_entries(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    save()
    for arguments in ([], ["--quick"], ["--remote"], ["-A"], ["-p", "proj"]):
        status, out, _err = run(capsys, "verify", *arguments)
        assert status == 0
        assert "no problems" in out


def test_verify_names_the_entry_and_the_file_that_changed(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    sound, changed = save("sound"), save("changed")
    target = changed.path("scan.csv")
    original = target.read_bytes()
    damage(target, original[::-1])  # other content of the same size
    status, out, _err = run(capsys, "verify")
    assert status == 1
    assert changed.id in out and "scan.csv" in out
    assert sound.id not in out
    assert run(capsys, "verify", "--quick")[0] == 0  # the size is still right
    assert run(capsys, "verify", "--remote")[0] == 0  # and so is the copy on the remote
    damage(target, original + b"appended")
    status, out, _err = run(capsys, "verify", "--quick")
    assert status == 1
    assert changed.id in out


def test_status_tells_where_everything_is(default_store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    save()
    datman.new("never finished")
    status, out, _err = run(capsys, "status")
    assert status == 0
    for text in (str(tmp_path / "config.toml"), str(tmp_path / "local"), str(tmp_path / "remote"), "Tester", "proj"):
        assert text in out


def test_status_rows_explain_the_state() -> None:
    rows = cli._status_rows(
        {
            "config": "C:/Users/me/.datman/config.toml",
            "author": "Tester",
            "host": "LAB",
            "local": "D:/data",
            "local_ready": True,
            "remote": "S:/data",
            "remote_ready": False,
            "mirror": True,
            "project": None,
            "entries": {"sim-b": 2, "exp-a": 1},
            "drafts": 2,
            "unsynced": None,
            "something_new": ["one", 2],
        }
    )
    text = dict(rows)
    assert [label for label, _text in rows if label] == [
        "config", "author", "host", "local", "remote", "mirror", "project", "entries", "drafts", "unsynced", "something new",
    ]  # fmt: skip
    assert text["local"] == "D:/data  (ready)"
    assert text["remote"].startswith("S:/data") and "not reachable" in text["remote"]
    assert text["project"].startswith("none")
    assert text["entries"].startswith("3 ")
    assert [line.split() for label, line in rows if not label] == [["1", "exp-a"], ["2", "sim-b"]]
    assert text["drafts"].startswith("2 ") and "datman drafts" in text["drafts"]
    assert "unknown" in text["unsynced"]
    assert text["something new"] == "one, 2"


def test_status_rows_of_a_computer_that_is_not_set_up() -> None:
    text = dict(cli._status_rows({"local": None, "local_ready": False, "remote": None, "remote_ready": False, "mirror": True, "entries": {}, "drafts": 0, "unsynced": None}))
    assert "datman setup" in text["local"]
    assert text["remote"] == "none"
    assert "mirror" not in text
    assert text["entries"].startswith("0 ")
    assert text["drafts"] == "none"
    assert "no remote" in text["unsynced"]
    assert dict(cli._status_rows({"remote": "S:/data", "remote_ready": True, "unsynced": 3}))["unsynced"].startswith("3 ")
    assert dict(cli._status_rows({"remote": "S:/data", "remote_ready": True, "unsynced": 0}))["unsynced"].startswith("none")


# --- drafts -------------------------------------------------------------------------------


def test_drafts_lists_what_was_never_sealed(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, _err = run(capsys, "drafts")
    assert (status, out) == (0, "no unfinished drafts\n")
    draft = datman.new("interrupted scan")
    draft.path("partial.csv").write_text("1,2\n", encoding="utf-8")
    other = datman.new("in another project", project="other")
    status, out, _err = run(capsys, "drafts")
    assert status == 0
    for text in (draft.id, "interrupted scan", str(draft.folder), "1 file", other.id, str(other.folder), "no files"):
        assert text in out


def test_drafts_seal_makes_the_draft_an_entry(default_store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    draft = datman.new("interrupted scan", notes="the laser tripped")
    draft.path("partial.csv").write_text("1,2\n", encoding="utf-8")
    status, out, _err = run(capsys, "drafts", "--seal", draft.id[:-1])
    assert status == 0
    assert draft.id in out
    entry = datman.get(draft.id)
    assert (entry.name, entry.files, entry.notes) == ("interrupted scan", ("partial.csv",), "the laser tripped")
    assert entry.verify() == []
    assert (remote_copy(tmp_path, entry) / ENTRY_FILE).is_file()
    assert datman.drafts() == []
    assert not draft.folder.exists()


def test_drafts_discard_asks_before_it_deletes(default_store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    draft = datman.new("junk")
    draft.path("partial.csv").write_text("1,2\n", encoding="utf-8")
    asked: list[str] = []
    answers = iter(["", "n", "what?", "y"])

    def reply(prompt: str = "") -> str:
        asked.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", reply)
    for _ in range(3):
        status, out, _err = run(capsys, "drafts", "--discard", draft.id)
        assert status == 1
        assert draft.folder.is_dir() and (draft.data / "partial.csv").is_file()
    status, out, _err = run(capsys, "drafts", "--discard", draft.id)
    assert status == 0
    assert not draft.folder.exists()
    assert len(asked) == 4 and str(draft.folder) in asked[0]
    assert datman.drafts() == []


def test_drafts_discard_keeps_the_draft_when_nobody_can_answer(default_store: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def nobody(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", nobody)
    draft = datman.new("junk")
    status, out, _err = run(capsys, "drafts", "--discard", draft.id)
    assert status == 1
    assert "--yes" in out
    assert draft.folder.is_dir()


def test_drafts_discard_yes_does_not_ask(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    keep, junk = datman.new("keep"), datman.new("junk")
    assert run(capsys, "drafts", "--discard", junk.id, "--yes")[0] == 0
    assert not junk.folder.exists()
    assert keep.folder.is_dir()


def test_drafts_with_an_id_that_fits_none_or_several(default_store: Any, capsys: pytest.CaptureFixture[str]) -> None:
    first, second = datman.new("first"), datman.new("second")
    for arguments in (["--seal", NOWHERE], ["--discard", NOWHERE, "--yes"], ["--seal", ""], ["--discard", os.path.commonprefix([first.id, second.id]), "-y"]):
        status, out, err = run(capsys, "drafts", *arguments)
        assert status == 1
        assert err.startswith("datman: ")
    assert first.folder.is_dir() and second.folder.is_dir()


# --- gallery ------------------------------------------------------------------------------


def test_gallery_writes_a_page_of_the_matching_entries_and_opens_it(default_store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(cli, "_open_path", opened.append)
    shown, left_out = save("cavity scan", tags="good"), save("ring scan")
    page = tmp_path / "gallery.html"
    status, out, _err = run(capsys, "gallery", "-t", "good", "-o", str(page))
    assert status == 0
    assert opened == [page]
    assert str(page) in out
    text = page.read_text(encoding="utf-8")
    assert "<html" in text.lower()
    assert shown.id in text and left_out.id not in text


def test_gallery_without_a_file_name_writes_a_temporary_page(default_store: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(cli, "_open_path", opened.append)
    entries = [save(f"scan {number}") for number in range(3)]
    assert run(capsys, "gallery")[0] == 0
    [page] = opened
    assert page.suffix == ".html" and tmp_path in page.parents
    assert all(entry.id in page.read_text(encoding="utf-8") for entry in entries)


# --- setup --------------------------------------------------------------------------------


def stored() -> Any:
    from datman.config import load_config

    return load_config()


def test_setup_marks_the_roots_and_writes_the_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    local, remote = tmp_path / "data", tmp_path / "share"
    remote.mkdir()
    status, out, _err = run(capsys, "setup", "--local", str(local), "--remote", str(remote), "--author", "Ruiheng Yin")
    assert status == 0
    assert (local / ROOT_MARKER).is_file() and (remote / ROOT_MARKER).is_file()
    assert (stored().local, stored().remote, stored().author) == (local, remote, "Ruiheng Yin")
    for text in (str(tmp_path / "config.toml"), str(local), str(remote), "Ruiheng Yin"):
        assert text in out
    assert "does not exist" not in out


def test_setup_stores_a_remote_that_is_not_there_without_creating_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    remote = tmp_path / "unplugged" / "Data-Storage"
    status, out, _err = run(capsys, "setup", "--local", str(tmp_path / "data"), "--remote", str(remote))
    assert status == 0
    assert not remote.parent.exists()
    assert stored().remote == remote
    assert f"{remote} does not exist" in out

    remote.mkdir(parents=True)  # the drive is back: setting up again initialises it
    status, out, _err = run(capsys, "setup")
    assert status == 0
    assert (remote / ROOT_MARKER).is_file()
    assert "does not exist" not in out


def test_setup_keeps_what_it_is_not_told_to_change(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    local, remote = tmp_path / "data", tmp_path / "share"
    remote.mkdir()
    assert run(capsys, "setup", "--local", str(local), "--remote", str(remote), "--author", "First")[0] == 0
    assert run(capsys, "setup", "--author", "Second")[0] == 0
    assert (stored().local, stored().remote, stored().author) == (local, remote, "Second")
    assert run(capsys, "setup", "--no-remote")[0] == 0
    assert (stored().local, stored().remote, stored().author) == (local, None, "Second")


def test_setup_needs_the_local_folder_when_it_cannot_ask(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, "setup", "--author", "Ruiheng Yin")
    assert status == 1
    assert err.startswith("datman: ") and "--local" in err
    assert not (tmp_path / "config.toml").exists()


def test_setup_asks_for_what_is_missing_and_offers_what_is_stored(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    local, remote = tmp_path / "data", tmp_path / "share"
    remote.mkdir()
    asked: list[str] = []
    answers = iter([f'  "{local}" ', str(remote), "Ruiheng Yin", "", "", ""])

    def reply(prompt: str = "") -> str:
        asked.append(prompt)
        return next(answers)

    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", reply)
    assert run(capsys, "setup")[0] == 0
    first = stored()
    assert (first.local, first.remote, first.author) == (local, remote, "Ruiheng Yin")

    assert run(capsys, "setup")[0] == 0  # Enter three times: everything stays
    assert stored() == first
    assert len(asked) == 6
    assert str(local) in asked[3] and str(remote) in asked[4] and "Ruiheng Yin" in asked[5]


def test_setup_asks_only_for_what_was_not_given(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def reply(prompt: str = "") -> str:
        asked.append(prompt)
        return "none"

    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", reply)
    assert run(capsys, "setup", "--local", str(tmp_path / "data"), "--author", "Ruiheng Yin")[0] == 0
    assert len(asked) == 1
    assert (stored().local, stored().remote, stored().author) == (tmp_path / "data", None, "Ruiheng Yin")
    assert run(capsys, "setup", "--local", str(tmp_path / "data"), "--no-remote", "--author", "Ruiheng Yin")[0] == 0
    assert len(asked) == 1


def test_setup_that_is_broken_off_changes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", gone)
    status, _out, err = run(capsys, "setup", "--local", str(tmp_path / "data"))
    assert status == 1
    assert err.startswith("datman: ")
    assert not (tmp_path / "config.toml").exists() and not (tmp_path / "data").exists()


def test_setup_does_not_store_what_only_this_shell_overrides(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATMAN_PROJECT", "from-the-shell")
    monkeypatch.setenv("DATMAN_REMOTE", str(tmp_path / "shell-remote"))
    assert run(capsys, "setup", "--local", str(tmp_path / "data"))[0] == 0
    written = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert "from-the-shell" not in written and "shell-remote" not in written
    assert os.environ["DATMAN_PROJECT"] == "from-the-shell"  # the shell itself is left as it was


def test_after_setup_everything_works_from_the_configuration(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "share").mkdir()
    assert run(capsys, "setup", "--local", str(tmp_path / "data"), "--remote", str(tmp_path / "share"), "--author", "Ruiheng Yin")[0] == 0
    monkeypatch.setenv("DATMAN_PROJECT", "proj")
    entry = save()
    assert (entry.author, entry.project) == ("Ruiheng Yin", "proj")
    assert (tmp_path / "data") in entry.folder.parents
    assert (tmp_path / "share" / "proj" / month_of(entry.id) / entry.folder.name / ENTRY_FILE).is_file()
    assert listed(capsys, [entry]) == {"test device"}


# --- update -------------------------------------------------------------------------------


def origin(monkeypatch: pytest.MonkeyPatch, recorded: dict[str, Any] | None) -> list[list[str]]:
    """Pretend pip recorded this origin; returns the list that collects the commands that get run."""
    commands: list[list[str]] = []
    monkeypatch.setattr(cli, "_direct_url", lambda: recorded)
    monkeypatch.setattr(cli, "_run", lambda command: commands.append(command) or 0)
    return commands


def test_update_reinstalls_from_the_repository_it_came_from(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://github.com/someone/datman.git"
    commands = origin(monkeypatch, {"url": url, "vcs_info": {"vcs": "git", "commit_id": "3f2a9c1", "requested_revision": "main"}})
    status, out, _err = run(capsys, "update")
    assert status == 0
    assert commands == [[sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", "--no-deps", f"git+{url}"]]
    assert url in out


def test_update_passes_on_the_failure_of_pip(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    origin(monkeypatch, {"url": "https://github.com/someone/datman.git", "vcs_info": {"vcs": "git"}})
    monkeypatch.setattr(cli, "_run", lambda command: 1)
    status, out, _err = run(capsys, "update")
    assert status == 1
    assert "not updated" in out


def test_update_of_an_editable_install_points_to_its_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    commands = origin(monkeypatch, {"url": tmp_path.as_uri(), "dir_info": {"editable": True}})
    status, out, _err = run(capsys, "update")
    assert status == 0
    assert commands == []
    assert str(tmp_path) in out and "git pull" in out


def test_update_of_a_copy_of_a_folder_says_how_to_reinstall(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    commands = origin(monkeypatch, {"url": tmp_path.as_uri(), "dir_info": {}})
    status, out, _err = run(capsys, "update")
    assert status == 1
    assert commands == []
    assert str(tmp_path) in out and "git pull" in out and "pip install" in out


@pytest.mark.parametrize("recorded", [None, {}, {"url": "https://example.org/datman-0.1.0.tar.gz", "archive_info": {}}])
def test_update_without_a_known_origin_says_how_to_install(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, recorded: dict[str, Any] | None) -> None:
    commands = origin(monkeypatch, recorded)
    status, out, _err = run(capsys, "update")
    assert status == 1
    assert commands == []
    assert "pip install" in out and "git+https://github.com/" in out


def test_the_recorded_origin_is_read_without_failing() -> None:
    recorded = cli._direct_url()
    assert recorded is None or isinstance(recorded, dict)
