"""End-to-end behaviour of the store: save, mirror, find, annotate, sync, verify."""

from __future__ import annotations

import os
import stat
import struct
import zlib
from datetime import datetime
from pathlib import Path

import pytest

import datman
from datman import Entry, Store
from datman._util import ENTRY_FILE, JOURNAL_FILE, month_of, read_json, shown
from datman.roots import init_root


def tiny_png() -> bytes:
    """A valid 1x1 PNG."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def at(hour: int) -> datetime:
    return datetime(2026, 12, 1, hour).astimezone()


def twin(store: Store, entry: Entry) -> Path:
    """Where the remote copy of an entry belongs."""
    return store.remote / entry.project / month_of(entry.id) / entry.folder.name


def names(entries) -> list[str]:
    return [entry.name for entry in entries]


def test_save_writes_a_sealed_entry_to_both_roots(store: Store) -> None:
    entry = store.save(
        "test device",
        {"scan.csv": {"x": [1, 2, 3], "y": [4, 5, 6]}, "config.json": {"gain": 3}},
        meta={"points": 3, "lockin": {"time_constant_s": 0.3}},
        notes="first light",
        tags=["manual", "calibration"],
        preview=tiny_png(),
    )

    assert (entry.project, entry.name, entry.author, entry.host) == ("proj", "test device", "Tester", "testhost")
    assert entry.folder == store.local / "proj" / month_of(entry.id) / f"{entry.id}_test-device"
    assert entry.files == ("config.json", "scan.csv")
    assert entry.read("config.json") == {"gain": 3}
    assert entry.meta == {"points": 3, "lockin": {"time_constant_s": 0.3}}
    assert (entry.tags, entry.notes, entry.priority) == (("calibration", "manual"), "first light", 0)
    assert entry.preview == entry.folder / "preview.png"
    assert entry.complete and entry.verify() == []
    assert not os.access(entry.path("scan.csv"), os.W_OK)

    copy = twin(store, entry)
    assert read_json(copy / ENTRY_FILE) == entry.record
    assert Entry(copy).verify() == []
    assert store.drafts() == []


def test_a_with_block_streams_into_the_entry_and_seals_on_exit(store: Store) -> None:
    with store.new("scan", meta={"start": 1}) as draft:
        with open(draft.path("rows.csv"), "w", encoding="utf-8") as file:
            file.write("a,b\n1,2\n")
        draft.meta["points"] = 1

    entry = draft.entry
    assert entry is not None and entry.meta == {"start": 1, "points": 1}
    assert entry.path("rows.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"
    assert twin(store, entry).is_dir()


def test_a_failing_block_keeps_the_draft_for_later(store: Store) -> None:
    with pytest.raises(RuntimeError):
        with store.new("crashed") as draft:
            draft.path("partial.txt").write_text("half", encoding="utf-8")
            raise RuntimeError("the laser tripped")

    assert len(store.find()) == 0
    [kept] = store.drafts()
    assert (kept.data / "partial.txt").read_text(encoding="utf-8") == "half"

    entry = kept.seal()
    assert entry.verify() == [] and store.drafts() == []
    assert twin(store, entry).is_dir()


def test_a_one_shot_save_that_fails_before_writing_leaves_nothing_behind(store: Store) -> None:
    with pytest.raises(TypeError):
        store.save("bad", {"thing.xyz": object()})
    assert store.drafts() == [] and len(store.find()) == 0


def test_a_one_shot_save_that_fails_keeps_what_it_had_written(store: Store, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(TypeError):
        store.save("ten-hour run", {"scan.csv": "x,y\n1,2\n"}, preview=object())  # the data is fine, the preview not

    assert len(store.find()) == 0
    [kept] = store.drafts()
    assert f"draft {kept.id} kept at {shown(kept.folder)}" in capsys.readouterr().err
    assert (kept.data / "scan.csv").read_text(encoding="utf-8") == "x,y\n1,2\n"

    entry = kept.seal()  # nothing has to be measured again
    assert entry.verify() == [] and entry.files == ("scan.csv",) and store.drafts() == []


def test_get_accepts_id_prefix_and_folder_name(store: Store) -> None:
    first = store.save("alpha", {"a.txt": "1"}, created=at(9))
    store.save("beta", {"b.txt": "2"}, created=at(10))

    assert store.get(first.id) == first
    assert store.get(first.id[:13]).id == first.id
    assert store.get(first.folder.name).id == first.id
    with pytest.raises(datman.AmbiguousId):
        store.get(first.id[:8])
    with pytest.raises(datman.EntryNotFound):
        store.get("19990101-000000-zzzz")
    with pytest.raises(datman.EntryNotFound):
        store.get("20")


def test_find_filters_and_puts_important_entries_first(store: Store) -> None:
    old = store.save("old", {"a.txt": "1"}, tags="keep", meta={"power": 1.0}, created=at(9))
    mid = store.save("mid", {"a.txt": "2"}, meta={"power": 2.0}, created=at(10))
    store.save("new", {"a.txt": "3"}, tags="keep", meta={"power": 3.0}, created=at(11))

    assert names(store.find()) == ["new", "mid", "old"]
    old.star()
    assert names(store.find()) == ["old", "new", "mid"]
    mid.hide()
    assert names(store.find()) == ["old", "new"]
    assert names(store.find(hidden=True)) == ["old", "new", "mid"]
    assert names(store.find(tags="keep")) == ["old", "new"]
    assert names(store.find(where={"power": lambda power: power > 1.5})) == ["new"]
    assert names(store.find("mid", hidden=True)) == ["mid"]
    assert names(store.find(min_priority=1)) == ["old"]
    assert names(store.find(since="2026-12-01T09:30", limit=1)) == ["new"]
    assert store.last().name == "new"


def test_a_warning_names_the_line_that_called_datman(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Python shows a warning with the file and line it is attributed to: that should be the user's, whatever the way in.
    store = datman.Store(tmp_path / "local", tmp_path / "remote", author="A", host="h", project="proj").init()
    monkeypatch.setattr(store, "remote_ready", lambda: False)
    monkeypatch.setattr(datman, "_default", store)

    with pytest.warns(datman.DatmanWarning, match="saved on this computer only") as caught:
        store.save("through the store", {"a.txt": "x"})
        datman.save("through the module", {"a.txt": "x"})
        with store.new("through a draft") as draft:
            draft.put("a.txt", "x")
        store.new("sealed by hand").seal()
    assert [Path(warning.filename).name for warning in caught] == [Path(__file__).name] * 4

    monkeypatch.setattr(store, "remote_ready", lambda: True)
    with pytest.warns(datman.DatmanWarning, match="too large") as caught:
        store.save("with metadata too large to keep", {"a.txt": "x"}, meta={"trace": bytearray_like(20_000)})
    assert {Path(warning.filename).name for warning in caught} == {Path(__file__).name}


class bytearray_like:
    """Something that looks like a large numpy array."""

    def __init__(self, size: int) -> None:
        self.size, self.shape, self.dtype = size, (size,), "float64"

    def tolist(self) -> list[float]:
        return [0.0] * self.size


def test_entries_saved_within_one_second_keep_their_order(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    from datman import _util

    monkeypatch.setattr(_util, "_last_id", "")
    saved = [store.save(f"run {number}", {"a.txt": "x"}, created="2026-12-01T10:00:00") for number in range(6)]

    assert names(store.find()) == [entry.name for entry in saved[::-1]]  # newest first, although all carry the same time
    assert store.last().name == "run 5"
    assert len({entry.id[:17] for entry in saved}) == 6  # and their ids differ right after the time
    assert {entry.record["created"] for entry in saved} == {saved[0].record["created"]}


def test_annotations_reach_both_copies_and_survive_reloading(store: Store) -> None:
    entry = store.save("x", {"a.txt": "1"})
    entry.note("looks great").tag("good").star()

    again = store.get(entry.id)
    assert again.tags == ("good",) and again.priority == 1 and "looks great" in again.notes
    assert (twin(store, entry) / JOURNAL_FILE).read_bytes() == (entry.folder / JOURNAL_FILE).read_bytes()
    assert again.verify() == []


def test_saving_without_the_remote_warns_and_sync_catches_up(tmp_path: Path) -> None:
    store = Store(tmp_path / "local", tmp_path / "remote", author="Tester", host="testhost", project="proj")
    init_root(store.local)

    with pytest.warns(datman.DatmanWarning):
        entry = store.save("offline", {"a.txt": "1"})
    entry.tag("later")
    assert entry.verify() == [] and store.status()["unsynced"] is None

    store.init()  # the remote comes back
    report = store.sync()
    assert report.pushed == [entry.id] and report.ok
    assert Entry(twin(store, entry)).tags == ("later",)
    assert store.sync().pushed == []
    assert store.status()["unsynced"] == 0


def test_another_computer_finds_reads_and_annotates_after_sync(tmp_path: Path) -> None:
    remote = tmp_path / "remote"
    lab = Store(tmp_path / "lab", remote, author="Tester", host="lab", project="proj").init()
    laptop = Store(tmp_path / "laptop", remote, author="Tester", host="laptop", project="proj").init()
    entry = lab.save("scan", {"a.txt": "data"}, preview=tiny_png())

    assert len(laptop.find()) == 0
    assert laptop.sync().pulled == [entry.id]
    [stub] = laptop.find()
    assert stub.id == entry.id and not stub.complete and stub.preview is not None
    assert stub.verify() == []
    assert stub.path("a.txt").read_text(encoding="utf-8") == "data"  # read through to the remote copy

    stub.tag("seen-on-laptop")
    assert lab.sync().merged == [entry.id]
    assert lab.get(entry.id).tags == ("seen-on-laptop",)

    fetched = laptop.fetch(entry.id)
    assert fetched.complete and fetched.verify() == []
    assert fetched.tags == ("seen-on-laptop",)


def test_verify_reports_a_damaged_file(store: Store) -> None:
    entry = store.save("x", {"a.txt": "1"})
    target = entry.path("a.txt")
    os.chmod(target, stat.S_IREAD | stat.S_IWRITE)
    target.write_text("tampered", encoding="utf-8")

    problems = store.verify()
    assert list(problems) == [entry.id] and "a.txt" in problems[entry.id][0]
    assert store.verify(root="remote") == {}


def test_reads_are_scoped_to_the_current_project(store: Store) -> None:
    alpha = store.save("a", {"a.txt": "1"}, project="alpha")
    beta = store.save("b", {"b.txt": "2"}, project="beta")

    assert [entry.id for entry in store.find(project="alpha")] == [alpha.id]
    assert {entry.id for entry in store.find(project="*")} == {alpha.id, beta.id}
    assert len(store.find()) == 0  # the store's own project holds nothing
    assert store.get(beta.id).project == "beta"  # an id is found wherever it lives
    assert store.status()["entries"] == {"alpha": 1, "beta": 1}


def test_entries_can_be_backdated_when_importing_old_data(store: Store) -> None:
    entry = store.save("legacy", {"a.txt": "1"}, created=datetime(2024, 3, 5, 14, 30))
    assert entry.id.startswith("20240305-143000-")
    assert entry.folder.parent.name == "2024-03"


def test_the_store_limits_path_lengths_for_both_roots(store: Store) -> None:
    draft = store.new("x")
    assert draft.path_budget == 228 - max(len(str(store.local)), len(str(store.remote)))
    draft.discard()


def test_writing_needs_a_configured_and_initialised_root(tmp_path: Path) -> None:
    with pytest.raises(datman.NotARootError):
        Store(tmp_path / "not-set-up", project="proj").new("x")
    with pytest.raises(datman.ConfigError):
        Store(project="proj").new("x")
    with pytest.raises(datman.ConfigError):
        Store(tmp_path / "local", project="not a valid name").init().new("x")


def test_module_level_functions_use_the_configured_store(tmp_path: Path) -> None:
    datman.configure(local=tmp_path / "local", remote=None, author="Me", project="demo").init()

    entry = datman.save("hello", {"greeting.txt": "hi"}, tags="demo")
    assert datman.get(entry.id) == entry
    assert [found.id for found in datman.find(tags="demo")] == [entry.id]
    assert datman.last() == entry
    assert datman.status()["entries"] == {"demo": 1}
    assert datman.status()["remote"] is None


def test_a_fuzzy_search_forgives_typing_errors_in_sealed_text_and_later_notes(store: Store) -> None:
    ring = store.save("ring R3-C2, TE sweep", {"a.txt": "x"}, notes="clean lorentzian", meta={"laser": {"power_mW": 1.5}})
    other = store.save("grating coupler v7", {"a.txt": "x"}, tags="reference")
    assert store.find("lorentizan") == [] and store.find("r3c2") == []
    assert store.find("lorentizan r3c2", fuzzy=True) == [ring]
    assert store.find("refernce", fuzzy=True) == [other]
    assert store.find("powermw", fuzzy=True) == [ring]  # a metadata key, written without its underscore

    other.note("fano lineshape after all")
    assert store.find("lineshpae", fuzzy=True) == [other]
    assert store.find("lineshape") == store.find("lineshape", fuzzy=True) == [other]
    assert store.find("lorentzian sweep", fuzzy=True, project="*", root="all") == [ring]
