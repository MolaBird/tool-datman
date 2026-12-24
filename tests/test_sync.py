"""Roots: markers, layout, listings, locating folders, copying entries, and syncing two roots.

The entries used here are built by hand, strictly from section 2 of docs/DESIGN.md, so these tests
also check the on-disk format independently of entry.py and draft.py.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from datman import journal, roots
from datman._util import (
    ENTRY_FILE,
    ID_LENGTH,
    JOURNAL_FILE,
    ROOT_MARKER,
    WORK_DIR,
    dump_json,
    folder_name,
    hash_file,
    iso,
    month_of,
    new_id,
    read_json,
    seal_of,
    set_readonly,
    set_writable,
    walk_files,
    whoami,
)
from datman.errors import ConflictError, DatmanError, EntryNotFound, IntegrityError, NotARootError
from datman.roots import SyncReport, copy_entry, find_folders, init_root, sync_roots

ZONE = timezone(timedelta(hours=-7))
CREATED = datetime(2026, 12, 16, 21, 58, 6, tzinfo=ZONE)
LATER = datetime(2027, 6, 1, 12, 0, 0, tzinfo=ZONE)  # after every sealing time used below
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64))  # stands in for a preview image
FILES = {"data/scan.csv": b"x,y\n1,2\n", "data/raw/trace.bin": bytes(range(256)) * 40}

Events = list[tuple[str, str]]


# --- building blocks ----------------------------------------------------------------------


def at(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZONE)


def make_entry(
    root: Path,
    project: str = "exp-cavity_scan",
    name: str = "test device",
    *,
    created: datetime = CREATED,
    entry_id: str | None = None,
    files: Mapping[str, bytes] = FILES,
    preview: bytes | None = PNG,
    notes: str = "current tuned by hand",
    events: Iterable[Mapping[str, Any]] = (),
) -> Path:
    """Build a sealed entry folder by hand, following section 2 of the design to the letter."""
    entry_id = entry_id or new_id(created)
    folder = root / project / month_of(entry_id) / folder_name(entry_id, name)
    folder.mkdir(parents=True)
    contents = dict(files) | ({"preview.png": preview} if preview is not None else {})
    for relative, payload in contents.items():
        (folder / relative).parent.mkdir(parents=True, exist_ok=True)
        (folder / relative).write_bytes(payload)
    record: dict[str, Any] = {
        "datman": 1,
        "id": entry_id,
        "name": name,
        "project": project,
        "created": iso(created),
        "sealed": iso(created + timedelta(minutes=2, seconds=25)),
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "tags": ["manual"],
        "priority": 0,
        "notes": notes,
        "meta": {"lockin": {"time_constant_s": 0.3}, "points": 41, "label": "Ta₂O₅ ring"},
        "source": {
            "repo": "https://github.com/user/exp-cavity_scan",
            "commit": "3f2a9c1",
            "dirty": True,
            "script": "cavity_scan.ipynb",
            "python": "3.12.10",
            "datman": "0.1.0",
            "platform": "Windows-11",
        },
        "preview": "preview.png" if preview is not None else None,
        "files": {
            relative: {"size": path.stat().st_size, "sha256": hash_file(path)} for relative, path in walk_files(folder)
        },
    }
    record["seal"] = seal_of(record)
    (folder / ENTRY_FILE).write_bytes(dump_json(record).encode("utf-8"))
    for _relative, path in walk_files(folder):
        set_readonly(path)
    for event in events:
        journal.append_event(folder, event)
    journal.stamp(folder, record)
    return folder


def note(text: str, minutes: int, by: str = "Ruiheng Yin", host: str = "XIAOXIN") -> dict[str, Any]:
    return journal.make_event("note", text, by=by, host=host, at=LATER + timedelta(minutes=minutes))


def tag(text: str, minutes: int) -> dict[str, Any]:
    return journal.make_event("tag", text, by="Ruiheng Yin", host="XIAOXIN", at=LATER + timedelta(minutes=minutes))


def change(action: str, value: Any, minutes: int, by: str = "Ruiheng Yin", host: str = "XIAOXIN") -> dict[str, Any]:
    return journal.make_event(action, value, by=by, host=host, at=LATER + timedelta(minutes=minutes))


def state_of(folder: Path) -> journal.State:
    """What the record and the journal of an entry folder add up to."""
    return journal.fold(read_json(folder / ENTRY_FILE), journal.read_events(folder))


def annotate(folder: Path, *events: Mapping[str, Any]) -> None:
    """What annotating one copy of an entry does: append the events, then stamp the folder."""
    for event in events:
        journal.append_event(folder, event)
    journal.stamp(folder)


def rewrite(path: Path, payload: bytes) -> None:
    """Change a sealed file behind datman's back."""
    set_writable(path)
    path.write_bytes(payload)
    set_readonly(path)


def reseal(folder: Path, **changes: Any) -> None:
    """Change fields of a record and seal it again: valid by its seal, whatever it now says."""
    record = read_json(folder / ENTRY_FILE)
    record.update(changes)
    record["seal"] = seal_of(record)
    rewrite(folder / ENTRY_FILE, dump_json(record).encode("utf-8"))


def ident(folder: Path) -> str:
    return folder.name[:ID_LENGTH]


def twin(root: Path, folder: Path) -> Path:
    """Where the copy of an entry folder belongs in another root."""
    return root / folder.parent.parent.name / folder.parent.name / folder.name


def snapshot(folder: Path) -> dict[str, bytes]:
    """Every file of a folder with its content."""
    return {name: path.read_bytes() for name, path in walk_files(folder)}


def sealed_files(folder: Path) -> dict[str, bytes]:
    return {name: content for name, content in snapshot(folder).items() if name != JOURNAL_FILE}


def stamp_of(folder: Path) -> int:
    """The stamp an entry folder must carry, in nanoseconds: second of its latest change plus journal checksum."""
    return journal.stamp_ns(read_json(folder / ENTRY_FILE), journal.read_events(folder))


def seconds(moment: datetime) -> int:
    return int(moment.timestamp())


def listed_stamp(folder: Path) -> int:
    """The stamp of an entry as a directory listing shows it, which is all a sync looks at."""
    month = folder.parent
    return roots.list_entries(month.parent.parent, month.parent.name, month.name)[ident(folder)][1]


def identity(folder: Path) -> dict[str, tuple[int, int]]:
    """Which sealed files a folder holds, as file identity and time: unchanged means none was written again."""
    return {
        name: (path.stat().st_ino, path.stat().st_mtime_ns)
        for name, path in walk_files(folder)
        if name != JOURNAL_FILE
    }


def incoming(root: Path) -> list[str]:
    """Copies in flight that were left behind in a root."""
    area = root / WORK_DIR / "incoming"
    return sorted(item.name for item in area.iterdir()) if area.is_dir() else []


def writable(path: Path) -> bool:
    return os.access(path, os.W_OK)


def count_listings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the name of every directory that gets listed from now on."""
    listed: list[str] = []
    scandir = os.scandir

    def spy(path: Any = ".") -> Any:
        listed.append(Path(path).name)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", spy)
    return listed


def collector() -> tuple[Events, Any]:
    events: Events = []
    return events, lambda action, entry_id: events.append((action, entry_id))


@pytest.fixture
def local(tmp_path: Path) -> Path:
    return init_root(tmp_path / "local", author="Tester")


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    return init_root(tmp_path / "remote", author="Tester")


# --- root markers -------------------------------------------------------------------------


def test_init_root_creates_the_folder_and_its_marker(tmp_path: Path) -> None:
    root = tmp_path / "deep" / "data"
    assert not roots.is_root(root)

    assert init_root(root, author="Ruiheng Yin") == root
    marker = read_json(root / ROOT_MARKER)
    assert list(marker) == ["datman_root", "created", "by"]
    assert marker["datman_root"] == 1 and marker["by"] == "Ruiheng Yin"
    assert datetime.fromisoformat(marker["created"]).utcoffset() is not None
    assert roots.is_root(root)
    roots.require_root(root)
    assert [item.name for item in root.iterdir()] == [ROOT_MARKER]


def test_init_root_never_disturbs_an_existing_marker(tmp_path: Path) -> None:
    root = init_root(tmp_path / "data", author="First")
    marker = root / ROOT_MARKER
    before = (marker.read_bytes(), marker.stat().st_mtime_ns)

    assert init_root(root, author="Second") == root
    assert init_root(str(root)) == root
    assert (marker.read_bytes(), marker.stat().st_mtime_ns) == before


def test_the_marker_names_the_os_user_when_no_author_is_given(tmp_path: Path) -> None:
    root = init_root(tmp_path / "data")
    assert read_json(root / ROOT_MARKER)["by"] == whoami()[0]


@pytest.mark.parametrize("content", [None, "", "not json", "[]", '{"created": "2026-12-16"}', '{"datman_root": 2}'])
def test_a_folder_without_a_sound_marker_is_not_a_root(tmp_path: Path, content: str | None) -> None:
    root = tmp_path / "data"
    root.mkdir()
    if content is not None:
        (root / ROOT_MARKER).write_text(content, encoding="utf-8")

    assert not roots.is_root(root)
    with pytest.raises(NotARootError, match="data"):
        roots.require_root(root)
    if content is not None:  # the marker is somebody's: init_root reports it and leaves it as it is
        with pytest.raises(NotARootError):
            init_root(root)
        assert (root / ROOT_MARKER).read_text(encoding="utf-8") == content


def test_require_root_says_what_is_wrong(tmp_path: Path) -> None:
    with pytest.raises(NotARootError, match="does not exist"):
        roots.require_root(tmp_path / "unmounted")
    assert not roots.is_root(tmp_path / "unmounted") and not (tmp_path / "unmounted").exists()

    (tmp_path / "plain").mkdir()
    with pytest.raises(NotARootError, match="marker"):
        roots.require_root(tmp_path / "plain")

    (tmp_path / "newer").mkdir()
    (tmp_path / "newer" / ROOT_MARKER).write_text('{"datman_root": 2}', encoding="utf-8")
    with pytest.raises(NotARootError, match="format 2"):
        roots.require_root(tmp_path / "newer")


def test_a_root_that_cannot_be_created_is_reported(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("in the way", encoding="utf-8")
    with pytest.raises(NotARootError):
        init_root(tmp_path / "file" / "data")


# --- layout -------------------------------------------------------------------------------


def test_the_layout_of_a_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    assert roots.drafts_dir(root, "exp-a") == root / ".datman" / "drafts" / "exp-a"
    assert roots.month_dir(root, "exp-a", "20261216-215806-k3f9") == root / "exp-a" / "2026-12"
    assert (
        roots.entry_folder(root, "exp-a", "20261216-215806-k3f9_test-device")
        == root / "exp-a" / "2026-12" / "20261216-215806-k3f9_test-device"
    )
    assert roots.entry_folder(root, "exp-a", "20270102-030405-0000") == root / "exp-a" / "2027-01" / "20270102-030405-0000"
    assert not root.exists()  # these only build paths
    with pytest.raises(ValueError):
        roots.entry_folder(root, "exp-a", "not-an-entry")


def test_a_hand_built_entry_sits_where_the_layout_says(local: Path) -> None:
    folder = make_entry(local, "exp-a", "test device")
    assert folder == roots.entry_folder(local, "exp-a", folder.name)
    assert folder.name == f"{ident(folder)}_test-device" and ident(folder).startswith("20261216-215806-")
    assert folder.parent == roots.month_dir(local, "exp-a", ident(folder))
    nameless = make_entry(local, "exp-a", "???")
    assert nameless.name == ident(nameless)  # a name without usable characters leaves the bare id


# --- listings -----------------------------------------------------------------------------


def test_listings_name_projects_months_and_entries(local: Path) -> None:
    make_entry(local, "exp-a", "one", created=at(2026, 11, 30))
    two = make_entry(local, "exp-a", "two", created=at(2026, 12, 1, 9), events=[note("seen", 1)])
    three = make_entry(local, "exp-a", "", created=at(2026, 12, 1, 10))  # a name without a slug
    make_entry(local, "sim-b", "four", created=at(2026, 12, 1))
    for folder in ("_archive", ".hidden", "exp-a/notes", "exp-a/2026-13", "exp-a/202612", "exp-a/2026-12/scratch"):
        (local / folder).mkdir()
    for file in ("README.txt", "exp-a/2026-10", "exp-a/2026-12/20261201-090000-zzzz_file"):
        (local / file).write_text("not a folder", encoding="utf-8")

    assert roots.list_projects(local) == ["exp-a", "sim-b"]
    assert roots.list_months(local, "exp-a") == ["2026-11", "2026-12"]
    assert roots.list_entries(local, "exp-a", "2026-12") == {
        ident(two): (two, stamp_of(two)),
        ident(three): (three, stamp_of(three)),
    }
    assert three.name == ident(three) and stamp_of(two) > stamp_of(three)


def test_listing_something_that_is_not_there_gives_nothing(local: Path, tmp_path: Path) -> None:
    assert roots.list_projects(tmp_path / "nowhere") == []
    assert roots.list_projects(local) == []
    assert roots.list_months(local, "exp-a") == []
    assert roots.list_entries(local, "exp-a", "2026-12") == {}
    assert roots.list_entries(local, ROOT_MARKER, "2026-12") == {}  # a file where a folder is expected
    assert list(roots.iter_entry_folders(local)) == []
    assert list(roots.iter_entry_folders(local, "exp-a")) == []


def test_a_listing_is_a_single_request_per_directory(local: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for hour in range(5):
        make_entry(local, "exp-a", f"n{hour}", created=at(2026, 12, 1, hour))
    listed = count_listings(monkeypatch)

    assert len(roots.list_entries(local, "exp-a", "2026-12")) == 5
    assert roots.list_months(local, "exp-a") == ["2026-12"]
    assert roots.list_projects(local) == ["exp-a"]
    assert listed == ["2026-12", "exp-a", "local"]


def test_entry_folders_come_newest_first(local: Path) -> None:
    moments = [at(2026, 10, 3), at(2026, 12, 1, 8), at(2026, 12, 1, 9), at(2027, 1, 5)]
    mine = [make_entry(local, "exp-a", f"n{index}", created=moment) for index, moment in enumerate(moments)]
    other = make_entry(local, "sim-b", "between", created=at(2026, 12, 1, 8, 30))

    assert list(roots.iter_entry_folders(local, "exp-a")) == mine[::-1]
    assert list(roots.iter_entry_folders(local, "sim-b")) == [other]
    assert list(roots.iter_entry_folders(local)) == [mine[3], mine[2], other, mine[1], mine[0]]


def test_months_outside_the_requested_span_are_not_even_listed(local: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = make_entry(local, "exp-a", "old", created=at(2026, 3, 10))
    middle = make_entry(local, "exp-a", "middle", created=at(2026, 8, 15))
    new = make_entry(local, "exp-a", "new", created=at(2026, 12, 1))
    listed = count_listings(monkeypatch)

    assert list(roots.iter_entry_folders(local, "exp-a", since=at(2026, 8, 1), until=at(2026, 9, 1))) == [middle]
    assert listed == ["exp-a", "2026-08"]
    assert list(roots.iter_entry_folders(local, "exp-a", since=at(2026, 8, 1))) == [new, middle]
    assert list(roots.iter_entry_folders(local, "exp-a", until=at(2026, 3, 31))) == [old]
    assert list(roots.iter_entry_folders(local, "exp-a", since=at(2027, 2, 1))) == []
    assert len(list(roots.iter_entry_folders(local, "exp-a", since=datetime.min, until=datetime.max))) == 3


def test_a_month_folder_at_the_edge_of_the_span_is_kept_whatever_the_time_zone(local: Path) -> None:
    # sealed late on New Year's Eve in Colorado: the folder says 2026-12, the clock in UTC already 2027
    late = make_entry(local, "exp-a", "new-year", created=datetime(2026, 12, 31, 23, 30, tzinfo=ZONE))
    assert list(roots.iter_entry_folders(local, "exp-a", since=datetime(2027, 1, 1, tzinfo=timezone.utc))) == [late]

    # made just after midnight on 1 February far east of Greenwich: in UTC still the morning of 31 January
    early = make_entry(
        local, "exp-a", "far-east", created=datetime(2027, 2, 1, 0, 30, tzinfo=timezone(timedelta(hours=14)))
    )
    assert early in list(roots.iter_entry_folders(local, "exp-a", until=datetime(2027, 1, 31, 12, tzinfo=timezone.utc)))


# --- locating folders ---------------------------------------------------------------------


def test_folders_are_found_by_id_prefix_or_folder_name(local: Path, tmp_path: Path) -> None:
    one = make_entry(local, "exp-a", "alpha", created=at(2026, 12, 1, 9))
    two = make_entry(local, "exp-a", "beta", created=at(2026, 12, 1, 10))
    old = make_entry(local, "exp-a", "gamma", created=at(2025, 3, 5, 14))
    far = make_entry(local, "sim-b", "delta", created=at(2026, 12, 2, 8))

    assert find_folders(local, ident(one)) == [one]
    assert find_folders(local, one.name) == [one]
    assert find_folders(local, ident(one)[:13]) == [one]
    assert find_folders(local, ident(one).upper()) == [one]
    assert find_folders(local, f"  {ident(one)}\n") == [one]
    assert find_folders(local, "20261201") == [one, two]  # ambiguous: the caller gets every match
    assert find_folders(local, "202612") == [one, two, far]  # across projects
    assert find_folders(local, "2026") == [one, two, far]
    assert find_folders(local, "20261") == [one, two, far]
    assert find_folders(local, "2025") == [old]
    assert find_folders(local, "202612", "sim-b") == [far]
    assert find_folders(local, ident(one), "sim-b") == []
    assert find_folders(local, ident(one), "no-such-project") == []

    for nothing in ("19990101-000000-zzzz", one.name + "x", "alpha", "2026-12", "20261201_", ident(one)[:-1] + "!"):
        assert find_folders(local, nothing) == []
    assert find_folders(tmp_path / "nowhere", ident(one)) == []


@pytest.mark.parametrize("short", ["", "2", "202", " 202 "])
def test_fewer_than_four_characters_do_not_identify_an_entry(local: Path, short: str) -> None:
    with pytest.raises(ValueError, match="at least 4"):
        find_folders(local, short)


def test_looking_up_an_id_lists_only_its_month_folder(local: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one = make_entry(local, "exp-a", "alpha", created=at(2026, 12, 1, 9))
    make_entry(local, "exp-a", "old", created=at(2025, 3, 5))
    make_entry(local, "sim-b", "other", created=at(2026, 11, 1))
    listed = count_listings(monkeypatch)

    assert find_folders(local, ident(one), "exp-a") == [one]
    assert listed == ["2026-12"]
    del listed[:]
    assert find_folders(local, "202612") == [one]
    assert listed == ["local", "2026-12", "2026-12"]  # the projects, then that month in each of them
    del listed[:]
    assert find_folders(local, "2026", "exp-a") == [one]
    assert listed == ["exp-a", "2026-12"]  # the months of the project, then those of that year
    del listed[:]
    assert find_folders(local, "not-an-id") == []
    assert listed == []


def test_two_folders_that_share_an_id_are_both_reported(local: Path) -> None:
    one = make_entry(local, "exp-a", "alpha")
    duplicate = one.with_name(one.name + " - Copy")  # what a file manager makes of copy and paste
    shutil.copytree(one, duplicate)

    assert find_folders(local, ident(one)) == [one, duplicate]
    assert find_folders(local, duplicate.name) == [duplicate]
    assert roots.list_entries(local, "exp-a", one.parent.name)[ident(one)][0] == one  # listings keep the first name


# --- copying entries ----------------------------------------------------------------------


def test_a_full_copy_is_identical_read_only_and_stamped_like_its_source(local: Path, remote: Path) -> None:
    big = {**FILES, "data/deep/er/big.bin": os.urandom(1_500_000), "data/empty.txt": b"", "data/Ta₂O₅ ring.txt": b"ok"}
    source = make_entry(local, files=big, events=[note("looks good", 1), tag("good", 2)])
    before = snapshot(source)

    copy = copy_entry(source, remote)

    assert copy == remote / "exp-cavity_scan" / "2026-12" / source.name
    assert snapshot(copy) == before == snapshot(source)
    assert set(before) == {*big, "preview.png", ENTRY_FILE, JOURNAL_FILE}
    for name, path in walk_files(copy):
        assert writable(path) == (name == JOURNAL_FILE), name
    assert listed_stamp(copy) == listed_stamp(source) == stamp_of(source) == os.stat(copy).st_mtime_ns
    assert roots.is_complete(copy)
    assert incoming(remote) == []


def test_a_stub_holds_the_record_the_preview_and_the_journal(local: Path, remote: Path) -> None:
    source = make_entry(local, events=[note("looks good", 1)])

    stub = copy_entry(source, remote, stub=True)

    assert stub == twin(remote, source)
    assert snapshot(stub) == {name: (source / name).read_bytes() for name in (ENTRY_FILE, JOURNAL_FILE, "preview.png")}
    assert not writable(stub / ENTRY_FILE) and not writable(stub / "preview.png") and writable(stub / JOURNAL_FILE)
    assert not roots.is_complete(stub) and roots.is_complete(source)
    assert listed_stamp(stub) == listed_stamp(source) == stamp_of(source)
    assert incoming(remote) == []


def test_an_entry_without_preview_journal_or_files_copies_as_well(local: Path, remote: Path) -> None:
    bare = make_entry(local, name="bare", files={}, preview=None)
    plain = make_entry(local, name="plain", preview=None)

    assert snapshot(copy_entry(bare, remote)) == snapshot(bare) and set(snapshot(bare)) == {ENTRY_FILE}
    assert set(snapshot(copy_entry(plain, remote, stub=True))) == {ENTRY_FILE}
    assert roots.is_complete(twin(remote, bare)) and not roots.is_complete(twin(remote, plain))
    assert listed_stamp(twin(remote, plain)) == stamp_of(plain)


def test_is_complete_tells_a_stub_from_a_full_copy(local: Path, remote: Path) -> None:
    source = make_entry(local)
    stub = copy_entry(source, remote, stub=True)

    assert roots.is_complete(source) and roots.is_complete(source, read_json(source / ENTRY_FILE))
    assert not roots.is_complete(stub) and not roots.is_complete(stub, read_json(stub / ENTRY_FILE))
    assert not roots.is_complete(local / "no-such-folder")
    (stub / "data" / "raw").mkdir(parents=True)
    (stub / "data" / "raw" / "trace.bin").write_bytes(b"one of two")
    assert not roots.is_complete(stub)  # a part is not the whole


def test_copying_needs_an_initialised_target_root(local: Path, tmp_path: Path) -> None:
    source = make_entry(local)
    (tmp_path / "plain").mkdir()

    with pytest.raises(NotARootError):
        copy_entry(source, tmp_path / "mistyped")
    with pytest.raises(NotARootError):
        copy_entry(source, tmp_path / "plain")
    assert not (tmp_path / "mistyped").exists() and list((tmp_path / "plain").iterdir()) == []


def test_a_folder_without_a_record_is_not_an_entry(local: Path, remote: Path) -> None:
    folder = local / "exp-a" / "2026-12" / "20261216-215806-k3f9_unfinished"
    (folder / "data").mkdir(parents=True)

    with pytest.raises(EntryNotFound, match="entry.json"):
        copy_entry(folder, remote)
    with pytest.raises(EntryNotFound):
        copy_entry(local / "exp-a" / "2026-12" / "20261216-215806-0000_gone", remote)
    assert roots.list_projects(remote) == [] and incoming(remote) == []


@pytest.mark.parametrize("payload", [b"x,y\n9,9\n", b"x,y\n1,2\n3,4\n", b""])  # same size, longer, emptied
def test_a_source_whose_data_changed_after_sealing_is_refused(local: Path, remote: Path, payload: bytes) -> None:
    source = make_entry(local)
    rewrite(source / "data" / "scan.csv", payload)

    with pytest.raises(IntegrityError, match="scan.csv"):
        copy_entry(source, remote)
    assert not twin(remote, source).exists() and roots.list_projects(remote) == []
    assert incoming(remote) == []  # no partial copy is left behind


def test_a_source_that_lost_a_file_is_refused(local: Path, remote: Path) -> None:
    source = make_entry(local)
    set_writable(source / "data" / "scan.csv")
    (source / "data" / "scan.csv").unlink()

    with pytest.raises(IntegrityError, match="scan.csv"):
        copy_entry(source, remote)
    assert not twin(remote, source).exists() and incoming(remote) == []


def test_a_record_that_does_not_match_its_seal_is_refused(local: Path, remote: Path) -> None:
    source = make_entry(local)
    record = read_json(source / ENTRY_FILE)
    rewrite(source / ENTRY_FILE, dump_json({**record, "notes": "history, rewritten"}).encode("utf-8"))
    with pytest.raises(IntegrityError, match="seal"):
        copy_entry(source, remote)
    with pytest.raises(IntegrityError, match="seal"):
        copy_entry(source, remote, stub=True)

    for garbage in (b"{ not json", b"[1, 2, 3]", b"\xff\xfe", b"{}", b'{"meta": NaN, "seal": "sha256:0"}'):
        rewrite(source / ENTRY_FILE, garbage)
        with pytest.raises(IntegrityError):
            copy_entry(source, remote)
    assert roots.list_projects(remote) == [] and incoming(remote) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"project": "../outside"},
        {"project": ""},
        {"project": None},
        {"id": "20200101-000000-0000"},
        {"files": None},
        {"files": {"../outside.txt": {"size": 1, "sha256": "0" * 64}}},
        {"files": {"/absolute.txt": {"size": 1, "sha256": "0" * 64}}},
        {"files": {"C:/drive.txt": {"size": 1, "sha256": "0" * 64}}},
        {"sealed": "the other day"},
    ],
)
def test_a_record_that_does_not_fit_the_format_is_refused_before_anything_is_written(
    local: Path, remote: Path, tmp_path: Path, changes: dict[str, Any]
) -> None:
    source = make_entry(local)
    reseal(source, **changes)

    with pytest.raises(IntegrityError):
        copy_entry(source, remote)
    assert sorted(item.name for item in remote.iterdir()) == [ROOT_MARKER]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["local", "remote"]


def test_a_manifest_entry_without_checksum_cannot_be_copied(local: Path, remote: Path) -> None:
    source = make_entry(local)
    files = read_json(source / ENTRY_FILE)["files"]
    reseal(source, files={**files, "data/scan.csv": "trust me"})

    with pytest.raises(IntegrityError, match="scan.csv"):
        copy_entry(source, remote)
    assert not twin(remote, source).exists() and incoming(remote) == []


def test_the_same_id_with_different_content_is_a_conflict(local: Path, remote: Path) -> None:
    source = make_entry(local, notes="the original")
    other = make_entry(remote, entry_id=ident(source), notes="something else")
    assert other.name == source.name
    before = (snapshot(source), snapshot(other), listed_stamp(other))

    with pytest.raises(ConflictError, match=ident(source)):
        copy_entry(source, remote)
    with pytest.raises(ConflictError):
        copy_entry(source, remote, stub=True)
    assert (snapshot(source), snapshot(other), listed_stamp(other)) == before
    assert incoming(remote) == []


def test_a_target_folder_without_a_record_is_left_untouched(local: Path, remote: Path) -> None:
    source = make_entry(local)
    squatter = twin(remote, source)
    squatter.mkdir(parents=True)
    (squatter / "stray.txt").write_bytes(b"?")

    with pytest.raises(ConflictError, match="entry.json"):
        copy_entry(source, remote)
    assert snapshot(squatter) == {"stray.txt": b"?"} and incoming(remote) == []


def test_copying_onto_an_existing_copy_only_merges_the_journals(local: Path, remote: Path) -> None:
    source = make_entry(local, events=[note("first", 1)])
    copy = copy_entry(source, remote)
    here, there = note("seen on this computer", 5), note("seen in the lab", 9, by="Somebody Else", host="LAB-PC")
    annotate(source, here)
    annotate(copy, there)
    untouched = (identity(source), identity(copy))

    assert copy_entry(source, remote) == copy

    assert journal.read_events(source) == journal.read_events(copy) == [note("first", 1), here, there]
    assert (source / JOURNAL_FILE).read_bytes() == (copy / JOURNAL_FILE).read_bytes()
    assert (identity(source), identity(copy)) == untouched
    assert listed_stamp(source) == listed_stamp(copy) == stamp_of(copy)
    assert stamp_of(copy) // 10**9 == seconds(LATER + timedelta(minutes=9))
    assert incoming(remote) == []


def test_a_stub_is_completed_file_by_file(local: Path, remote: Path) -> None:
    source = make_entry(remote, events=[note("from the lab", 1)])
    stub = copy_entry(source, local, stub=True)
    kept = identity(stub)
    annotate(stub, tag("seen-on-laptop", 4))

    assert copy_entry(source, local, stub=True) == stub
    assert not roots.is_complete(stub)  # asking for a stub again adds no data
    assert copy_entry(source, local) == stub

    assert snapshot(stub) == snapshot(source)
    assert set(snapshot(stub)) == {*FILES, "preview.png", ENTRY_FILE, JOURNAL_FILE}  # and no temporary names
    assert roots.is_complete(stub)
    for name, path in walk_files(stub):
        assert writable(path) == (name == JOURNAL_FILE), name
    assert set(kept) == {ENTRY_FILE, "preview.png"}
    assert {name: identity(stub)[name] for name in kept} == kept  # what was there has not been written again
    assert [event.get("tag") for event in journal.read_events(source)] == [None, "seen-on-laptop"]
    assert listed_stamp(stub) == listed_stamp(source) == stamp_of(source)
    assert incoming(local) == [] and incoming(remote) == []


def test_a_stub_cannot_be_completed_from_a_stub_or_a_damaged_copy(local: Path, remote: Path, tmp_path: Path) -> None:
    third = init_root(tmp_path / "third")
    source = make_entry(remote)
    stub = copy_entry(source, local, stub=True)
    relay = copy_entry(stub, third, stub=True)  # a stub of a stub is fine
    assert snapshot(relay) == snapshot(stub)

    with pytest.raises(IntegrityError, match="trace.bin"):
        copy_entry(stub, third)
    with pytest.raises(IntegrityError, match="trace.bin"):
        copy_entry(stub, init_root(tmp_path / "fourth"))
    assert set(snapshot(relay)) == {ENTRY_FILE, "preview.png"} and roots.list_projects(tmp_path / "fourth") == []

    rewrite(source / "data" / "scan.csv", b"changed!")
    with pytest.raises(IntegrityError, match="scan.csv"):
        copy_entry(source, local)
    # the file before it arrived intact and stays; the damaged one was not let in, nor any temporary name
    assert set(snapshot(stub)) == {ENTRY_FILE, "preview.png", "data/raw/trace.bin"}
    assert (stub / "data" / "raw" / "trace.bin").read_bytes() == FILES["data/raw/trace.bin"]
    assert not writable(stub / "data" / "raw" / "trace.bin") and not roots.is_complete(stub)


def test_a_file_that_is_already_in_place_is_never_replaced(local: Path, remote: Path) -> None:
    source = make_entry(remote)
    stub = copy_entry(source, local, stub=True)
    (stub / "data").mkdir()
    (stub / "data" / "scan.csv").write_bytes(b"somebody put this here")

    copy_entry(source, local)

    assert (stub / "data" / "scan.csv").read_bytes() == b"somebody put this here"  # for verify to report, not for us to fix
    assert (stub / "data" / "raw" / "trace.bin").read_bytes() == FILES["data/raw/trace.bin"]
    assert set(snapshot(stub)) == {*FILES, "preview.png", ENTRY_FILE}


def test_a_copy_that_arrives_first_from_elsewhere_is_kept_and_ours_dropped(
    local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_entry(local, events=[note("first", 1)])
    place = roots._place

    def overtaken(staged: Path, final: Path) -> bool:
        monkeypatch.setattr(roots, "_place", place)
        copy_entry(source, remote)  # another process finishes the same copy just before us
        return place(staged, final)

    monkeypatch.setattr(roots, "_place", overtaken)
    copy = copy_entry(source, remote)

    assert copy == twin(remote, source) and snapshot(copy) == snapshot(source)
    assert incoming(remote) == [] and listed_stamp(copy) == stamp_of(source)


def test_a_folder_that_appears_at_the_very_last_moment_is_not_replaced(
    local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = make_entry(local)
    rename = roots._rename

    def overtaken(staged: Path, final: Path) -> None:
        monkeypatch.setattr(roots, "_rename", rename)
        other = make_entry(remote, entry_id=ident(source), notes="theirs")  # after our last look, before the rename
        assert other == final
        rename(staged, final)

    monkeypatch.setattr(roots, "_rename", overtaken)
    with pytest.raises(ConflictError):
        copy_entry(source, remote)

    assert read_json(twin(remote, source) / ENTRY_FILE)["notes"] == "theirs"
    assert incoming(remote) == []


def test_an_interrupted_copy_leaves_no_trace(local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = make_entry(local)
    stub = copy_entry(make_entry(remote, name="other"), local, stub=True)

    def interrupted(_staged: Path, _final: Path) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(roots, "_place", interrupted)
    with pytest.raises(KeyboardInterrupt):
        copy_entry(source, remote)
    with pytest.raises(KeyboardInterrupt):
        copy_entry(twin(remote, stub), local)

    assert not twin(remote, source).exists() and incoming(remote) == []
    assert set(snapshot(stub)) == {ENTRY_FILE, "preview.png"}


# --- syncing two roots --------------------------------------------------------------------


def test_sync_pushes_local_entries_and_pulls_stubs_of_remote_ones(local: Path, remote: Path) -> None:
    mine = [
        make_entry(local, "exp-a", "mine-1", created=at(2026, 12, 1, 9), events=[note("offline note", 1)]),
        make_entry(local, "exp-a", "mine-2", created=at(2026, 11, 3)),
        make_entry(local, "sim-b", "mine-3", created=at(2026, 12, 2)),
    ]
    theirs = [
        make_entry(remote, "exp-a", "theirs-1", created=at(2026, 12, 1, 10), events=[note("from the lab", 2)]),
        make_entry(remote, "sim-c", "theirs-2", created=at(2025, 1, 1), preview=None),
    ]
    events, on_event = collector()

    report = sync_roots(local, remote, on_event=on_event)

    assert report.pushed == [ident(folder) for folder in mine]  # project by project, newest first
    assert report.pulled == [ident(folder) for folder in theirs]
    assert report.merged == report.conflicts == report.errors == [] and report.ok
    assert str(report) == "sync: pushed 3, pulled 2"
    assert sorted(events) == sorted(
        [("push", ident(folder)) for folder in mine] + [("pull", ident(folder)) for folder in theirs]
    )
    for folder in mine:
        assert snapshot(twin(remote, folder)) == snapshot(folder) and roots.is_complete(twin(remote, folder))
        assert listed_stamp(twin(remote, folder)) == listed_stamp(folder) == stamp_of(folder)
    assert snapshot(twin(local, theirs[0])) == {
        name: (theirs[0] / name).read_bytes() for name in (ENTRY_FILE, JOURNAL_FILE, "preview.png")
    }
    assert snapshot(twin(local, theirs[1])) == {ENTRY_FILE: (theirs[1] / ENTRY_FILE).read_bytes()}
    assert listed_stamp(twin(local, theirs[0])) == listed_stamp(theirs[0]) == stamp_of(theirs[0])
    assert incoming(local) == incoming(remote) == []


def test_a_second_sync_finds_nothing_to_do(local: Path, remote: Path) -> None:
    make_entry(local, "exp-a", "mine", events=[note("x", 1)])
    make_entry(remote, "sim-b", "theirs")
    assert sync_roots(local, remote) != SyncReport()
    before = (snapshot(local), snapshot(remote))
    events, on_event = collector()

    for deep in (False, True, False):
        again = sync_roots(local, remote, deep=deep, on_event=on_event)
        assert again == SyncReport() and again.ok and str(again) == "sync: nothing to do"
    assert events == [] and (snapshot(local), snapshot(remote)) == before


def test_entries_in_step_are_recognised_from_listings_alone(
    local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for hour in range(4):
        make_entry(local, "exp-a", f"mine-{hour}", created=at(2026, 12, 1, hour))
    make_entry(remote, "exp-a", "theirs", created=at(2026, 11, 1), events=[note("x", 1)])
    sync_roots(local, remote)

    listed = count_listings(monkeypatch)
    opened: list[str] = []
    read = roots.read_json
    monkeypatch.setattr(roots, "read_json", lambda path: opened.append(Path(path).name) or read(path))
    monkeypatch.setattr(journal, "reconcile", lambda *_arguments, **_options: pytest.fail("an entry was opened"))
    monkeypatch.setattr(roots, "copy_file", lambda *_arguments: pytest.fail("a file was copied"))

    assert sync_roots(local, remote) == SyncReport()
    assert opened == [ROOT_MARKER, ROOT_MARKER]  # each root is checked once, no entry is read
    months = ["2026-12", "2026-12", "2026-11", "2026-11"]
    assert sorted(listed) == sorted(["local", "remote", "exp-a", "exp-a", *months, "incoming", "incoming"])


def test_pulling_in_full_brings_the_data_along(local: Path, remote: Path) -> None:
    theirs = make_entry(remote, events=[note("from the lab", 1)])

    report = sync_roots(local, remote, pull="full")

    assert report.pulled == [ident(theirs)] and report.ok
    assert snapshot(twin(local, theirs)) == snapshot(theirs) and roots.is_complete(twin(local, theirs))
    assert sync_roots(local, remote, pull="full") == SyncReport()


def test_pulling_nothing_still_pushes_and_merges(local: Path, remote: Path) -> None:
    mine, theirs = make_entry(local, name="mine"), make_entry(remote, name="theirs")
    events, on_event = collector()

    report = sync_roots(local, remote, pull="none", on_event=on_event)

    assert report.pushed == [ident(mine)] and report.pulled == [] and report.ok
    assert events == [("push", ident(mine))]
    assert not twin(local, theirs).exists() and incoming(local) == []
    annotate(twin(remote, mine), note("from the lab", 3))
    assert sync_roots(local, remote, pull="none").merged == [ident(mine)]
    assert sync_roots(local, remote, pull="none") == SyncReport()
    assert sync_roots(local, remote).pulled == [ident(theirs)]  # and a later sync catches up


def test_a_sync_does_not_turn_stubs_into_full_copies(local: Path, remote: Path) -> None:
    theirs = make_entry(remote)
    sync_roots(local, remote)

    assert sync_roots(local, remote, pull="full") == SyncReport()
    assert sync_roots(local, remote, pull="full", deep=True) == SyncReport()
    assert not roots.is_complete(twin(local, theirs))  # fetching the data of a stub is copy_entry's job


def test_journals_written_on_each_side_reach_both(local: Path, remote: Path) -> None:
    first = note("before the first sync", 1)
    here = make_entry(local, events=[first])
    sync_roots(local, remote)
    there = twin(remote, here)
    mine = tag("good", 10)
    theirs = [note("checked in the lab ✓", 20, by="Somebody Else", host="LAB-PC"), tag("lab", 21)]
    annotate(here, mine)
    annotate(there, *theirs)
    assert listed_stamp(here) != listed_stamp(there)
    events, on_event = collector()

    report = sync_roots(local, remote, on_event=on_event)

    assert report.merged == [ident(here)] and report.pushed == report.pulled == [] and report.ok
    assert events == [("merge", ident(here))] and str(report) == "sync: merged 1"
    assert journal.read_events(here) == journal.read_events(there) == [first, mine, *theirs]
    assert (here / JOURNAL_FILE).read_bytes() == (there / JOURNAL_FILE).read_bytes()
    assert listed_stamp(here) == listed_stamp(there) == stamp_of(here)
    assert stamp_of(here) // 10**9 == seconds(LATER + timedelta(minutes=21))
    assert sealed_files(here) == sealed_files(there)
    assert sync_roots(local, remote) == SyncReport()  # and a second sync reports nothing


def test_an_annotation_that_reached_one_copy_only_is_caught_up(local: Path, remote: Path) -> None:
    here, lab = make_entry(local, name="mine"), make_entry(remote, name="theirs")
    sync_roots(local, remote)
    annotate(here, note("the remote was unreachable when I wrote this", 5))
    annotate(lab, note("written while the laptop was away", 6))

    report = sync_roots(local, remote)

    assert sorted(report.merged) == sorted([ident(here), ident(lab)])
    assert journal.read_events(twin(remote, here)) == journal.read_events(here) != []
    assert journal.read_events(twin(local, lab)) == journal.read_events(lab) != []  # a stub keeps up as well
    assert not roots.is_complete(twin(local, lab))
    assert sync_roots(local, remote) == SyncReport()


@pytest.mark.parametrize("lab_is_later", [True, False])
def test_a_rename_and_a_note_edit_made_on_two_computers_merge_on_both(
    local: Path, remote: Path, tmp_path: Path, lab_is_later: bool
) -> None:
    """Both computers work on their own copy while the remote is away; whoever syncs last is not the one who wins."""
    lab = init_root(tmp_path / "lab", author="Tester")
    first = note("measured at 3 mW", 1)
    mine = make_entry(local, name="test device", events=[first])
    sync_roots(local, remote)
    assert sync_roots(lab, remote).pulled == [ident(mine)]
    theirs, shared = twin(lab, mine), twin(remote, mine)
    sealed = sealed_files(mine)

    minute = 20 if lab_is_later else 5  # the laptop makes its changes at minutes 10 and 11
    annotate(
        mine,
        change("name", "ring R3-C2, first cooldown", 10),
        change("revise", (first["at"], "measured at 5 mW"), 11),
    )
    annotate(
        theirs,
        change("name", "ring R3-C2, the good one", minute, by="Somebody Else", host="LAB-PC"),
        change("revise", (first["at"], "measured at 4 mW, checked"), minute + 1, by="Somebody Else", host="LAB-PC"),
        change("revise", (journal.SEALED_NOTE, "current tuned by the controller"), minute + 2, by="Somebody Else", host="LAB-PC"),
    )
    assert state_of(mine).name != state_of(theirs).name

    for root in (local, lab, local):  # the laptop syncs first, then the lab, then the laptop catches up
        report = sync_roots(root, remote)
        assert report.merged == [ident(mine)] and report.pushed == report.pulled == [] and report.ok

    copies = [mine, shared, theirs]
    assert state_of(mine) == state_of(shared) == state_of(theirs)
    state = state_of(mine)
    assert state.name == ("ring R3-C2, the good one" if lab_is_later else "ring R3-C2, first cooldown")  # the later rename
    assert [text.text for text in state.notes] == [
        "current tuned by the controller",
        "measured at 4 mW, checked" if lab_is_later else "measured at 5 mW",  # and the later wording of the same note
    ]
    assert [text.at for text in state.notes] == [CREATED, LATER + timedelta(minutes=1)] and all(text.edited for text in state.notes)
    assert len(journal.read_events(mine)) == 6 and len({(folder / JOURNAL_FILE).read_bytes() for folder in copies}) == 1
    assert len({listed_stamp(folder) for folder in copies}) == 1 and listed_stamp(mine) == stamp_of(mine)
    assert stamp_of(mine) // 10**9 == seconds(LATER + timedelta(minutes=22 if lab_is_later else 11))
    assert sealed_files(mine) == sealed and read_json(theirs / ENTRY_FILE)["name"] == "test device"  # nothing sealed moved
    assert {folder.name for folder in copies} == {mine.name} and not roots.is_complete(theirs)
    assert sync_roots(local, remote) == SyncReport() == sync_roots(lab, remote)
    assert sync_roots(local, remote, deep=True) == SyncReport() == sync_roots(lab, remote, deep=True)


def test_a_stale_stamp_alone_is_set_right_without_being_reported(local: Path, remote: Path) -> None:
    here = make_entry(local, events=[note("x", 1)])
    sync_roots(local, remote)
    there = twin(remote, here)
    os.utime(there, (1_600_000_000, 1_600_000_000))
    events, on_event = collector()

    assert sync_roots(local, remote, on_event=on_event) == SyncReport() and events == []
    assert listed_stamp(there) == listed_stamp(here) == stamp_of(here)


def test_only_a_deep_sync_sees_a_journal_change_behind_equal_stamps(local: Path, remote: Path) -> None:
    here = make_entry(local)
    sync_roots(local, remote)
    there = twin(remote, here)
    journal.append_event(here, note("slipped in", 30))
    os.utime(here, ns=(listed_stamp(there), listed_stamp(there)))  # the stamps made equal by hand

    assert sync_roots(local, remote) == SyncReport()
    assert journal.read_events(there) == []

    report = sync_roots(local, remote, deep=True)
    assert report.merged == [ident(here)] and report.ok
    assert journal.read_events(there) == journal.read_events(here) == [note("slipped in", 30)]
    assert listed_stamp(there) == listed_stamp(here) == stamp_of(here)
    assert stamp_of(here) // 10**9 == seconds(LATER + timedelta(minutes=30))
    assert sync_roots(local, remote, deep=True) == SyncReport()


def test_a_deep_sync_reports_the_same_id_with_different_content(local: Path, remote: Path) -> None:
    here = make_entry(local, notes="mine")
    there = make_entry(remote, entry_id=ident(here), notes="theirs")
    before = (snapshot(here), snapshot(there))
    assert listed_stamp(here) == listed_stamp(there)  # nothing in the listings gives it away

    assert sync_roots(local, remote) == SyncReport()
    events, on_event = collector()
    report = sync_roots(local, remote, deep=True, on_event=on_event)

    assert [line.split(": ", 1)[0] for line in report.conflicts] == [ident(here)] and not report.ok
    assert report.errors == report.merged == [] and events == [("conflict", ident(here))]
    assert str(report).splitlines()[0] == "sync: conflicts 1" and "  conflict " + ident(here) in str(report)
    assert (snapshot(here), snapshot(there)) == before


def test_copies_in_conflict_never_exchange_their_journals(local: Path, remote: Path) -> None:
    here = make_entry(local, notes="mine", events=[note("about mine", 5)])
    there = make_entry(remote, entry_id=ident(here), notes="theirs", events=[note("about theirs", 9)])
    before = (snapshot(here), snapshot(there))

    report = sync_roots(local, remote)  # the stamps differ, so even a plain sync looks, and stops

    assert len(report.conflicts) == 1 and report.conflicts[0].startswith(ident(here) + ": ")
    assert report.merged == [] and (snapshot(here), snapshot(there)) == before


def test_a_stub_whose_remote_copy_is_gone_is_reported_not_pushed(local: Path, remote: Path, tmp_path: Path) -> None:
    elsewhere = init_root(tmp_path / "elsewhere")
    stub = copy_entry(make_entry(elsewhere), local, stub=True)
    events, on_event = collector()

    report = sync_roots(local, remote, on_event=on_event)

    assert report.pushed == [] and not report.ok and events == [("error", ident(stub))]
    assert len(report.errors) == 1 and report.errors[0].startswith(ident(stub) + ": ") and "stub" in report.errors[0]
    assert roots.list_projects(remote) == [] and incoming(remote) == []


def test_one_bad_entry_does_not_stop_the_others(local: Path, remote: Path) -> None:
    good = [make_entry(local, "exp-a", f"good-{hour}", created=at(2026, 12, 1, hour)) for hour in (9, 11, 13)]
    damaged = make_entry(local, "exp-a", "damaged", created=at(2026, 12, 1, 10))
    rewrite(damaged / "data" / "scan.csv", b"tampered")
    unreadable = make_entry(remote, "exp-a", "unreadable", created=at(2026, 12, 1, 12))
    rewrite(unreadable / ENTRY_FILE, b"{ this is not json")
    events, on_event = collector()

    report = sync_roots(local, remote, on_event=on_event)

    assert report.pushed == [ident(folder) for folder in reversed(good)] and not report.ok
    problems = dict(line.split(": ", 1) for line in report.errors)
    assert set(problems) == {ident(damaged), ident(unreadable)} and report.conflicts == []
    assert "scan.csv" in problems[ident(damaged)] and "entry.json" in problems[ident(unreadable)]
    assert [action for action, _entry_id in events] == ["push", "error", "push", "error", "push"]  # newest first
    assert not twin(remote, damaged).exists() and not twin(local, unreadable).exists()
    assert incoming(local) == incoming(remote) == []
    assert "  error " + ident(damaged) in str(report) and str(report).startswith("sync: pushed 3, errors 2")

    again = sync_roots(local, remote)  # the next run tries again
    assert again.pushed == [] and len(again.errors) == 2


def test_entries_of_a_newer_format_are_left_exactly_as_they_are(local: Path, remote: Path) -> None:
    def newer(folder: Path) -> Path:
        """Turn an entry into one of format 2, sealed by a rule this version does not know."""
        record = read_json(folder / ENTRY_FILE) | {"datman": 2, "layout": "something this version has never heard of"}
        record["seal"] = "sha3:" + "0" * 64
        rewrite(folder / ENTRY_FILE, dump_json(record).encode("utf-8"))
        return folder

    def state(folder: Path) -> tuple[dict[str, bytes], int]:
        return {relative: path.read_bytes() for relative, path in walk_files(folder)}, folder.stat().st_mtime_ns

    ordinary = make_entry(local, "exp-a", "ordinary", created=at(2026, 12, 1, 9))
    only_there = newer(make_entry(remote, "exp-a", "only there", created=at(2026, 12, 1, 10)))
    only_here = newer(make_entry(local, "exp-a", "only here", created=at(2026, 12, 1, 11)))
    shared = new_id(at(2026, 12, 1, 12))
    here = newer(make_entry(local, "exp-a", "on both", created=at(2026, 12, 1, 12), entry_id=shared, events=[note("here", 1)]))
    there = newer(make_entry(remote, "exp-a", "on both", created=at(2026, 12, 1, 12), entry_id=shared, events=[note("there", 2)]))
    before = [state(folder) for folder in (only_there, only_here, here, there)]

    report = sync_roots(local, remote, deep=True)

    assert report.pushed == [ident(ordinary)] and report.pulled == [] and report.merged == [] and report.conflicts == []
    problems = dict(line.split(": ", 1) for line in report.errors)
    assert set(problems) == {ident(only_there), ident(only_here), shared}
    assert all("newer datman (format 2" in text and "datman update" in text for text in problems.values())
    assert [state(folder) for folder in (only_there, only_here, here, there)] == before
    assert not twin(local, only_there).exists() and not twin(remote, only_here).exists()
    assert incoming(local) == incoming(remote) == []

    with pytest.raises(DatmanError, match="newer datman"):
        copy_entry(only_there, local, stub=True)
    assert not twin(local, only_there).exists() and incoming(local) == []


def test_unexpected_errors_are_collected_with_their_type(local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = make_entry(local, name="first", created=at(2026, 12, 1, 9))
    second = make_entry(local, name="second", created=at(2026, 12, 1, 10))
    replicate = roots._replicate

    def flaky(source: Path, target_root: Path, stub: bool) -> Path:
        if source == second:
            raise RuntimeError("cosmic ray")
        return replicate(source, target_root, stub)

    monkeypatch.setattr(roots, "_replicate", flaky)
    report = sync_roots(local, remote)

    assert report.errors == [f"{ident(second)}: RuntimeError: cosmic ray"] and report.pushed == [ident(first)]


def test_a_project_that_cannot_be_listed_is_reported_and_the_others_go_on(
    local: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_entry(local, "exp-a")
    fine = make_entry(local, "sim-b")
    list_months = roots.list_months

    def broken(root: Path, project: str) -> list[str]:
        if project == "exp-a":
            raise PermissionError("access denied")
        return list_months(root, project)

    monkeypatch.setattr(roots, "list_months", broken)
    events, on_event = collector()
    report = sync_roots(local, remote, on_event=on_event)

    assert report.pushed == [ident(fine)] and not report.ok
    assert len(report.errors) == 1 and report.errors[0].startswith("exp-a: ") and "access denied" in report.errors[0]
    assert events == [("error", "exp-a"), ("push", ident(fine))]


def test_an_error_in_the_callback_belongs_to_the_caller(local: Path, remote: Path) -> None:
    make_entry(local)

    def careless(_action: str, _entry_id: str) -> None:
        raise OSError("the progress bar fell over")

    with pytest.raises(OSError, match="progress bar"):
        sync_roots(local, remote, on_event=careless)


def test_sync_checks_its_arguments_before_touching_anything(local: Path, tmp_path: Path) -> None:
    make_entry(local)
    with pytest.raises(NotARootError, match="unmounted"):
        sync_roots(local, tmp_path / "unmounted")
    with pytest.raises(NotARootError, match="mistyped"):
        sync_roots(tmp_path / "mistyped", local)
    assert not (tmp_path / "unmounted").exists() and not (tmp_path / "mistyped").exists()

    remote = init_root(tmp_path / "remote")
    for pull in ("stub", "all", "FULL", "", None, True):
        with pytest.raises(ValueError, match="pull"):
            sync_roots(local, remote, pull=pull)  # type: ignore[arg-type]
    for projects in (["../elsewhere"], ["exp-a", "*"], "not a name"):
        with pytest.raises(ValueError, match="project"):
            sync_roots(local, remote, projects=projects)
    assert sorted(item.name for item in remote.iterdir()) == [ROOT_MARKER]


def test_a_sync_can_be_limited_to_named_projects(local: Path, remote: Path) -> None:
    first, second = make_entry(local, "exp-a"), make_entry(local, "sim-b")
    third = make_entry(remote, "sim-c")

    assert sync_roots(local, remote, projects=["exp-a"]) == SyncReport(pushed=[ident(first)])
    assert roots.list_projects(remote) == ["exp-a", "sim-c"] and roots.list_projects(local) == ["exp-a", "sim-b"]
    assert sync_roots(local, remote, projects="sim-c") == SyncReport(pulled=[ident(third)])  # one name, not its letters
    assert sync_roots(local, remote, projects=iter(["no-such-project", "sim-b"])) == SyncReport(pushed=[ident(second)])
    assert sync_roots(local, remote, projects=[]) == SyncReport()


def test_roots_may_be_given_as_text(local: Path, remote: Path) -> None:
    mine = make_entry(local)
    report = sync_roots(str(local), str(remote))  # type: ignore[arg-type]
    assert report.pushed == [ident(mine)]
    assert copy_entry(str(mine), str(remote)) == twin(remote, mine)  # type: ignore[arg-type]
    assert find_folders(str(remote), ident(mine)) == [twin(remote, mine)]  # type: ignore[arg-type]


def test_the_report_counts_and_explains() -> None:
    empty = SyncReport()
    assert (empty.pushed, empty.pulled, empty.merged, empty.conflicts, empty.errors) == ([], [], [], [], [])
    assert empty.ok and str(empty) == "sync: nothing to do"
    assert SyncReport(["a"], ["b"], ["c"], [], []).ok  # positional, in the order of the contract

    report = SyncReport(pushed=["a", "b"], pulled=["c"], conflicts=["d: differs"], errors=["e: broke", "f: broke"])
    assert not report.ok and not SyncReport(conflicts=["d: differs"]).ok and not SyncReport(errors=["e: x"]).ok
    assert str(report).splitlines() == [
        "sync: pushed 2, pulled 1, conflicts 1, errors 2",
        "  conflict d: differs",
        "  error e: broke",
        "  error f: broke",
    ]
    flood = str(SyncReport(errors=[f"{number}: broke" for number in range(50)])).splitlines()
    assert len(flood) == 22 and flood[0] == "sync: errors 50" and flood[-1] == "  ... and 30 more"


# --- what a crash leaves behind -------------------------------------------------------------


def test_a_fetch_that_was_cut_off_leaves_nothing_once_it_is_repeated(local: Path, remote: Path) -> None:
    source = make_entry(remote)
    stub = copy_entry(source, local, stub=True)
    leftover = stub / "data" / "scan.csv.0a1b.tmp"  # the name a file is fetched under until it is complete
    leftover.parent.mkdir(exist_ok=True)
    leftover.write_bytes(b"half of the fi")

    assert copy_entry(source, local) == stub

    assert not leftover.exists() and snapshot(stub) == snapshot(source)


def test_a_sync_clears_copies_that_were_abandoned_long_ago(local: Path, remote: Path) -> None:
    make_entry(local)
    area = remote / WORK_DIR / "incoming"
    for name in ("abandoned.0a1b2c", "in-flight.3d4e5f"):
        (area / name / "data").mkdir(parents=True)
        (area / name / "data" / "scan.csv").write_bytes(b"half of the fi")
    long_ago = time.time() - roots.ABANDONED - 3600
    os.utime(area / "abandoned.0a1b2c", (long_ago, long_ago))

    assert sync_roots(local, remote).ok

    assert incoming(remote) == ["in-flight.3d4e5f"]  # a copy that may still be on its way is left alone
