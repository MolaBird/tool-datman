"""The journal of an entry: what was changed about it after sealing.

The data, the metadata and the origin of an entry are sealed. Its name, tags, notes and priority are
judgements, and they can be changed at any time. `journal.jsonl` records each change as one JSON
object per line and is only ever appended to. Each event carries exactly one action:

    {"at": "2026-12-18T10:12:00.123-07:00", "by": "Ruiheng Yin", "host": "XIAOXIN", "note": "text"}
    {"at": ..., "by": ..., "host": ..., "tag": "good"}
    {"at": ..., "by": ..., "host": ..., "untag": "todo"}
    {"at": ..., "by": ..., "host": ..., "priority": 1}
    {"at": ..., "by": ..., "host": ..., "name": "a better name"}
    {"at": ..., "by": ..., "host": ..., "revise": NOTE, "text": "the note as it reads now"}
    {"at": ..., "by": ..., "host": ..., "retract": NOTE}

NOTE names a note: the "at" of the event that added it, or "sealed" for the note the entry was sealed
with. A revised note that had been retracted is back; a revision that leaves the text as it is does
nothing else.

The state of an entry is its sealed record with the events applied in time order, so two copies of
an entry are reconciled by taking the union of their events: nothing is ever overwritten or lost.
A reader that does not know an action skips the event: datman before 0.3 shows the sealed name and
the notes as they were first written.
"""

from __future__ import annotations

import json
import os
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from ._util import (
    ENTRY_FILE,
    JOURNAL_FILE,
    append_line,
    canonical_json,
    clean_name,
    clean_priority,
    clean_tags,
    iso,
    now,
    parse_time,
    read_json,
    write_atomic,
)

ACTIONS = ("note", "tag", "untag", "priority", "name", "revise", "retract")
SEALED_NOTE = "sealed"  # names the note an entry was sealed with

Event = dict[str, Any]

_last_issued: datetime | None = None

# What reading an event's time can raise. OverflowError and OSError: a time without UTC offset that the
# system cannot place in its local time zone (Windows refuses years before 1970).
_UNREADABLE_TIME = (KeyError, TypeError, ValueError, OverflowError, OSError)


class Note(NamedTuple):
    at: datetime
    by: str
    text: str
    id: str = ""  # what `revise` and `retract` name it by
    edited: datetime | None = None  # when the text was last revised


@dataclass(frozen=True)
class State:
    """What the sealed record and the journal add up to."""

    tags: tuple[str, ...]
    notes: tuple[Note, ...]
    priority: int
    name: str = ""
    removed: tuple[Note, ...] = ()  # the notes that were taken away, as they last read


def make_event(action: str, value: Any, *, by: str, host: str, at: datetime | None = None) -> Event:
    """Build one validated journal event. Events made by one process get strictly increasing times.

    The value of "revise" is the pair (note, text).
    """
    global _last_issued
    extra: dict[str, Any] = {}
    if action == "note":
        value = str(value).strip()
        if not value:
            raise ValueError("a note cannot be empty")
    elif action in ("tag", "untag"):
        tags = clean_tags(value)
        if len(tags) != 1:
            raise ValueError(f"expected exactly one tag, got {value!r}")
        value = tags[0]
    elif action == "priority":
        value = clean_priority(value)
    elif action == "name":
        value = clean_name(value)
    elif action == "revise":
        if not isinstance(value, (tuple, list)) or len(value) != 2:
            raise ValueError(f"revising a note takes the pair (note, text), got {value!r}")
        note, text = _note_name(value[0]), str(value[1]).strip()
        if not text:
            raise ValueError("a note cannot be empty: remove it instead")
        extra, value = {"text": text}, note
    elif action == "retract":
        value = _note_name(value)
    else:
        raise ValueError(f"unknown journal action {action!r}; expected one of {ACTIONS}")
    if at is None:
        at = now()
        at = at.replace(microsecond=at.microsecond // 1000 * 1000)  # compare at the precision that is written
        if _last_issued is not None and at <= _last_issued:
            at = _last_issued + timedelta(milliseconds=1)
        _last_issued = at
    return {"at": iso(at, "milliseconds"), "by": by, "host": host, action: value, **extra}


def _note_name(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"a note is named by the time it was added or by {SEALED_NOTE!r}, got {value!r}")
    return value


def event_time(event: Mapping[str, Any]) -> float:
    """Seconds since the epoch of an event; 0 when its time is missing or unreadable."""
    try:
        return parse_time(event["at"]).timestamp()
    except _UNREADABLE_TIME:
        return 0.0


def read_events(folder: str | os.PathLike[str]) -> list[Event]:
    """Events stored in an entry folder, in file order. Lines that cannot be read are skipped."""
    path = Path(folder) / JOURNAL_FILE
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    events: list[Event] = []
    # Lines end in "\n" and nothing else (a note may hold U+2028, which str.splitlines would break at),
    # and each is decoded on its own, so that one torn inside a character does not spoil the rest.
    for line in data.split(b"\n"):
        try:
            event = json.loads(line)
            canonical_json(event)  # NaN or half a surrogate pair could be neither merged nor written back
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def merge_events(*journals: Iterable[Mapping[str, Any]]) -> list[Event]:
    """Union of several journals without duplicates, in time order (ties broken deterministically)."""
    unique: dict[bytes, Event] = {}
    for journal in journals:
        for event in journal:
            unique.setdefault(canonical_json(event), dict(event))
    return [unique[key] for key in sorted(unique, key=lambda key: (event_time(unique[key]), key))]


def append_event(folder: str | os.PathLike[str], *events: Mapping[str, Any]) -> None:
    """Append events to the journal of an entry folder, all in one write."""
    append_line(Path(folder) / JOURNAL_FILE, "\n".join(json.dumps(event, ensure_ascii=False) for event in events))


def write_events(folder: str | os.PathLike[str], events: Iterable[Mapping[str, Any]]) -> None:
    """Replace the journal file with `events` (used to store a merged journal; never to drop events)."""
    text = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    write_atomic(Path(folder) / JOURNAL_FILE, text)


def fold(record: Mapping[str, Any], events: Iterable[Mapping[str, Any]] = ()) -> State:
    """Apply journal events to a sealed record."""
    tags = set(record.get("tags") or ())
    priority = int(record.get("priority") or 0)
    name = str(record.get("name", ""))
    created = parse_time(record["created"])
    notes: dict[str, Note] = {}
    if record.get("notes"):
        notes[SEALED_NOTE] = Note(created, str(record.get("author", "")), str(record["notes"]), SEALED_NOTE)
    events = merge_events(events)

    def moment(event: Mapping[str, Any]) -> datetime:
        try:
            return parse_time(event["at"])
        except _UNREADABLE_TIME:
            return created

    for event in events:  # the notes first: a clock that runs behind must not hide one from its revision
        if isinstance(event.get("note"), str):
            ident = str(event.get("at", ""))
            while ident in notes:  # two notes of the same millisecond
                ident += "'"
            notes[ident] = Note(moment(event), str(event.get("by", "")), event["note"], ident)
    gone: set[str] = set()
    for event in events:
        if isinstance(event.get("tag"), str):
            tags.add(event["tag"])
        elif isinstance(event.get("untag"), str):
            tags.discard(event["untag"])
        elif isinstance(event.get("priority"), int) and not isinstance(event.get("priority"), bool):
            priority = event["priority"]
        elif isinstance(event.get("name"), str) and event["name"].strip():
            name = event["name"]
        elif isinstance(event.get("revise"), str) and isinstance(event.get("text"), str):
            if event["revise"] in notes:
                if notes[event["revise"]].text != event["text"]:
                    notes[event["revise"]] = notes[event["revise"]]._replace(text=event["text"], edited=moment(event))
                gone.discard(event["revise"])
        elif isinstance(event.get("retract"), str):
            if event["retract"] in notes:
                gone.add(event["retract"])
    kept = tuple(note for ident, note in notes.items() if ident not in gone)
    return State(tuple(sorted(tags)), kept, priority, name, tuple(notes[ident] for ident in notes if ident in gone))


def stamp_time(record: Mapping[str, Any], events: Iterable[Mapping[str, Any]] = ()) -> int:
    """Whole second of an entry's latest change: its sealing, or its newest journal event."""
    latest = parse_time(record["sealed"]).timestamp()
    for event in events:
        latest = max(latest, event_time(event))
    return int(latest)


def stamp_ns(record: Mapping[str, Any], events: Iterable[Mapping[str, Any]] = ()) -> int:
    """The folder time, in nanoseconds, that marks the journal state of an entry.

    Its whole seconds say when the entry last changed (`stamp_time`). Its microseconds are a checksum
    of the journal, never 0 once there is an event, so two copies show the same time exactly when
    they hold the same events: a change is visible even when it falls into the same second as the
    one before, or when an older event arrives behind a newer one.
    """
    events = merge_events(events)
    mark = 1 + zlib.crc32(b"\n".join(canonical_json(event) for event in events)) % 999_999 if events else 0
    return (stamp_time(record, events) * 1_000_000 + mark) * 1000


def stamp(
    folder: str | os.PathLike[str],
    record: Mapping[str, Any] | None = None,
    events: Iterable[Mapping[str, Any]] | None = None,
) -> None:
    """Set an entry folder's modification time to its stamp (`stamp_ns`).

    Copies of an entry that hold the same journal therefore carry the same folder time on every
    root, which lets a sync spot changed journals from a directory listing alone. The stamp is
    only a hint: where a file system refuses or rounds directory times, sync compares the journals.
    """
    folder = Path(folder)
    record = read_json(folder / ENTRY_FILE) if record is None else record
    events = read_events(folder) if events is None else events
    moment = stamp_ns(record, events)
    try:
        os.utime(folder, ns=(moment, moment))
    except OSError:
        pass


def reconcile(folders: Sequence[str | os.PathLike[str]], record: Mapping[str, Any] | None = None) -> bool:
    """Give every copy of one entry the union of all copies' journals, then stamp each copy.

    Returns True if any journal file had to be rewritten.
    """
    folders = [Path(folder) for folder in folders]
    if not folders:
        return False
    record = read_json(folders[0] / ENTRY_FILE) if record is None else record
    journals = [read_events(folder) for folder in folders]
    merged = merge_events(*journals)
    changed = False
    for folder, journal in zip(folders, journals):
        if merged and [canonical_json(event) for event in journal] != [canonical_json(event) for event in merged]:
            write_events(folder, merged)
            changed = True
        stamp(folder, record, merged)
    return changed
