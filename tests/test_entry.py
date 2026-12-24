"""Tests for datman.entry: reading a sealed entry, annotating it through the journal, verifying it."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import types
import warnings
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

import datman
from datman import _util, journal
from datman.draft import Draft
from datman.entry import Entry
from datman.errors import DatmanError, DatmanWarning, EntryNotFound, IntegrityError, SealedError

CREATED = datetime(2026, 12, 16, 21, 58, 6)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(24)
META = {"lockin": {"time_constant_s": 0.3}, "points": 41}
SOURCE = {"commit": "3f2a9c1", "dirty": True}
FILES = ("log.txt", "params.json", "raw/trace.bin", "scan.csv")


# --- helpers ------------------------------------------------------------------------------


@pytest.fixture
def np() -> Any:
    return pytest.importorskip("numpy")


@pytest.fixture
def pd() -> Any:
    return pytest.importorskip("pandas")


def new_draft(tmp_path: Path, **options: Any) -> Draft:
    settings: dict[str, Any] = {
        "name": "test-device",
        "project": "exp-cavity_scan",
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "created": CREATED,
    }
    return Draft.create(tmp_path / "drafts", **{**settings, **options})


def month(tmp_path: Path) -> Path:
    return tmp_path / "local" / "exp-cavity_scan" / "2026-12"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A sealed entry with four data files, a preview and a sealed note."""
    draft = new_draft(tmp_path, meta=META, tags=["manual"], notes="current tuned by hand", source=SOURCE)
    draft.put("scan.csv", "x,y\n1,2.5\n3,4.5\n")
    draft.put("params.json", {"gain": 3, "label": "µ"})
    draft.put("log.txt", "started\r\nfinished\n")
    draft.put("raw/trace.bin", bytes(range(16)))
    draft.preview(PNG)
    return draft.seal(month(tmp_path)).folder


@pytest.fixture
def mirror(folder: Path, tmp_path: Path) -> Path:
    """A second copy of the entry, as the remote root would hold it."""
    return Path(shutil.copytree(folder, tmp_path / "remote" / "exp-cavity_scan" / "2026-12" / folder.name))


def files_of(folder: Path) -> dict[str, bytes]:
    return {name: path.read_bytes() for name, path in _util.walk_files(folder)}


def edit(path: Path, content: bytes) -> None:
    """Change a sealed file behind datman's back."""
    _util.set_writable(path)
    path.write_bytes(content)


def remove(path: Path) -> None:
    _util.set_writable(path)
    path.unlink()


def action_of(event: dict[str, Any]) -> str:
    (action,) = set(event) - {"at", "by", "host"}
    return action


# --- the sealed record --------------------------------------------------------------------


def test_an_entry_shows_its_sealed_record(folder: Path) -> None:
    record = _util.read_json(folder / "entry.json")

    entry = Entry(folder, location="local")

    assert entry.record == record
    assert (entry.id, entry.name, entry.project) == (folder.name[:20], "test-device", "exp-cavity_scan")
    assert (entry.author, entry.host) == ("Ruiheng Yin", "XIAOXIN")
    assert entry.created == CREATED.astimezone() and entry.created.tzinfo is not None
    assert entry.sealed == _util.parse_time(record["sealed"]) and entry.sealed.tzinfo is not None
    assert (entry.meta, entry.source, entry.seal) == (META, SOURCE, record["seal"])
    assert (entry.tags, entry.priority, entry.notes, entry.journal) == (("manual",), 0, "current tuned by hand", [])
    assert (entry.folder, entry.folders, entry.location) == (folder, (folder,), "local")
    assert entry.files == FILES
    assert entry.size == sum(len(content) for name, content in files_of(folder).items() if name != "entry.json")
    assert entry.complete is True
    assert entry.preview == folder / "preview.png"


def test_an_entry_opens_from_text_and_has_no_location_by_default(folder: Path) -> None:
    entry = Entry(str(folder))
    assert (entry.folder, entry.location) == (folder, "")


def test_repr_is_one_line_with_id_project_name_and_tags(folder: Path) -> None:
    entry = Entry(folder)
    assert repr(entry) == f"Entry({entry.id} exp-cavity_scan 'test-device' [manual])"
    assert repr(entry.tag("good")) == f"Entry({entry.id} exp-cavity_scan 'test-device' [good, manual])"
    assert repr(entry.untag("good", "manual")) == f"Entry({entry.id} exp-cavity_scan 'test-device' [])"


def test_entries_are_equal_and_hashable_by_id(folder: Path, mirror: Path, tmp_path: Path) -> None:
    other = new_draft(tmp_path, name="another").seal(month(tmp_path))
    here, there = Entry(folder), Entry(mirror, location="remote")

    assert here == there and hash(here) == hash(there)
    assert here != other and here != here.id and here != None  # noqa: E711
    assert {here, there, other} == {here, other} and len({here, there, other}) == 2


@pytest.mark.parametrize("where", ["nowhere", ".", "local/exp-cavity_scan/2026-12", "an-empty-folder"])
def test_a_folder_without_a_record_is_not_an_entry(folder: Path, tmp_path: Path, where: str) -> None:
    (tmp_path / "an-empty-folder").mkdir()
    with pytest.raises(EntryNotFound, match="entry.json") as failure:
        Entry(tmp_path / where)
    assert isinstance(failure.value, LookupError) and isinstance(failure.value, DatmanError)


def test_a_file_is_not_an_entry(folder: Path) -> None:
    with pytest.raises(EntryNotFound):
        Entry(folder / "entry.json")


@pytest.mark.parametrize(
    "content",
    [
        "{ not json",
        "[1, 2]",
        '"just text"',
        '{"id": "20261216-215806-k3f9", "created": "2026-12-16T21:58:06-07:00"}',
        '{"id": "20261216-215806-k3f9", "created": "yesterday", "sealed": "2026-12-16T22:00:31-07:00"}',
    ],
)
def test_a_record_that_cannot_be_used_is_an_integrity_error(tmp_path: Path, content: str) -> None:
    (tmp_path / "entry.json").write_text(content, encoding="utf-8")
    with pytest.raises(IntegrityError, match="entry.json"):
        Entry(tmp_path)


def test_a_record_from_a_newer_version_still_loads(tmp_path: Path) -> None:
    record: dict[str, Any] = {
        "datman": _util.FORMAT_VERSION + 6,
        "id": "20270102-030405-abcd",
        "name": "from the future",
        "project": "proj",
        "created": "2027-01-02T03:04:05+01:00",
        "sealed": "2027-01-02T03:05:00+01:00",
        "author": "Someone",
        "host": "ELSEWHERE",
        "tags": ["x"],
        "priority": 2,
        "notes": "sealed by a later datman",
        "meta": {"k": 1},
        "source": {},
        "preview": None,
        "files": {"data/a.bin": {"size": 3, "sha256": hashlib.sha256(b"abc").hexdigest(), "compression": "none"}},
        "reviewers": ["someone"],
        "retention": {"years": 10},
    }
    record["seal"] = _util.seal_of(record)
    folder = tmp_path / "20270102-030405-abcd_from-the-future"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "a.bin").write_bytes(b"abc")
    (folder / "entry.json").write_text(_util.dump_json(record), encoding="utf-8")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DatmanWarning)
        entry = Entry(folder)

    assert entry.record["datman"] == 7 and entry.record["reviewers"] == ["someone"]
    assert (entry.id, entry.name, entry.tags, entry.priority) == ("20270102-030405-abcd", "from the future", ("x",), 2)
    assert (entry.notes, entry.files, entry.size, entry.complete) == ("sealed by a later datman", ("a.bin",), 3, True)
    assert entry.created.utcoffset().total_seconds() == 3600
    assert entry.read("a.bin") == b"abc"
    assert entry.verify() == []
    for annotate in (entry.star, lambda: entry.rename("named by an older datman"), lambda: entry.remove_note(1)):
        with pytest.raises(DatmanError, match="newer datman"):
            annotate()
    assert names_in(folder) == ["data", "entry.json"]


def test_a_record_with_only_the_essentials_gets_empty_defaults(tmp_path: Path) -> None:
    essentials = {"id": "20261216-215806-k3f9", "created": "2026-12-16T21:58:06-07:00", "sealed": "2026-12-16T22:00:31-07:00"}
    (tmp_path / "entry.json").write_text(json.dumps(essentials), encoding="utf-8")

    entry = Entry(tmp_path)

    assert (entry.name, entry.project, entry.author, entry.host, entry.seal) == ("", "", "", "", "")
    assert (entry.meta, entry.source, entry.tags, entry.priority, entry.notes) == ({}, {}, (), 0, "")
    assert (entry.files, entry.size, entry.preview, entry.complete) == ((), 0, None, True)
    assert repr(entry) == "Entry(20261216-215806-k3f9  '' [])"


def test_sealed_state_cannot_be_assigned(folder: Path) -> None:
    entry = Entry(folder)
    assigned = [("tags", ("x",)), ("priority", 3), ("notes", "new"), ("files", ()), ("journal", []), ("preview", None)]
    for name, value in [*assigned, ("name", "another name"), ("note_list", ())]:
        with pytest.raises(SealedError, match=rf"Entry\.{name} cannot be assigned.*rename\(\), tag\(\).*edit_note\(\)"):
            setattr(entry, name, value)
    assert (entry.name, entry.tags, entry.priority, entry.notes) == ("test-device", ("manual",), 0, "current tuned by hand")
    assert not (folder / "journal.jsonl").exists()


# --- data files ---------------------------------------------------------------------------


def test_path_finds_data_files_and_folders(folder: Path) -> None:
    entry = Entry(folder)
    assert entry.path("scan.csv") == folder / "data" / "scan.csv"
    assert entry.path("raw/trace.bin") == entry.path(PurePosixPath("raw/trace.bin")) == folder / "data" / "raw" / "trace.bin"
    assert entry.path("raw") == folder / "data" / "raw"
    assert all(entry.path(name).is_file() for name in entry.files)


def test_path_says_what_the_entry_holds_when_a_name_is_wrong(folder: Path) -> None:
    entry = Entry(folder)
    with pytest.raises(FileNotFoundError) as failure:
        entry.path("scan.txt")
    message = str(failure.value)
    assert "'scan.txt'" in message and entry.id in message
    assert all(name in message for name in FILES)


@pytest.mark.parametrize("name", ["../entry.json", "/etc/passwd", "C:/Windows/win.ini", "", "raw/../../entry.json", ".."])
def test_path_stays_inside_data(folder: Path, name: str) -> None:
    with pytest.raises(ValueError):
        Entry(folder).path(name)


def test_open_reads_and_refuses_every_mode_that_writes(folder: Path) -> None:
    entry = Entry(folder)
    with entry.open("raw/trace.bin") as file:
        assert file.read() == bytes(range(16))
    with entry.open("log.txt", "r", encoding="utf-8", newline="") as file:
        assert file.read() == "started\r\nfinished\n"
    with entry.open("scan.csv", "rt", encoding="utf-8") as file:
        assert file.readline() == "x,y\n"

    for mode in ("w", "wb", "a", "ab", "r+", "rb+", "x", "w+", "at"):
        with pytest.raises(SealedError, match="reading only"):
            entry.open("scan.csv", mode)
    with pytest.raises(SealedError):
        entry.open("new-file.bin", "wb")

    assert not (folder / "data" / "new-file.bin").exists()
    assert entry.verify() == []


def test_read_loads_by_extension_and_gives_bytes_otherwise(folder: Path) -> None:
    entry = Entry(folder)
    assert entry.read("params.json") == {"gain": 3, "label": "µ"}
    assert entry.read("log.txt") == "started\r\nfinished\n"  # exactly as stored
    assert entry.read("raw/trace.bin") == bytes(range(16))
    assert entry.read(PurePosixPath("raw/trace.bin")) == bytes(range(16))
    with pytest.raises(FileNotFoundError):
        entry.read("missing.json")


def test_read_numpy_csv_and_text_files(tmp_path: Path, np: Any, pd: Any) -> None:
    array = np.linspace(0, 1, 12).reshape(3, 4)
    frame = pd.DataFrame({"x": [1, 2], "y": [0.5, 1.5]})
    draft = new_draft(tmp_path)
    draft.put("trace.npy", array)
    draft.put("pack.npz", {"x": array, "n": np.arange(3)})
    draft.put("table.csv", frame)
    draft.put("notes.md", "# title\n")
    draft.put("run.LOG", "upper-case extension")
    draft.put("with-mark.txt", b"\xef\xbb\xbfsaved by Notepad")
    draft.put("with-mark.json", b'\xef\xbb\xbf{"a": 1}')
    entry = draft.seal(month(tmp_path))

    assert np.array_equal(entry.read("trace.npy"), array)
    pack = entry.read("pack.npz")
    assert isinstance(pack, dict) and sorted(pack) == ["n", "x"]
    assert np.array_equal(pack["x"], array) and np.array_equal(pack["n"], [0, 1, 2])
    pd.testing.assert_frame_equal(entry.read("table.csv"), frame)
    assert (entry.read("notes.md"), entry.read("run.LOG")) == ("# title\n", "upper-case extension")
    assert (entry.read("with-mark.txt"), entry.read("with-mark.json")) == ("saved by Notepad", {"a": 1})

    _util.remove_tree(entry.folder)  # on Windows this fails if read() left a file open
    assert not entry.folder.exists()


def test_read_gives_csv_as_text_without_pandas(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)  # makes `import pandas` fail
    assert Entry(folder).read("scan.csv") == "x,y\n1,2.5\n3,4.5\n"


# --- verification -------------------------------------------------------------------------


def test_verify_finds_nothing_in_a_sound_entry(folder: Path, mirror: Path) -> None:
    assert Entry(folder).verify() == [] == Entry(folder).verify(deep=False)
    assert Entry(mirror).verify() == []
    assert Entry(folder).note("annotated").star().verify() == []


def test_verify_reports_a_modified_data_file(folder: Path) -> None:
    entry = Entry(folder)

    edit(folder / "data" / "raw" / "trace.bin", bytes(16))  # same size, other content
    assert entry.verify() == ["data/raw/trace.bin: content does not match its checksum"]
    assert entry.verify(deep=False) == []  # sizes only

    edit(folder / "data" / "scan.csv", b"x,y\n")
    assert entry.verify(deep=False) == ["data/scan.csv: size is 4 bytes, sealed with 16"]
    assert len(entry.verify()) == 2


def test_verify_reports_a_modified_preview(folder: Path) -> None:
    edit(folder / "preview.png", PNG[::-1])
    assert Entry(folder).verify() == ["preview.png: content does not match its checksum"]


def test_verify_reports_a_missing_file(folder: Path) -> None:
    remove(folder / "data" / "scan.csv")
    entry = Entry(folder)
    assert entry.verify() == ["data/scan.csv: missing"] == entry.verify(deep=False)
    assert entry.complete is False and "scan.csv" in entry.files


def test_verify_reports_every_file_of_a_partly_missing_set(folder: Path) -> None:
    for name in ("scan.csv", "log.txt", "raw/trace.bin"):
        remove(folder / "data" / name)
    assert Entry(folder).verify() == ["data/log.txt: missing", "data/raw/trace.bin: missing", "data/scan.csv: missing"]


def test_verify_reports_files_that_do_not_belong(folder: Path) -> None:
    (folder / "data" / "extra.txt").write_text("sneaked in", encoding="utf-8")
    (folder / "data" / "raw" / "more.bin").write_bytes(b"1")
    (folder / "notes-to-self.txt").write_text("next to the record", encoding="utf-8")
    assert Entry(folder).verify() == [
        "data/extra.txt: not part of the sealed entry",
        "data/raw/more.bin: not part of the sealed entry",
        "notes-to-self.txt: not part of the sealed entry",
    ]
    assert Entry(folder).complete is True


def test_verify_reports_a_tampered_record(folder: Path) -> None:
    entry = Entry(folder)
    record = _util.read_json(folder / "entry.json")

    edit(folder / "entry.json", _util.dump_json({**record, "notes": "history, rewritten"}).encode("utf-8"))
    assert entry.verify() == ["entry.json: does not match its seal (the record was changed after sealing)"]
    assert Entry(folder).verify() == entry.verify()  # a fresh look sees it too

    files = {name: info for name, info in record["files"].items() if name != "data/log.txt"}
    edit(folder / "entry.json", _util.dump_json({**record, "files": files}).encode("utf-8"))
    assert entry.verify() == [
        "entry.json: does not match its seal (the record was changed after sealing)",
        "data/log.txt: not part of the sealed entry",
    ]


def test_verify_reports_a_record_that_is_gone_or_unreadable(folder: Path) -> None:
    entry = Entry(folder)
    record_text = (folder / "entry.json").read_text(encoding="utf-8")

    for damage in (b"{ torn", b"[]", record_text.replace('"points": 41', '"points": NaN').encode("utf-8")):
        edit(folder / "entry.json", damage)
        problems = entry.verify()
        assert len(problems) == 1 and "entry.json" in problems[0], problems

    remove(folder / "entry.json")
    problems = entry.verify()
    assert len(problems) == 1 and "entry.json" in problems[0]


def test_a_stub_is_sound(folder: Path) -> None:
    _util.remove_tree(folder / "data")

    stub = Entry(folder)

    assert names_in(folder) == ["entry.json", "preview.png"]
    assert stub.verify() == [] == stub.verify(deep=False)
    assert stub.complete is False
    assert (stub.files, stub.preview) == (FILES, folder / "preview.png")
    assert stub.note("seen on the laptop").verify() == []  # a stub carries a journal too


def test_a_stub_still_needs_its_preview(folder: Path) -> None:
    _util.remove_tree(folder / "data")
    remove(folder / "preview.png")
    assert Entry(folder).verify() == ["preview.png: missing"]
    assert Entry(folder).preview is None


def test_verify_reports_journal_lines_that_cannot_be_read(folder: Path) -> None:
    entry = Entry(folder).note("a good line")
    with (folder / "journal.jsonl").open("ab") as file:
        file.write(b"{ a torn line\n\n[1, 2]\n")
        file.write('{"at": "2026-12-18T10:12:00.123-07:00", "by": "x", "host": "y", "note": "fine – ü"}\n'.encode("utf-8"))
        file.write(b'{"note": "half a character \xe2\x82"}\n')

    assert entry.verify() == [
        "journal.jsonl line 2: cannot be read",
        "journal.jsonl line 4: cannot be read",
        "journal.jsonl line 6: cannot be read",
    ]
    assert [event["note"] for event in entry.refresh().journal] == ["fine – ü", "a good line"]


def names_in(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


# --- annotations --------------------------------------------------------------------------


def test_annotations_change_the_effective_state(folder: Path) -> None:
    entry = Entry(folder, author="Reviewer", host="LAB-PC")

    assert entry.note("  looks good \n") is entry
    assert entry.tag("good", "published, checked") is entry
    assert entry.tags == ("checked", "good", "manual", "published")
    assert entry.untag("manual", "published") is entry
    assert entry.tags == ("checked", "good")
    assert entry.star() is entry and entry.priority == 1
    assert entry.hide() is entry and entry.priority == -1
    assert entry.set_priority(3) is entry and entry.priority == 3

    events = entry.journal
    assert [action_of(event) for event in events] == ["note", "tag", "tag", "tag", "untag", "untag", *["priority"] * 3]
    assert [event[action_of(event)] for event in events] == [
        "looks good", "checked", "good", "published", "manual", "published", 1, -1, 3,
    ]  # fmt: skip
    assert all((event["by"], event["host"]) == ("Reviewer", "LAB-PC") for event in events)
    times = [_util.parse_time(event["at"]) for event in events]
    assert times == sorted(set(times)) and times[0] >= entry.sealed
    assert entry.notes == f"current tuned by hand\n\n[{times[0]:%Y-%m-%d %H:%M} Reviewer] looks good"
    assert (entry.author, entry.host) == ("Ruiheng Yin", "XIAOXIN")  # the entry's author is not the annotator


def test_annotations_survive_reloading_and_leave_sealed_files_alone(folder: Path) -> None:
    before = files_of(folder)

    Entry(folder).note("first").tag("good").star()
    Entry(folder).note("second\nwith two lines").untag("good")

    entry = Entry(folder)
    assert (entry.tags, entry.priority, len(entry.journal)) == (("manual",), 1, 5)
    first, second, third = entry.notes.split("\n\n")
    assert first == "current tuned by hand" and second.endswith("] first") and third.endswith("] second\nwith two lines")
    after = files_of(folder)
    lines = after.pop("journal.jsonl").decode("utf-8").split("\n")
    assert after == before
    assert lines[-1] == "" and [json.loads(line) for line in lines[:-1]] == entry.journal
    assert entry.verify() == []


def test_notes_of_an_entry_sealed_without_one_start_with_the_first_later_note(tmp_path: Path) -> None:
    entry = new_draft(tmp_path).seal(month(tmp_path))
    assert entry.notes == ""
    entry.note("first").note("second")
    stamps = [f"{_util.parse_time(event['at']):%Y-%m-%d %H:%M}" for event in entry.journal]
    assert entry.notes == f"[{stamps[0]} Ruiheng Yin] first\n\n[{stamps[1]} Ruiheng Yin] second"


def test_a_note_keeps_its_line_breaks_and_any_script(folder: Path) -> None:
    text = "first line\nsecond\u2028third – µ 冷却 🎉"
    Entry(folder).note(text)
    assert Entry(folder).journal[0]["note"] == text
    assert Entry(folder).notes.endswith("] " + text)


def test_the_annotator_defaults_to_the_os_user_and_this_machine(folder: Path) -> None:
    event = Entry(folder).star().journal[0]
    assert (event["by"], event["host"]) == _util.whoami()
    other = Entry(folder, author="Only the name").hide().journal[1]
    assert (other["by"], other["host"]) == ("Only the name", _util.whoami()[1])


def test_nothing_is_written_when_an_annotation_is_invalid(folder: Path) -> None:
    entry = Entry(folder)
    invalid: list[tuple[Callable[[], Any], type[Exception]]] = [
        (lambda: entry.note("   "), ValueError),
        (lambda: entry.note(""), ValueError),
        (lambda: entry.tag("fine", "two\nlines"), ValueError),
        (lambda: entry.tag(), ValueError),
        (lambda: entry.tag(" , "), ValueError),
        (lambda: entry.untag(), ValueError),
        (lambda: entry.untag("fine", 5), TypeError),  # type: ignore[arg-type]
        (lambda: entry.set_priority(1.5), TypeError),  # type: ignore[arg-type]
        (lambda: entry.set_priority("1"), TypeError),  # type: ignore[arg-type]
        (lambda: entry.set_priority(True), TypeError),
    ]
    for annotate, error in invalid:
        with pytest.raises(error):
            annotate()
    assert not (folder / "journal.jsonl").exists()
    assert (entry.journal, entry.tags, entry.priority) == ([], ("manual",), 0)


def test_refresh_rereads_the_journal(folder: Path) -> None:
    entry = Entry(folder)
    assert entry.tags == ("manual",)
    journal.append_event(folder, journal.make_event("tag", "from-a-sync", by="Someone", host="PC2"))
    assert entry.tags == ("manual",)  # still the cached journal
    assert entry.refresh() is entry
    assert entry.tags == ("from-a-sync", "manual") and len(entry.journal) == 1


def test_the_journal_property_hands_out_a_copy(folder: Path) -> None:
    entry = Entry(folder).star()
    entry.journal.clear()
    assert len(entry.journal) == 1 and entry.priority == 1


# --- another name, another wording --------------------------------------------------------


def test_rename_changes_the_name_and_nothing_that_was_sealed(folder: Path) -> None:
    before = files_of(folder)
    entry = Entry(folder, author="Reviewer", host="LAB-PC")

    assert entry.rename("  ring R3-C2,\n the good   one ") is entry

    assert entry.name == "ring R3-C2, the good one"
    assert entry.record["name"] == "test-device"  # what it was sealed as stays in the record ...
    assert entry.folder == folder and names_in(folder.parent) == [folder.name]  # ... and in the name of the folder
    (event,) = entry.journal
    assert (action_of(event), event["name"]) == ("name", "ring R3-C2, the good one")
    assert (event["by"], event["host"]) == ("Reviewer", "LAB-PC") and _util.parse_time(event["at"]) >= entry.sealed
    assert repr(entry) == f"Entry({entry.id} exp-cavity_scan 'ring R3-C2, the good one' [manual])"

    again = Entry(folder)
    assert (again.name, again.record["name"], again.id) == ("ring R3-C2, the good one", "test-device", entry.id)
    after = files_of(folder)
    assert json.loads(after.pop("journal.jsonl")) == event and after == before
    assert again.verify() == []


def test_the_last_rename_counts_and_the_sealed_name_can_come_back(folder: Path) -> None:
    entry = Entry(folder).rename("second name").rename("third name")
    assert (entry.name, Entry(folder).name) == ("third name", "third name")
    entry.rename("test-device")  # a change like any other: the journal says who took the old name back, and when
    assert Entry(folder).name == "test-device"
    assert [event["name"] for event in entry.journal] == ["second name", "third name", "test-device"]


def test_rename_to_the_name_an_entry_has_writes_nothing(folder: Path) -> None:
    entry = Entry(folder)
    assert entry.rename("test-device") is entry and entry.rename("  test-device \n") is entry
    assert entry.journal == [] and not (folder / "journal.jsonl").exists()
    assert folder.stat().st_mtime == int(entry.sealed.timestamp())  # not even the stamp moved

    entry.rename("second name").rename("second name").rename(" second \n name ")
    assert [event["name"] for event in entry.journal] == ["second name"]


def test_a_name_has_to_show_something(folder: Path) -> None:
    entry = Entry(folder)
    for name in ("", "   ", "\n\t", None, 5, ["a name"]):
        with pytest.raises(ValueError, match="needs a name"):
            entry.rename(name)  # type: ignore[arg-type]
    assert entry.name == "test-device" and not (folder / "journal.jsonl").exists()


def test_note_list_gives_the_notes_one_by_one(folder: Path, tmp_path: Path) -> None:
    entry = Entry(folder, author="Reviewer")
    (sealed,) = entry.note_list
    assert sealed == journal.Note(entry.created, "Ruiheng Yin", "current tuned by hand", "sealed", None)

    entry.note("first").note("second\nwith two lines")

    first, second = entry.journal
    assert entry.note_list == (
        sealed,
        journal.Note(_util.parse_time(first["at"]), "Reviewer", "first", first["at"], None),
        journal.Note(_util.parse_time(second["at"]), "Reviewer", "second\nwith two lines", second["at"], None),
    )
    assert isinstance(entry.note_list, tuple) and Entry(folder).note_list == entry.note_list
    assert [note.id for note in entry.note_list] == [journal.SEALED_NOTE, first["at"], second["at"]]
    assert entry.notes.split("\n\n", 1)[0] == sealed.text and len(entry.notes.split("\n\n")) == 3

    bare = new_draft(tmp_path, name="sealed without a note").seal(month(tmp_path))
    assert bare.note_list == () and [note.text for note in bare.note("first").note_list] == ["first"]


def test_edit_note_replaces_the_text_of_one_note(folder: Path) -> None:
    entry = Entry(folder, author="Reviewer").note("first").note("second")
    added = entry.journal[0]

    assert entry.edit_note(2, "  first, said better \n") is entry

    revised = entry.journal[-1]
    assert list(revised) == ["at", "by", "host", "revise", "text"]
    assert (revised["revise"], revised["text"], revised["by"]) == (added["at"], "first, said better", "Reviewer")
    assert [note.text for note in entry.note_list] == ["current tuned by hand", "first, said better", "second"]
    assert (entry.note_list[1].at, entry.note_list[1].edited) == (_util.parse_time(added["at"]), _util.parse_time(revised["at"]))
    assert [note.edited for note in entry.note_list[::2]] == [None, None]
    assert entry.notes.split("\n\n")[1] == f"[{_util.parse_time(added['at']):%Y-%m-%d %H:%M} Reviewer] first, said better"

    entry.edit_note(1, "tuned by hand, twice")  # the note it was sealed with
    assert entry.journal[-1]["revise"] == "sealed" and entry.notes.startswith("tuned by hand, twice\n\n[")
    assert entry.record["notes"] == "current tuned by hand"
    entry.edit_note(-1, "second, said better")  # the last one
    entry.edit_note(entry.note_list[1], "first, a third wording")  # a note itself ...
    entry.edit_note(entry.note_list[1].id, "first, a fourth wording")  # ... or what names it
    texts = ["tuned by hand, twice", "first, a fourth wording", "second, said better"]
    assert [note.text for note in entry.note_list] == texts == [note.text for note in Entry(folder).note_list]
    assert [event["note"] for event in entry.journal if "note" in event] == ["first", "second"]  # the first wordings are kept
    assert Entry(folder).verify() == []


def test_edit_note_with_the_text_a_note_has_writes_nothing(folder: Path) -> None:
    entry = Entry(folder).note("first")
    written = (folder / "journal.jsonl").read_bytes()
    assert entry.edit_note(1, "current tuned by hand") is entry and entry.edit_note(2, " first \n") is entry
    assert (folder / "journal.jsonl").read_bytes() == written and len(entry.journal) == 1
    assert entry.note_list[1].edited is None


def test_remove_note_takes_a_note_away_and_the_journal_keeps_what_it_said(folder: Path) -> None:
    entry = Entry(folder).note("first").note("second").note("third")
    first, second, third = (event["at"] for event in entry.journal)

    assert entry.remove_note(2) is entry
    assert [note.text for note in entry.note_list] == ["current tuned by hand", "second", "third"]  # the numbers move up
    entry.remove_note(-1).remove_note(1)
    assert [note.text for note in entry.note_list] == ["second"] and entry.notes.endswith("] second")
    assert [event["retract"] for event in entry.journal if "retract" in event] == [first, third, "sealed"]
    assert [event["note"] for event in entry.journal if "note" in event] == ["first", "second", "third"]
    assert entry.record["notes"] == "current tuned by hand"

    entry.remove_note(entry.note_list[0])
    assert entry.note_list == () == Entry(folder).note_list and entry.notes == ""
    assert [note.text for note in entry.note("a new start").note_list] == ["a new start"]
    assert Entry(folder).verify() == []


def test_a_note_that_is_not_there_cannot_be_edited_or_removed(folder: Path, tmp_path: Path) -> None:
    entry = Entry(folder).note("first")
    for which in (0, 3, -3, 99):
        with pytest.raises(ValueError, match=rf"{entry.id} has 2 notes: there is no note {which} \(1 is the first, -1 the last\)"):
            entry.edit_note(which, "new text")
        with pytest.raises(ValueError, match=f"there is no note {which} "):
            entry.remove_note(which)
    for which in ("2020-01-01T00:00:00.000+00:00", "", "1", True, 1.0, None):
        with pytest.raises(ValueError, match=f"{entry.id} has no note"):
            entry.remove_note(which)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match=f"{entry.id} has no note"):
            entry.edit_note(which, "new text")  # type: ignore[arg-type]
    for text in ("", "   "):
        with pytest.raises(ValueError, match="empty: remove it"):
            entry.edit_note(1, text)
    gone = entry.note_list[1]
    entry.remove_note(gone)
    written = (folder / "journal.jsonl").read_bytes()
    with pytest.raises(ValueError, match="has 1 note: there is no note 2 "):
        entry.edit_note(2, "too late")
    with pytest.raises(ValueError, match="has no note"):
        entry.edit_note(gone, "too late")  # what was removed is not there to be edited
    assert (folder / "journal.jsonl").read_bytes() == written and len(entry.journal) == 2

    bare = new_draft(tmp_path, name="sealed without a note").seal(month(tmp_path))
    with pytest.raises(ValueError, match="has 0 notes: there is no note 1 "):
        bare.remove_note(1)
    assert not (bare.folder / "journal.jsonl").exists()


# --- several copies -----------------------------------------------------------------------


def test_annotations_reach_every_copy(folder: Path, mirror: Path) -> None:
    entry = Entry(folder, mirrors=lambda: [mirror], author="Reviewer", host="LAB-PC")

    entry.note("on both").tag("good").hide()

    assert entry.folders == (folder, mirror)
    assert (mirror / "journal.jsonl").read_bytes() == (folder / "journal.jsonl").read_bytes()
    twin = Entry(mirror)
    assert (twin.tags, twin.priority, twin.notes) == (entry.tags, entry.priority, entry.notes)
    assert (twin.tags, twin.priority) == (("good", "manual"), -1) and twin.notes.endswith("Reviewer] on both")
    assert twin.verify() == [] == entry.verify()


def test_every_annotated_copy_is_stamped_with_its_newest_event(folder: Path, mirror: Path) -> None:
    entry = Entry(folder, mirrors=lambda: [mirror])
    assert folder.stat().st_mtime == int(entry.sealed.timestamp())

    entry.note("stamped")
    expected = journal.stamp_ns(entry.record, entry.journal)
    assert folder.stat().st_mtime_ns == mirror.stat().st_mtime_ns == expected
    assert expected // 10**9 == int(journal.event_time(entry.journal[-1])) >= int(entry.sealed.timestamp())

    single = Entry(folder).tag("only-here")
    assert folder.stat().st_mtime_ns == journal.stamp_ns(single.record, single.journal) != expected


def test_a_new_name_and_changed_notes_reach_every_copy_under_one_stamp(folder: Path, mirror: Path) -> None:
    entry = Entry(folder, mirrors=lambda: [mirror], author="Reviewer", host="LAB-PC")
    steps: list[Callable[[], Entry]] = [
        lambda: entry.rename("the good one"),
        lambda: entry.note("first"),
        lambda: entry.edit_note(-1, "first, said better"),
        lambda: entry.edit_note(1, "tuned by hand, twice"),
        lambda: entry.remove_note(2),
        lambda: entry.rename("the good one"),  # the name it has: nothing is written, nothing moves
    ]
    stamps: list[int] = []
    for step in steps:
        step()
        assert (mirror / "journal.jsonl").read_bytes() == (folder / "journal.jsonl").read_bytes()
        assert folder.stat().st_mtime_ns == mirror.stat().st_mtime_ns == journal.stamp_ns(entry.record, entry.journal)
        stamps.append(folder.stat().st_mtime_ns)
    assert len(set(stamps)) == 5 and stamps[-1] == stamps[-2]
    assert [action for event in entry.journal for action in event if action in journal.ACTIONS] == [
        "name", "note", "revise", "revise", "retract",
    ]  # fmt: skip
    assert all((event["by"], event["host"]) == ("Reviewer", "LAB-PC") for event in entry.journal)

    twin = Entry(mirror)
    assert (twin.name, twin.notes, twin.note_list) == (entry.name, entry.notes, entry.note_list)
    assert (twin.name, twin.notes) == ("the good one", "tuned by hand, twice")
    assert (twin.record["name"], mirror.name) == ("test-device", folder.name)
    assert twin.verify() == [] == entry.verify()


def test_mirrors_are_only_asked_when_they_are_needed(folder: Path, mirror: Path) -> None:
    calls: list[int] = []

    def mirrors() -> list[Path]:
        calls.append(1)
        return [mirror]

    entry = Entry(folder, mirrors=mirrors)
    looked_at = (
        entry.tags, entry.meta, entry.notes, entry.priority, entry.journal, entry.files, entry.size, entry.complete,
        entry.preview, entry.source, entry.record, entry.created, entry.folder, repr(entry), hash(entry),
        entry.path("scan.csv"), entry.read("params.json"), entry.verify(), entry.refresh(), entry == entry,
    )  # fmt: skip
    with entry.open("log.txt") as file:
        file.read()
    assert calls == [] and len(looked_at) == 20

    assert entry.folders == (folder, mirror) == entry.folders
    assert calls == [1]  # asked once, then remembered
    entry.refresh()
    assert entry.folders == (folder, mirror) and calls == [1, 1]
    entry.tag("x")  # uses what it remembered, then forgets it
    assert calls == [1, 1]
    entry.tag("y")
    assert calls == [1, 1, 1]


def test_a_stub_gets_its_data_from_a_mirror(folder: Path, mirror: Path) -> None:
    _util.remove_tree(folder / "data")
    calls: list[int] = []
    entry = Entry(folder, mirrors=lambda: calls.append(1) or [mirror])

    assert entry.preview == folder / "preview.png" and calls == []  # the stub has its own preview
    assert entry.path("scan.csv") == mirror / "data" / "scan.csv" and calls == [1]
    assert entry.path("raw") == mirror / "data" / "raw"
    assert entry.read("params.json") == {"gain": 3, "label": "µ"}
    with entry.open("raw/trace.bin") as file:
        assert file.read() == bytes(range(16))
    assert calls == [1] and entry.complete is False


def test_a_missing_preview_comes_from_a_mirror(folder: Path, mirror: Path) -> None:
    remove(folder / "preview.png")
    assert Entry(folder, mirrors=lambda: [mirror]).preview == mirror / "preview.png"
    assert Entry(folder, mirrors=lambda: []).preview is None
    assert Entry(folder).preview is None


def test_a_stub_without_reachable_data_says_how_to_get_it(folder: Path, tmp_path: Path) -> None:
    _util.remove_tree(folder / "data")
    for entry in (Entry(folder), Entry(folder, mirrors=lambda: [tmp_path / "unplugged"])):
        with pytest.raises(FileNotFoundError, match="fetch") as failure:
            entry.read("scan.csv")
        assert entry.id in str(failure.value) and "'scan.csv'" in str(failure.value)
        with pytest.raises(FileNotFoundError, match="fetch"):
            entry.path("raw")


def test_a_copy_that_cannot_be_written_is_skipped_with_a_warning(folder: Path, tmp_path: Path) -> None:
    gone = tmp_path / "remote" / "unplugged"
    entry = Entry(folder, mirrors=lambda: [gone])

    with pytest.warns(DatmanWarning, match="did not reach") as caught:
        entry.tag("good")

    assert len(caught) == 1 and str(gone) in str(caught[0].message)
    assert entry.tags == ("good", "manual") and not gone.exists()
    assert folder.stat().st_mtime_ns == journal.stamp_ns(entry.record, entry.journal)


def test_annotating_fails_when_no_copy_takes_it(folder: Path, mirror: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(target: Path, event: dict[str, Any]) -> None:
        raise PermissionError(13, "the share is read-only")

    monkeypatch.setattr("datman.entry.append_event", refuse)
    entry = Entry(folder, mirrors=lambda: [mirror])

    with pytest.raises(DatmanError, match="could not be annotated.*read-only"):
        entry.note("lost")

    assert entry.journal == [] and not (folder / "journal.jsonl").exists() and not (mirror / "journal.jsonl").exists()


def test_mirrors_that_cannot_be_listed_do_not_stop_an_annotation(folder: Path) -> None:
    def unreachable() -> list[Path]:
        raise OSError("the network drive is gone")

    entry = Entry(folder, mirrors=unreachable)
    with pytest.warns(DatmanWarning, match="cannot be reached.*network drive is gone"):
        entry.note("local only")
    assert entry.notes.endswith("] local only")


def test_a_copy_that_missed_an_annotation_is_caught_up_by_the_next_one(folder: Path, mirror: Path) -> None:
    Entry(folder).note("made while the remote was away")  # no mirror in sight: only the primary takes it

    entry = Entry(folder, mirrors=lambda: [mirror]).tag("good")

    assert (mirror / "journal.jsonl").read_bytes() == (folder / "journal.jsonl").read_bytes()
    assert Entry(mirror).notes == entry.notes and "while the remote was away" in entry.notes
    assert folder.stat().st_mtime_ns == mirror.stat().st_mtime_ns == journal.stamp_ns(entry.record, entry.journal)


def test_a_mirror_list_that_repeats_folders_does_not_repeat_events(folder: Path, mirror: Path) -> None:
    entry = Entry(folder, mirrors=lambda: [folder, mirror, mirror, str(mirror)])  # type: ignore[list-item]
    assert entry.folders == (folder, mirror)
    entry.note("once")
    assert len(entry.journal) == 1
    assert (folder / "journal.jsonl").read_bytes().count(b"\n") == 1 == (mirror / "journal.jsonl").read_bytes().count(b"\n")


# --- display ------------------------------------------------------------------------------


def test_repr_html_is_left_to_the_display_module(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    display = types.ModuleType("datman.display")
    display.entry_html = lambda entry: f"<card>{entry.id}</card>"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "datman.display", display)
    monkeypatch.setattr(datman, "display", display, raising=False)

    entry = Entry(folder)

    assert entry._repr_html_() == f"<card>{entry.id}</card>"


def test_text_mode_reads_utf8_whatever_the_locale_of_the_computer(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("notes.txt", "Ta₂O₅ 测试 ✓\n")
    entry = draft.seal(month(tmp_path))

    with entry.open("notes.txt", "r") as file:
        assert file.read() == "Ta₂O₅ 测试 ✓\n"
    with entry.open("notes.txt", "r", encoding="latin-1") as file:  # an explicit choice still counts
        assert file.read() != "Ta₂O₅ 测试 ✓\n"


def test_an_entry_of_a_newer_format_is_read_with_a_warning_and_not_annotated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import datman
    from datman import entry as entry_module

    monkeypatch.setattr(entry_module, "_warned_formats", set())
    store = datman.Store(tmp_path / "local", author="A", host="h", project="proj").init()
    saved = store.save("from the future", {"a.json": {"x": 1}})
    path = saved.folder / "entry.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    del record["seal"]
    record["datman"] = 2
    record["seal"] = _util.seal_of(record)
    os.chmod(path, stat.S_IWRITE)
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.warns(DatmanWarning, match="newer datman"):
        entry = store.get(saved.id)
    assert entry.newer_format and entry.read("a.json") == {"x": 1} and entry.verify() == []
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # said once per process
        store.get(saved.id)
    with pytest.raises(DatmanError, match="datman update"):
        entry.note("no")
    assert not (entry.folder / "journal.jsonl").exists()
    assert not saved.newer_format
