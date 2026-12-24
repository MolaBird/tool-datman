"""The journal: events, their merging and folding, folder stamps, reconciling copies."""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import re
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from datman import journal
from datman._util import ENTRY_FILE, JOURNAL_FILE, dump_json, parse_time, write_atomic

MST = timezone(timedelta(hours=-7))
CREATED = "2026-12-16T21:58:06-07:00"
SEALED = "2026-12-16T22:00:31-07:00"
SEALED_STAMP = int(datetime(2026, 12, 16, 22, 0, 31, tzinfo=MST).timestamp())
SEALED_NS = SEALED_STAMP * 10**9  # the folder time of an entry without journal
LATER = datetime(2026, 12, 18, 10, 0, tzinfo=MST)
AT_PATTERN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d")

Event = dict[str, Any]


@pytest.fixture(autouse=True)
def fresh_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts as a new process would: no event issued yet."""
    monkeypatch.setattr(journal, "_last_issued", None)


def record(**changes: Any) -> dict[str, Any]:
    sealed = {
        "id": "20261216-215806-k3f9",
        "created": CREATED,
        "sealed": SEALED,
        "author": "Ruiheng Yin",
        "tags": ["manual"],
        "priority": 0,
        "notes": "",
    }
    return {**sealed, **changes}


def make(action: str, value: Any, at: datetime | None = None, by: str = "Ruiheng Yin") -> Event:
    return journal.make_event(action, value, by=by, host="XIAOXIN", at=at)


def event(action: str, value: Any, minute: float, by: str = "Ruiheng Yin") -> Event:
    """An event made `minute` minutes into a later day."""
    return make(action, value, at=LATER + timedelta(minutes=minute), by=by)


def entry_folder(folder: Path, events: Iterable[Event] = ()) -> Path:
    folder.mkdir(parents=True)
    write_atomic(folder / ENTRY_FILE, dump_json(record()))
    for item in events:
        journal.append_event(folder, item)
    return folder


def copies(tmp_path: Path, *journals: Iterable[Event]) -> list[Path]:
    """One folder per journal, as the same entry would sit in several roots."""
    return [entry_folder(tmp_path / f"root{index}" / "entry", events) for index, events in enumerate(journals)]


def stamp_of(*events: Event) -> int:
    """The folder time, in nanoseconds, of the test record carrying exactly these events."""
    return journal.stamp_ns(record(), events)


def folder_time(folder: Path) -> int:
    return os.stat(folder).st_mtime_ns


def clock(monkeypatch: pytest.MonkeyPatch, moments: Iterable[datetime]) -> None:
    ticks: Iterator[datetime] = iter(moments)
    monkeypatch.setattr(journal, "now", lambda: next(ticks))


# --- make_event ---------------------------------------------------------------------------


def test_an_event_has_a_time_an_author_a_host_and_one_action() -> None:
    made = journal.make_event("note", "looks good", by="Ruiheng Yin", host="XIAOXIN")
    assert list(made) == ["at", "by", "host", "note"]
    assert (made["by"], made["host"], made["note"]) == ("Ruiheng Yin", "XIAOXIN", "looks good")
    assert AT_PATTERN.fullmatch(made["at"])
    assert abs(parse_time(made["at"]) - datetime.now(timezone.utc)) < timedelta(seconds=5)
    assert json.loads(json.dumps(made)) == made


@pytest.mark.parametrize("action", journal.ACTIONS)
def test_every_action_can_be_made(action: str) -> None:
    value = 1 if action == "priority" else "good"
    made = make(action, (journal.SEALED_NOTE, value) if action == "revise" else value)
    assert set(made) == {"at", "by", "host", action} | ({"text"} if action == "revise" else set())
    assert made[action] == (journal.SEALED_NOTE if action == "revise" else value)


def test_the_actions_are_the_documented_seven() -> None:
    assert journal.ACTIONS == ("note", "tag", "untag", "priority", "name", "revise", "retract")
    assert journal.SEALED_NOTE == "sealed"


def test_a_note_is_stripped_and_keeps_its_inner_lines() -> None:
    assert make("note", "  first line\nsecond δ line  \n")["note"] == "first line\nsecond δ line"


@pytest.mark.parametrize("text", ["", "   ", "\n\t "])
def test_a_note_cannot_be_empty(text: str) -> None:
    with pytest.raises(ValueError, match="empty"):
        make("note", text)


@pytest.mark.parametrize("action", ["tag", "untag"])
def test_a_tag_event_carries_exactly_one_clean_tag(action: str) -> None:
    assert make(action, "  good ")[action] == "good"
    assert make(action, ["to do"])[action] == "to do"
    for value in ("", " , ", "a,b", ["a", "b"], [], None, "two\nlines"):
        with pytest.raises(ValueError):
            make(action, value)
    for value in (5, [5], [None]):
        with pytest.raises(TypeError):
            make(action, value)


def test_a_priority_event_carries_a_whole_number() -> None:
    assert [make("priority", level)["priority"] for level in (1, 0, -1)] == [1, 0, -1]
    from_numpy = make("priority", np.int64(2))
    assert from_numpy["priority"] == 2
    assert type(from_numpy["priority"]) is int
    json.dumps(from_numpy)
    for value in (True, False, 1.0, "1", None):
        with pytest.raises(TypeError):
            make("priority", value)


def test_a_name_event_carries_the_name_on_one_line() -> None:
    assert make("name", "a better name")["name"] == "a better name"
    assert make("name", "  ring R3-C2,\n TE   sweep ")["name"] == "ring R3-C2, TE sweep"
    assert make("name", "腔扫描 ★")["name"] == "腔扫描 ★"
    for value in ("", "   ", "\n\t", None, 5, ["a name"]):
        with pytest.raises(ValueError, match="name"):
            make("name", value)


def test_a_revise_event_names_the_note_and_carries_its_new_text() -> None:
    added = event("note", "first wording", 1)
    made = make("revise", (added["at"], "  second wording\nwith δ two lines \n"))
    assert list(made) == ["at", "by", "host", "revise", "text"]
    assert (made["revise"], made["text"]) == (added["at"], "second wording\nwith δ two lines")
    assert make("revise", [journal.SEALED_NOTE, "as a list"])["revise"] == "sealed"
    assert json.loads(json.dumps(made)) == made
    for text in ("", "   ", "\n\t "):
        with pytest.raises(ValueError, match="empty"):
            make("revise", (added["at"], text))
    for note in ("", None, 1, parse_time(added["at"])):
        with pytest.raises(ValueError, match="a note is named"):
            make("revise", (note, "text"))
    for value in ((), ("sealed",), ("sealed", "text", "more")):
        with pytest.raises(ValueError):
            make("revise", value)


def test_a_retract_event_names_the_note() -> None:
    added = event("note", "said too soon", 1)
    made = make("retract", added["at"])
    assert list(made) == ["at", "by", "host", "retract"]
    assert made["retract"] == added["at"]
    assert make("retract", journal.SEALED_NOTE)["retract"] == "sealed"
    for note in ("", None, 1, ["sealed"], parse_time(added["at"])):
        with pytest.raises(ValueError, match="a note is named"):
            make("retract", note)


def test_a_reader_that_knows_only_the_first_four_actions_skips_the_newer_ones() -> None:
    """datman before 0.3 looks for these keys and nothing else: it must find none of them in the newer events."""
    known_before = {"note", "tag", "untag", "priority"}
    newer = [make("name", "a better name"), make("revise", (journal.SEALED_NOTE, "said better")), make("retract", "sealed")]
    for made in newer:
        assert not known_before & set(made), made
    assert {action for made in newer for action in set(made) - {"at", "by", "host", "text"}} == set(journal.ACTIONS) - known_before


@pytest.mark.parametrize("action", ["", "delete", "notes", "Note", "at", "by", "host", "rename", "text", "edit"])
def test_unknown_actions_are_refused(action: str) -> None:
    with pytest.raises(ValueError, match="unknown journal action"):
        make(action, "x")


def test_a_given_time_is_written_with_milliseconds_and_offset() -> None:
    at = datetime(2026, 12, 18, 10, 12, 0, 123_999, tzinfo=MST)
    assert make("note", "x", at=at)["at"] == "2026-12-18T10:12:00.123-07:00"
    assert make("note", "x", at=at.replace(microsecond=0))["at"] == "2026-12-18T10:12:00.000-07:00"


def test_events_made_in_a_burst_get_strictly_increasing_times() -> None:
    events = [make("tag", f"tag-{step}") for step in range(500)]
    times = [journal.event_time(made) for made in events]
    assert all(earlier < later for earlier, later in zip(times, times[1:]))
    assert len({made["at"] for made in events}) == len(events)
    assert journal.merge_events(reversed(events)) == events


def test_times_increase_while_the_clock_stands_still(monkeypatch: pytest.MonkeyPatch) -> None:
    clock(monkeypatch, itertools.repeat(datetime(2026, 12, 18, 10, 12, 0, 123_456, tzinfo=MST)))
    assert [make("note", "x")["at"] for _ in range(4)] == [
        "2026-12-18T10:12:00.123-07:00",
        "2026-12-18T10:12:00.124-07:00",
        "2026-12-18T10:12:00.125-07:00",
        "2026-12-18T10:12:00.126-07:00",
    ]


def test_times_increase_when_the_clock_steps_back(monkeypatch: pytest.MonkeyPatch) -> None:
    start = datetime(2026, 12, 18, 10, 12, 0, tzinfo=MST)
    clock(monkeypatch, [start, start - timedelta(hours=1), start - timedelta(seconds=1), start + timedelta(seconds=1)])
    assert [make("note", "x")["at"] for _ in range(4)] == [
        "2026-12-18T10:12:00.000-07:00",
        "2026-12-18T10:12:00.001-07:00",
        "2026-12-18T10:12:00.002-07:00",
        "2026-12-18T10:12:01.000-07:00",
    ]


def test_times_increase_in_the_milliseconds_that_are_written(monkeypatch: pytest.MonkeyPatch) -> None:
    start = datetime(2026, 12, 18, 10, 12, 0, 123_100, tzinfo=MST)
    clock(monkeypatch, (start + timedelta(microseconds=200 * step) for step in range(20)))  # five calls a millisecond
    stamps = [make("note", "x")["at"] for _ in range(20)]
    assert stamps == sorted(set(stamps))
    assert stamps[0] == "2026-12-18T10:12:00.123-07:00"


def test_changes_made_within_one_millisecond_apply_in_the_order_they_were_made(monkeypatch: pytest.MonkeyPatch) -> None:
    start = datetime(2026, 12, 18, 10, 12, 0, 123_100, tzinfo=MST)
    clock(monkeypatch, (start + timedelta(microseconds=200 * step) for step in range(4)))
    events = [make("untag", "good"), make("tag", "good"), make("priority", 2), make("priority", 1)]
    assert journal.merge_events(reversed(events)) == events
    state = journal.fold(record(tags=["good"]), events)
    assert state.tags == ("good",)
    assert state.priority == 1


# --- event_time ---------------------------------------------------------------------------


def test_event_time_is_seconds_since_the_epoch() -> None:
    expected = datetime(2026, 12, 18, 10, 12, 0, 123_000, tzinfo=MST).timestamp()
    assert journal.event_time({"at": "2026-12-18T10:12:00.123-07:00"}) == pytest.approx(expected, abs=1e-6)
    assert journal.event_time({"at": "2026-12-18T17:12:00.123+00:00"}) == pytest.approx(expected, abs=1e-6)
    assert journal.event_time(make("note", "x", at=LATER)) == LATER.timestamp()


@pytest.mark.parametrize(
    "broken",
    [{}, {"at": None}, {"at": ""}, {"at": "garbage"}, {"at": "2026-13-45T00:00:00"}, {"at": 5}, {"at": True}, {"at": []}, {"at": {}}],
)
def test_event_time_is_zero_when_the_time_is_missing_or_unreadable(broken: Event) -> None:
    assert journal.event_time(broken) == 0.0


@pytest.mark.parametrize("at", ["0001-01-01T00:00:00", "1960-06-01T12:00:00", "9999-12-31T23:59:59"])
def test_event_time_survives_times_the_system_cannot_convert(at: str) -> None:
    # Without a UTC offset the operating system is asked for the local time zone of that year,
    # which Windows refuses before 1970 and after 3000.
    assert isinstance(journal.event_time({"at": at}), float)
    journal.merge_events([{"at": at, "note": "x"}])
    journal.fold(record(), [{"at": at, "note": "x"}])
    assert journal.stamp_time(record(), [{"at": "0001-01-01T00:00:00", "note": "x"}]) == SEALED_STAMP


# --- reading and writing ------------------------------------------------------------------


def test_a_folder_without_a_journal_has_no_events(tmp_path: Path) -> None:
    assert journal.read_events(tmp_path) == []
    (tmp_path / JOURNAL_FILE).write_bytes(b"")
    assert journal.read_events(str(tmp_path)) == []


def test_events_come_back_in_the_order_they_were_appended(tmp_path: Path) -> None:
    events = [event("note", "appended first, made last", 3), event("tag", "good", 1), event("priority", 1, 2)]
    for item in events:
        journal.append_event(tmp_path, item)
    assert journal.read_events(tmp_path) == events
    assert (tmp_path / JOURNAL_FILE).read_bytes().count(b"\n") == 3
    assert b"\r" not in (tmp_path / JOURNAL_FILE).read_bytes()


def test_events_round_trip_whatever_text_they_hold(tmp_path: Path) -> None:
    texts = [
        'quotes " and \\ backslashes',
        "two\nlines\r\nand a\ttab",
        "δλ 测试 🔬",
        "line\u2028separator",
        "paragraph\u2029separator",
        "next\x85line",
        "vertical\x0btab, form\x0cfeed",
        "file\x1cgroup\x1drecord\x1eunit\x1fseparators",
        "{\"at\": \"looks like an event\"}",
    ]
    events = [event("note", text, minute) for minute, text in enumerate(texts)]
    events.append(event("tag", "λ\u2028=1550", 60))
    for item in events:
        journal.append_event(tmp_path, item)
    assert journal.read_events(tmp_path) == events
    assert [item["note"] for item in journal.read_events(tmp_path)[:-1]] == texts
    assert (tmp_path / JOURNAL_FILE).read_bytes().count(b"\n") == len(events)  # one line each
    assert [note.text for note in journal.fold(record(), journal.read_events(tmp_path)).notes] == texts


def test_non_ascii_text_is_stored_as_utf8(tmp_path: Path) -> None:
    journal.append_event(tmp_path, event("note", "测试", 1, by="殷"))
    assert "测试".encode() in (tmp_path / JOURNAL_FILE).read_bytes()
    assert "殷".encode() in (tmp_path / JOURNAL_FILE).read_bytes()


def test_lines_that_cannot_be_read_are_skipped(tmp_path: Path) -> None:
    good = [event("note", "first", 1), event("tag", "good", 2), event("priority", 1, 3)]
    lines = [
        json.dumps(good[0]),
        '{"at": "2026-12-18T10:12:00.123-07:00", "by": "Ruiheng Yin", "host": "XIAOX',
        "",
        "   ",
        "not json at all",
        "42",
        '"text"',
        "null",
        "true",
        "[1, 2]",
        '[{"note": "inside a list"}]',
        json.dumps(good[1]),
        '{"note": "half a li',
        '"note": "the other half"}',
        json.dumps(good[2]),
    ]
    (tmp_path / JOURNAL_FILE).write_bytes("\n".join(lines).encode() + b"\n")
    assert journal.read_events(tmp_path) == good


def test_a_line_torn_inside_a_character_is_skipped(tmp_path: Path) -> None:
    first, second = event("note", "测试 before", 1), event("note", "after", 3)
    torn = json.dumps(event("note", "测试", 2), ensure_ascii=False).encode()
    cut = torn.index("测".encode()) + 1  # the write stopped inside a multi-byte character
    (tmp_path / JOURNAL_FILE).write_bytes(json.dumps(first, ensure_ascii=False).encode() + b"\n" + torn[:cut])
    assert journal.read_events(tmp_path) == [first]
    journal.append_event(tmp_path, second)
    assert journal.read_events(tmp_path) == [first, second]
    assert [note.text for note in journal.fold(record(), journal.read_events(tmp_path)).notes] == ["测试 before", "after"]


def test_lines_that_only_a_lenient_parser_accepts_are_skipped(tmp_path: Path) -> None:
    good = event("note", "kept", 1)
    lines = [
        '{"at": NaN, "note": "not a number"}',
        '{"at": "2026-12-18T10:12:00.123-07:00", "priority": Infinity}',
        '{"at": "2026-12-18T10:12:00.123-07:00", "note": "half an emoji \\ud83d"}',
        json.dumps(good),
    ]
    (tmp_path / JOURNAL_FILE).write_bytes("\n".join(lines).encode() + b"\n")
    assert journal.read_events(tmp_path) == [good]
    assert journal.reconcile([entry_folder(tmp_path / "copy"), tmp_path], record()) is True
    assert journal.read_events(tmp_path / "copy") == [good]


def test_a_journal_with_windows_line_ends_still_reads(tmp_path: Path) -> None:
    events = [event("note", "edited in a text editor", 1), event("tag", "good", 2)]
    (tmp_path / JOURNAL_FILE).write_bytes(b"".join(json.dumps(item).encode() + b"\r\n" for item in events))
    assert journal.read_events(tmp_path) == events


def test_write_events_replaces_the_journal_in_one_step(tmp_path: Path) -> None:
    old, new = event("note", "old", 1), [event("note", "δ first", 2), event("tag", "good", 3)]
    journal.append_event(tmp_path, old)
    journal.write_events(tmp_path, new)
    assert journal.read_events(tmp_path) == new
    assert os.listdir(tmp_path) == [JOURNAL_FILE]
    assert (tmp_path / JOURNAL_FILE).read_bytes().endswith(b"}\n")
    assert b"\r" not in (tmp_path / JOURNAL_FILE).read_bytes()
    journal.append_event(tmp_path, old)
    assert journal.read_events(tmp_path) == [*new, old]


def test_written_and_appended_journals_are_the_same_bytes(tmp_path: Path) -> None:
    events = [event("note", "δ one\ntwo", 1), event("untag", "manual", 2), event("priority", -1, 3)]
    written, appended = tmp_path / "written", tmp_path / "appended"
    written.mkdir()
    appended.mkdir()
    journal.write_events(written, iter(events))
    for item in events:
        journal.append_event(appended, item)
    assert (written / JOURNAL_FILE).read_bytes() == (appended / JOURNAL_FILE).read_bytes()


# --- merge_events -------------------------------------------------------------------------


def test_merge_puts_events_in_time_order() -> None:
    a, b, c = event("note", "a", 1), event("note", "b", 2), event("note", "c", 3)
    assert journal.merge_events([c, a], [b]) == [a, b, c]
    assert journal.merge_events([c, b, a]) == [a, b, c]


def test_merge_compares_instants_not_text() -> None:
    utc = make("note", "written in Greenwich", at=datetime(2026, 12, 18, 17, 0, 0, 500_000, tzinfo=timezone.utc))
    earlier, later = event("note", "a", 0), event("note", "c", 1)  # 10:00 and 10:01 at UTC-7, either side of it
    assert utc["at"] > later["at"]
    assert journal.merge_events([utc, later, earlier]) == [earlier, utc, later]


def test_merge_drops_exact_duplicates_only() -> None:
    a = event("note", "same", 1)
    reordered = dict(reversed(list(a.items())))
    other_author, other_text, other_action = {**a, "by": "Someone Else"}, {**a, "note": "different"}, {**a, "tag": "x"}
    merged = journal.merge_events([a, a], [reordered, other_author], [other_text, a, other_action])
    assert len(merged) == 4
    assert all(item in merged for item in (a, other_author, other_text, other_action))


def test_merge_is_the_same_whatever_the_order_of_its_arguments() -> None:
    shared = event("note", "in every copy", 1)
    tie = [event("tag", "x", 2), event("untag", "x", 2), event("priority", 1, 2), event("priority", 2, 2)]
    journals: list[list[Event]] = [
        [shared, tie[0], event("note", "only here", 5), {"note": "no time"}],
        [tie[3], shared, tie[1], {"at": "garbage", "tag": "undated"}],
        [tie[2], event("note", "early", 0), shared, {}],
    ]
    expected = journal.merge_events(*journals)
    assert len(expected) == 10
    for shuffled in itertools.permutations(journals):
        assert journal.merge_events(*shuffled) == expected
        assert journal.merge_events(*(reversed(one) for one in shuffled)) == expected
    assert journal.merge_events(*journals, *journals) == expected
    assert journal.merge_events(expected) == expected
    assert journal.merge_events(reversed(expected)) == expected


def test_merge_puts_events_without_a_readable_time_first() -> None:
    dated = event("note", "dated", 1)
    undated: list[Event] = [{"note": "no time"}, {"at": "garbage", "tag": "x"}, {"at": None, "priority": 1}]
    merged = journal.merge_events([dated, *undated])
    assert merged[-1] == dated
    assert sorted(map(json.dumps, merged[:-1])) == sorted(map(json.dumps, undated))


def test_merge_returns_copies_and_accepts_any_iterables() -> None:
    a = event("note", "a", 1)
    merged = journal.merge_events(iter([a]), (a,), [])
    assert merged == [a]
    assert merged[0] is not a
    assert journal.merge_events() == []
    assert journal.merge_events([], ()) == []


# --- fold ---------------------------------------------------------------------------------


def test_fold_without_events_is_the_sealed_record() -> None:
    state = journal.fold(record(tags=["manual", "b", "a"], priority=2, notes="tuned by hand"))
    assert state.tags == ("a", "b", "manual")
    assert state.priority == 2
    assert state.notes == (journal.Note(parse_time(CREATED), "Ruiheng Yin", "tuned by hand", "sealed", None),)
    assert state.name == ""  # this record carries none
    assert journal.fold(record(name="test device")).name == "test device"


def test_fold_of_a_record_with_nothing_in_it() -> None:
    assert journal.fold({"created": CREATED}) == journal.State((), (), 0, "")
    assert journal.fold(record(tags=None, priority=None, notes=None)) == journal.State((), (), 0)
    assert journal.fold(record(tags=[], notes=""), []) == journal.State((), (), 0)


def test_tags_are_added_and_removed_in_time_order() -> None:
    events = [
        event("tag", "good", 1),
        event("untag", "manual", 2),
        event("tag", "todo", 3),
        event("untag", "todo", 4),
        event("untag", "never there", 5),
        event("tag", "a first", 6),
    ]
    assert journal.fold(record(), events).tags == ("a first", "good")
    assert journal.fold(record(), reversed(events)).tags == ("a first", "good")  # the order in the file is irrelevant


def test_a_tag_that_is_removed_and_added_again_is_there() -> None:
    again = [event("tag", "x", 1), event("untag", "x", 2), event("tag", "x", 3)]
    assert journal.fold(record(tags=[]), again).tags == ("x",)
    assert journal.fold(record(tags=[]), again[:2]).tags == ()
    assert journal.fold(record(tags=["x"]), [event("untag", "x", 3), event("tag", "x", 1)]).tags == ()


def test_adding_a_tag_twice_is_adding_it_once() -> None:
    events = [event("tag", "good", 1), event("tag", "good", 2), event("tag", "manual", 3)]
    assert journal.fold(record(), events).tags == ("good", "manual")


def test_notes_accumulate_after_the_sealed_note() -> None:
    second, first = event("note", "second\nwith two lines", 2, by="Someone Else"), event("note", "first", 1)
    state = journal.fold(record(notes="sealed note"), [second, first])
    assert [note.text for note in state.notes] == ["sealed note", "first", "second\nwith two lines"]
    assert [note.by for note in state.notes] == ["Ruiheng Yin", "Ruiheng Yin", "Someone Else"]
    assert [note.at for note in state.notes] == [parse_time(CREATED), parse_time(first["at"]), parse_time(second["at"])]
    assert [note.text for note in journal.fold(record(), [second, first]).notes] == ["first", "second\nwith two lines"]


def test_an_event_seen_twice_counts_once() -> None:
    note = event("note", "once", 1)
    assert len(journal.fold(record(), [note, dict(note), note]).notes) == 1


def test_the_last_priority_wins() -> None:
    events = [event("priority", 1, 1), event("priority", -1, 3), event("priority", 2, 2)]
    assert journal.fold(record(priority=5), events).priority == -1
    assert journal.fold(record(priority=5), events[:1]).priority == 1
    assert journal.fold(record(priority=5)).priority == 5
    assert journal.fold(record(priority=5), [event("priority", 0, 1)]).priority == 0


def test_the_actions_do_not_disturb_each_other() -> None:
    events = [event("priority", 1, 1), event("tag", "good", 2), event("note", "fine", 3), event("untag", "manual", 4)]
    events += [event("name", "a better name", 5), event("revise", (events[2]["at"], "fine indeed"), 6)]
    state = journal.fold(record(notes="as sealed", name="test device"), events)
    assert state == journal.State(
        ("good",),
        (
            journal.Note(parse_time(CREATED), "Ruiheng Yin", "as sealed", "sealed"),
            journal.Note(parse_time(events[2]["at"]), "Ruiheng Yin", "fine indeed", events[2]["at"], parse_time(events[5]["at"])),
        ),
        1,
        "a better name",
    )


def test_the_last_name_wins() -> None:
    events = [event("name", "second try", 1), event("name", "the good one", 3), event("name", "third try", 2)]
    assert journal.fold(record(name="test device"), events).name == "the good one"
    assert journal.fold(record(name="test device"), reversed(events)).name == "the good one"  # the order in the file is irrelevant
    assert journal.fold(record(name="test device"), events[:1]).name == "second try"
    assert journal.fold(record(name="test device"), [event("tag", "good", 1)]).name == "test device"
    back = [*events, event("name", "test device", 4)]
    assert journal.fold(record(name="test device"), back).name == "test device"  # renamed back: an event like any other
    assert journal.fold(record(), events).name == "the good one"  # a record without a name can be given one


def test_a_revised_note_keeps_its_place_and_says_when_it_was_edited() -> None:
    first, second = event("note", "first wording", 1, by="Someone Else"), event("note", "left alone", 2)
    revisions = [event("revise", (first["at"], "third wording"), 5), event("revise", (first["at"], "second wording"), 3)]
    state = journal.fold(record(notes="as sealed"), [second, *revisions, first])
    assert [note.text for note in state.notes] == ["as sealed", "third wording", "left alone"]  # the latest revision wins
    assert state.notes[1] == journal.Note(
        parse_time(first["at"]), "Someone Else", "third wording", first["at"], parse_time(revisions[0]["at"])
    )
    assert [note.edited for note in state.notes] == [None, parse_time(revisions[0]["at"]), None]
    assert [note.id for note in state.notes] == ["sealed", first["at"], second["at"]]


def test_the_sealed_note_is_revised_and_retracted_by_its_own_name() -> None:
    revise, retract = event("revise", ("sealed", "said better"), 1), event("retract", "sealed", 2)
    (revised,) = journal.fold(record(notes="as sealed"), [revise]).notes
    assert revised == journal.Note(parse_time(CREATED), "Ruiheng Yin", "said better", "sealed", parse_time(revise["at"]))
    assert journal.fold(record(notes="as sealed"), [revise, retract]).notes == ()
    assert journal.fold(record(notes="as sealed"), [retract]).notes == ()
    assert journal.fold(record(notes=""), [revise, retract]).notes == ()  # sealed without a note: there is none to name


def test_a_revision_whose_clock_ran_behind_still_finds_its_note() -> None:
    added = event("note", "written on a computer whose clock is right", 30)
    revise = event("revise", (added["at"], "revised on one whose clock is half an hour slow"), 5)
    assert journal.event_time(revise) < journal.event_time(added)
    for events in ([added, revise], [revise, added]):
        (note,) = journal.fold(record(), events).notes
        assert note.text == "revised on one whose clock is half an hour slow"
        assert (note.at, note.edited) == (parse_time(added["at"]), parse_time(revise["at"]))
    retract = event("retract", added["at"], 6)
    assert journal.fold(record(), [retract, added]).notes == ()  # and so does a retraction


def test_a_retracted_note_is_gone_and_a_later_revision_brings_it_back() -> None:
    kept, dropped = event("note", "kept", 1), event("note", "dropped", 2)
    retract = event("retract", dropped["at"], 3)
    assert [note.text for note in journal.fold(record(notes="as sealed"), [kept, dropped, retract]).notes] == ["as sealed", "kept"]
    assert len(journal.fold(record(), [kept, dropped, retract, dict(retract), event("retract", dropped["at"], 4)]).notes) == 1

    revise = event("revise", (dropped["at"], "said again, and better"), 5)
    restored = journal.fold(record(), [kept, dropped, retract, revise]).notes
    assert [note.text for note in restored] == ["kept", "said again, and better"]  # back in its old place
    assert restored[1].edited == parse_time(revise["at"])

    earlier = event("revise", (dropped["at"], "revised before it was dropped"), 2.5)
    assert [note.text for note in journal.fold(record(), [kept, dropped, retract, earlier]).notes] == ["kept"]  # time order decides
    again = event("retract", dropped["at"], 6)
    assert [note.text for note in journal.fold(record(), [kept, dropped, retract, revise, again]).notes] == ["kept"]


def test_a_revision_or_retraction_of_a_note_that_is_not_there_changes_nothing() -> None:
    added = event("note", "the only note", 1)
    expected = journal.fold(record(notes="as sealed"), [added])
    strays = [
        event("revise", ("2020-01-01T00:00:00.000+00:00", "of a note that never came"), 2),
        event("retract", "2020-01-01T00:00:00.000+00:00", 3),
        event("revise", (added["at"] + "'", "of a twin that is not there"), 4),
        event("retract", added["at"].replace("-07:00", "-06:00"), 5),  # the name is the text of "at", not the instant
        event("retract", "SEALED", 6),
    ]
    assert journal.fold(record(notes="as sealed"), [added, *strays]) == expected
    assert journal.fold(record(notes="as sealed"), strays) == journal.fold(record(notes="as sealed"))


def test_two_notes_of_the_same_moment_are_told_apart() -> None:
    first, second = event("note", "from the lab", 1, by="Ada"), event("note", "from the laptop", 1, by="Grace")
    assert first["at"] == second["at"]
    state = journal.fold(record(), [second, first])
    assert [note.text for note in state.notes] == ["from the lab", "from the laptop"]  # ties: the order of `merge_events`
    assert [note.id for note in state.notes] == [first["at"], first["at"] + "'"]
    assert journal.fold(record(), [first, second]) == state

    revise, retract = event("revise", (state.notes[1].id, "from the laptop, revised"), 2), event("retract", state.notes[0].id, 3)
    assert [note.text for note in journal.fold(record(), [first, second, revise]).notes] == ["from the lab", "from the laptop, revised"]
    assert [note.text for note in journal.fold(record(), [first, second, revise, retract]).notes] == ["from the laptop, revised"]
    third = event("note", "and a third", 1, by="Hedy")
    assert len({note.id for note in journal.fold(record(), [first, second, third]).notes}) == 3


def test_names_and_notes_are_changed_in_time_order_whatever_the_order_in_the_file() -> None:
    note = event("note", "first wording", 1)
    events = [
        note,
        event("name", "second name", 2),
        event("revise", (note["at"], "second wording"), 3),
        event("retract", "sealed", 4),
        event("name", "third name", 5),
        event("revise", ("sealed", "the sealed note, back and revised"), 6),
        event("revise", (note["at"], "third wording"), 7),
    ]
    expected = journal.fold(record(notes="as sealed", name="first name"), events)
    assert (expected.name, [note.text for note in expected.notes]) == (
        "third name",
        ["the sealed note, back and revised", "third wording"],
    )
    for shuffled in itertools.islice(itertools.permutations(events), 0, None, 97):
        assert journal.fold(record(notes="as sealed", name="first name"), shuffled) == expected


GARBAGE: list[Event] = [
    {},
    {"at": "2026-12-18T10:00:00.000-07:00", "by": "x", "host": "h"},
    {"at": "2026-12-18T10:00:00.000-07:00", "by": "x", "host": "h", "delete": "everything"},
    {"at": "2026-12-18T10:00:00.000-07:00", "rename": "other", "colour": "red"},
    {"at": "2026-12-18T10:00:00.000-07:00", "note": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "note": None},
    {"at": "2026-12-18T10:00:00.000-07:00", "note": ["a", "list"]},
    {"at": "2026-12-18T10:00:00.000-07:00", "tag": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "tag": ["bad"]},
    {"at": "2026-12-18T10:00:00.000-07:00", "untag": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "untag": ["manual"]},
    {"at": "2026-12-18T10:00:00.000-07:00", "untag": {"manual": True}},
    {"at": "2026-12-18T10:00:00.000-07:00", "priority": True},
    {"at": "2026-12-18T10:00:00.000-07:00", "priority": "9"},
    {"at": "2026-12-18T10:00:00.000-07:00", "priority": 9.5},
    {"at": "2026-12-18T10:00:00.000-07:00", "priority": None},
    {"at": "2026-12-18T10:00:00.000-07:00", "priority": [9]},
    {"at": "garbage", "frobnicate": 1},
    {"at": None, "by": None, "host": None},
    {"at": 12345, "Note": "wrong case"},
    {"at": "0001-01-01T00:00:00", "colour": "red"},
    {"at": "2026-12-18T10:00:00.000-07:00", "name": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "name": ["another name"]},
    {"at": "2026-12-18T10:00:00.000-07:00", "name": ""},
    {"at": "2026-12-18T10:00:00.000-07:00", "name": " \n "},
    {"at": "2026-12-18T10:00:00.000-07:00", "revise": "sealed"},
    {"at": "2026-12-18T10:00:00.000-07:00", "revise": "sealed", "text": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "revise": "sealed", "text": None},
    {"at": "2026-12-18T10:00:00.000-07:00", "revise": 5, "text": "of no note"},
    {"at": "2026-12-18T10:00:00.000-07:00", "revise": "no such note", "text": "of no note"},
    {"at": "2026-12-18T10:00:00.000-07:00", "text": "of no note"},
    {"at": "2026-12-18T10:00:00.000-07:00", "retract": 5},
    {"at": "2026-12-18T10:00:00.000-07:00", "retract": ["sealed"]},
    {"at": "2026-12-18T10:00:00.000-07:00", "retract": "no such note"},
]


def test_garbage_events_are_ignored() -> None:
    good = [event("tag", "good", 1), event("note", "kept", 2), event("priority", 1, 3)]
    expected = journal.fold(record(notes="sealed"), good)
    assert journal.fold(record(notes="sealed"), [*GARBAGE, *good, *GARBAGE]) == expected
    assert journal.fold(record(notes="sealed"), GARBAGE) == journal.fold(record(notes="sealed"))
    assert expected.tags == ("good", "manual")


def test_garbage_in_the_file_does_not_change_the_state(tmp_path: Path) -> None:
    good = [event("tag", "good", 1), event("note", "kept", 2), event("priority", 1, 3)]
    lines = [json.dumps(item) for item in (*GARBAGE, *good)] + ["torn {", '{"priority": NaN}', "[]"]
    (tmp_path / JOURNAL_FILE).write_bytes("\n".join(lines).encode())
    assert journal.fold(record(), journal.read_events(tmp_path)) == journal.fold(record(), good)
    assert journal.stamp_time(record(), journal.read_events(tmp_path)) == journal.stamp_time(record(), good)


def test_an_event_without_a_readable_time_still_counts_and_comes_first() -> None:
    events: list[Event] = [
        event("untag", "early", 1),
        {"tag": "early"},
        {"at": "garbage", "by": "Someone", "note": "undated"},
        {"at": "0001-01-01T00:00:00", "priority": 4},
        event("priority", 1, 2),
    ]
    state = journal.fold(record(tags=[]), events)
    assert state.tags == ()
    assert state.priority == 1
    assert state.notes == (journal.Note(parse_time(CREATED), "Someone", "undated", "garbage"),)  # named by what stands for its time


def test_fold_leaves_its_arguments_alone_and_returns_something_fixed() -> None:
    sealed, events = record(tags=["manual"], notes="sealed"), [event("tag", "good", 1), event("untag", "manual", 2)]
    before = (json.dumps(sealed), json.dumps(events))
    state = journal.fold(sealed, events)
    assert (json.dumps(sealed), json.dumps(events)) == before
    assert isinstance(state.tags, tuple) and isinstance(state.notes, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        state.priority = 3  # type: ignore[misc]


# --- stamps -------------------------------------------------------------------------------


def test_stamp_time_is_the_second_of_sealing_when_nothing_happened_since() -> None:
    assert journal.stamp_time(record()) == SEALED_STAMP
    assert type(journal.stamp_time(record())) is int
    assert journal.stamp_time(record(sealed="2026-12-17T05:00:31+00:00")) == SEALED_STAMP  # the same instant
    assert journal.stamp_time(record(), []) == SEALED_STAMP


def test_stamp_time_is_the_whole_second_of_the_newest_event() -> None:
    newest = make("note", "x", at=datetime(2026, 12, 18, 10, 12, 0, 999_000, tzinfo=MST))
    older = make("tag", "y", at=datetime(2026, 12, 17, 8, 0, tzinfo=MST))
    expected = int(datetime(2026, 12, 18, 10, 12, 0, tzinfo=MST).timestamp())
    assert journal.stamp_time(record(), [older, newest]) == expected
    assert journal.stamp_time(record(), [newest, older]) == expected
    assert journal.stamp_time(record(), iter([newest])) == expected


def test_old_or_unreadable_events_do_not_move_the_stamp() -> None:
    before_sealing = make("note", "x", at=datetime(2026, 12, 16, 22, 0, 30, tzinfo=MST))
    assert journal.stamp_time(record(), [before_sealing, {}, {"at": "garbage"}, {"at": None}]) == SEALED_STAMP


def test_stamp_sets_the_folder_time_to_the_latest_change(tmp_path: Path) -> None:
    folder = entry_folder(tmp_path / "entry")
    journal.stamp(folder)
    assert folder_time(folder) == SEALED_NS
    first, newest = event("tag", "good", 1), event("note", "later", 5)
    journal.append_event(folder, first)
    journal.append_event(folder, newest)
    assert folder_time(folder) != stamp_of(first, newest)  # writing into the folder moved its time
    journal.stamp(str(folder))
    assert folder_time(folder) == stamp_of(first, newest) > SEALED_NS
    assert folder_time(folder) // 10**9 == journal.stamp_time(record(), [first, newest])  # seconds: the newest event


def test_stamp_uses_the_record_and_events_it_is_given(tmp_path: Path) -> None:
    newest = event("note", "x", 5)
    journal.stamp(tmp_path, record(), [newest])  # nothing has to be read: the folder is empty
    assert folder_time(tmp_path) == stamp_of(newest)
    journal.stamp(tmp_path, record(), [])
    assert folder_time(tmp_path) == SEALED_NS
    assert os.listdir(tmp_path) == []


def test_the_stamp_of_an_entry_without_journal_is_its_sealing_second() -> None:
    assert journal.stamp_ns(record()) == journal.stamp_ns(record(), []) == SEALED_NS


def test_the_stamp_tells_journals_apart_even_when_their_newest_event_is_the_same() -> None:
    older, newest = event("note", "written offline, synced late", 1), event("tag", "good", 5)
    alone, both = stamp_of(newest), stamp_of(older, newest)
    assert alone // 10**9 == both // 10**9  # the same second: only the checksum can tell them apart
    assert alone != both


def test_the_stamp_changes_with_an_event_in_the_same_second() -> None:
    first, second = event("tag", "a", 1), event("tag", "b", 1 + 0.5 / 60)
    assert stamp_of(first) // 10**9 == stamp_of(first, second) // 10**9
    assert len({SEALED_NS, stamp_of(first), stamp_of(second), stamp_of(first, second)}) == 4


def test_the_stamp_depends_on_the_events_only_not_on_their_order_or_repetition() -> None:
    a, b = event("note", "a", 1), event("tag", "b", 2)
    assert stamp_of(a, b) == stamp_of(b, a) == stamp_of(a, b, a)
    assert stamp_of(a, b) % 1000 == 0 and 0 < stamp_of(a, b) // 1000 % 10**6  # whole microseconds, never zero


def test_stamp_is_a_hint_that_may_fail_quietly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = entry_folder(tmp_path / "entry")

    def refuse(*_arguments: Any, **_options: Any) -> None:
        raise PermissionError("this file system keeps no directory times")

    monkeypatch.setattr(os, "utime", refuse)
    journal.stamp(folder)


# --- reconcile ----------------------------------------------------------------------------


def test_reconcile_gives_every_copy_the_union(tmp_path: Path) -> None:
    a, b, c, d = (event("note", text, minute) for minute, text in enumerate("abcd"))
    folders = copies(tmp_path, [a, c], [b], [], [d, a])
    assert journal.reconcile(folders) is True
    for folder in folders:
        assert journal.read_events(folder) == [a, b, c, d]
    assert len({(folder / JOURNAL_FILE).read_bytes() for folder in folders}) == 1


def test_reconciled_copies_carry_the_same_folder_time(tmp_path: Path) -> None:
    first, newest = event("tag", "good", 1), event("note", "newest", 9)
    folders = copies(tmp_path, [first], [newest], [])
    assert all(folder_time(folder) != stamp_of(first, newest) for folder in folders)
    journal.reconcile(folders)
    assert {folder_time(folder) for folder in folders} == {stamp_of(first, newest)}


def test_reconcile_changes_nothing_when_the_copies_agree(tmp_path: Path) -> None:
    events = [event("note", "a", 1), event("tag", "good", 2)]
    folders = copies(tmp_path, events, events, events)
    before = [((folder / JOURNAL_FILE).read_bytes(), os.stat(folder / JOURNAL_FILE).st_mtime_ns) for folder in folders]
    assert journal.reconcile(folders) is False
    after = [((folder / JOURNAL_FILE).read_bytes(), os.stat(folder / JOURNAL_FILE).st_mtime_ns) for folder in folders]
    assert after == before
    assert [sorted(os.listdir(folder)) for folder in folders] == [[ENTRY_FILE, JOURNAL_FILE]] * 3
    assert {folder_time(folder) for folder in folders} == {stamp_of(*events)}  # stamped all the same


def test_reconcile_without_any_event_creates_no_journal(tmp_path: Path) -> None:
    folders = copies(tmp_path, [], [])
    assert journal.reconcile(folders) is False
    for folder in folders:
        assert os.listdir(folder) == [ENTRY_FILE]
        assert folder_time(folder) == SEALED_NS


def test_reconcile_leaves_an_empty_journal_file_alone_when_there_are_no_events(tmp_path: Path) -> None:
    folders = copies(tmp_path, [], [])
    (folders[0] / JOURNAL_FILE).write_bytes(b"")
    assert journal.reconcile(folders) is False
    assert not (folders[1] / JOURNAL_FILE).exists()


def test_reconcile_is_settled_after_one_pass(tmp_path: Path) -> None:
    folders = copies(tmp_path, [event("note", "c", 3), event("note", "a", 1)], [event("tag", "b", 2)], [])
    assert journal.reconcile(folders) is True
    assert journal.reconcile(folders) is False
    assert journal.reconcile(list(reversed(folders))) is False
    assert journal.reconcile([str(folder) for folder in folders]) is False


def test_reconcile_reports_a_change_even_if_only_one_copy_was_behind(tmp_path: Path) -> None:
    events = [event("note", "a", 1), event("tag", "good", 2)]
    folders = copies(tmp_path, events, events, events[:1])
    untouched = os.stat(folders[0] / JOURNAL_FILE).st_mtime_ns
    assert journal.reconcile(folders) is True
    assert journal.read_events(folders[2]) == events
    assert os.stat(folders[0] / JOURNAL_FILE).st_mtime_ns == untouched  # complete copies are not rewritten


def test_reconcile_puts_a_journal_in_time_order(tmp_path: Path) -> None:
    late, early = event("note", "late", 5), event("note", "early", 1)
    (folder,) = copies(tmp_path, [late, early, late])
    assert journal.reconcile([folder]) is True
    assert journal.read_events(folder) == [early, late]
    assert journal.reconcile([folder]) is False
    assert folder_time(folder) == stamp_of(early, late)


def test_reconcile_with_no_folders_does_nothing() -> None:
    assert journal.reconcile([]) is False


def test_reconcile_gets_past_torn_lines(tmp_path: Path) -> None:
    a, b = event("note", "a 测试", 1), event("note", "b", 2)
    folders = copies(tmp_path, [a], [b])
    with open(folders[0] / JOURNAL_FILE, "ab") as file:
        file.write('{"at": "2026-12-18T10:12:00.123-07:00", "note": "测'.encode()[:-1])
    assert journal.reconcile(folders) is True
    for folder in folders:
        assert journal.read_events(folder) == [a, b]
        assert (folder / JOURNAL_FILE).read_bytes().count(b"\n") == 2  # only whole lines are written back


def test_reconcile_takes_the_record_it_is_given(tmp_path: Path) -> None:
    folders = [tmp_path / "one", tmp_path / "two"]  # no entry.json in either
    for folder in folders:
        folder.mkdir()
    only = event("note", "x", 1)
    journal.append_event(folders[0], only)
    assert journal.reconcile(folders, record()) is True
    assert journal.read_events(folders[1]) == [only]
    assert {folder_time(folder) for folder in folders} == {stamp_of(only)}


def test_two_copies_annotated_apart_end_up_in_the_same_state(tmp_path: Path) -> None:
    local, remote = copies(tmp_path, [], [])
    journal.append_event(local, event("tag", "good", 1))
    journal.append_event(local, event("note", "written while offline", 2))
    journal.append_event(remote, event("priority", 1, 3, by="Someone Else"))
    journal.append_event(remote, event("untag", "manual", 4, by="Someone Else"))
    assert journal.reconcile([local, remote]) is True
    here, there = (journal.fold(record(), journal.read_events(folder)) for folder in (local, remote))
    assert here == there
    assert here.tags == ("good",)
    assert here.priority == 1
    assert [note.text for note in here.notes] == ["written while offline"]
    assert folder_time(local) == folder_time(remote)


def test_two_copies_renamed_and_revised_apart_end_up_in_the_same_state(tmp_path: Path) -> None:
    added = event("note", "first wording", 0)
    local, remote = copies(tmp_path, [added], [added])
    journal.append_event(local, event("name", "named on the laptop", 1))
    journal.append_event(local, event("revise", (added["at"], "second wording"), 3))
    journal.append_event(remote, event("retract", added["at"], 2, by="Someone Else"))
    journal.append_event(remote, event("name", "named in the lab", 4, by="Someone Else"))
    assert journal.reconcile([local, remote]) is True
    here, there = (journal.fold(record(name="as sealed"), journal.read_events(folder)) for folder in (local, remote))
    assert here == there
    assert here.name == "named in the lab"  # the later of the two
    assert [note.text for note in here.notes] == ["second wording"]  # revised after it was retracted: it is back
    assert folder_time(local) == folder_time(remote) == stamp_of(*journal.read_events(local))


def test_several_events_are_appended_in_one_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second, third = (event("tag", name, minute) for minute, name in enumerate("abc"))
    journal.append_event(tmp_path, first)
    writes: list[str] = []
    append_line = journal.append_line
    monkeypatch.setattr(journal, "append_line", lambda path, line: writes.append(line) or append_line(path, line))
    journal.append_event(tmp_path, second, third)
    assert len(writes) == 1 and journal.read_events(tmp_path) == [first, second, third]
    assert (tmp_path / JOURNAL_FILE).read_bytes().count(b"\n") == 3
