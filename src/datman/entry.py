"""A sealed entry: its record, its files and its journal.

An `Entry` never changes sealed content: the files, the metadata and where the entry came from. Its
name, tags, notes and priority can be changed at any time; each change is appended to the journal of
every copy of the entry. Everything else here only reads.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from pathlib import Path, PurePath
from typing import IO, Any

from . import _util
from ._util import DATA_DIR, ENTRY_FILE, JOURNAL_FILE
from .errors import DatmanError, EntryNotFound, IntegrityError, SealedError
from .journal import (
    SEALED_NOTE,
    Event,
    Note,
    State,
    append_event,
    fold,
    make_event,
    merge_events,
    read_events,
    reconcile,
    stamp,
)


class Entry:
    """One sealed entry, read from its folder.

    Fixed at sealing: `record` (the parsed entry.json, treat it as read-only), `id`, `project`,
    `author`, `host`, `created`, `sealed`, `meta`, `source` and `seal`. `folder` is the copy this
    object reads and `location` labels the root that holds it. `name`, `tags`, `priority` and
    `notes` are the sealed values with the journal applied: `rename`, `tag`, `untag`,
    `set_priority`, `note`, `edit_note` and `remove_note` change them.
    """

    def __init__(
        self,
        folder: str | Path,
        *,
        mirrors: Callable[[], Iterable[Path]] | None = None,
        author: str | None = None,
        host: str | None = None,
        location: str = "",
    ) -> None:
        self.folder = Path(folder)
        self.location = location
        self.record: dict[str, Any] = _load_record(self.folder)
        record = self.record
        try:
            self.id = str(record["id"])
            self.created: datetime = _util.parse_time(record["created"])
            self.sealed: datetime = _util.parse_time(record["sealed"])
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as error:  # the last two: absurd dates
            raise IntegrityError(f"{self.folder / ENTRY_FILE} is not a usable entry record: {error!r}") from error
        self.project = str(record.get("project", ""))
        self.author = str(record.get("author", ""))
        self.host = str(record.get("host", ""))
        self.meta: dict[str, Any] = _mapping(record.get("meta"))
        self.source: dict[str, Any] = _mapping(record.get("source"))
        self.seal = str(record.get("seal", ""))
        written = record.get("datman")
        self.newer_format = isinstance(written, int) and written > _util.FORMAT_VERSION
        if self.newer_format:
            _warn_newer_format(written)
        self._find_mirrors = mirrors
        self._annotator = (author, host)  # who signs journal events; not the entry's author
        self._mirrors: tuple[Path, ...] | None = None
        self._events: list[Event] | None = None
        self._state: State | None = None

    def __setattr__(self, name: str, value: Any) -> None:
        if isinstance(getattr(type(self), name, None), property):
            raise SealedError(
                f"Entry.{name} cannot be assigned. "
                "Change an entry with rename(), tag(), untag(), set_priority(), note(), edit_note() or remove_note()."
            )
        super().__setattr__(name, value)

    # --- effective state ------------------------------------------------------------------

    @property
    def journal(self) -> list[Event]:
        """Journal events of the primary copy, in time order."""
        if self._events is None:
            self._events = merge_events(read_events(self.folder))
        return list(self._events)

    @property
    def name(self) -> str:
        """The name as it is now: the sealed name (`record["name"]`) unless the entry was renamed."""
        return self._effective().name

    @property
    def tags(self) -> tuple[str, ...]:
        """Effective tags, sorted: the sealed tags with the journal applied."""
        return self._effective().tags

    @property
    def priority(self) -> int:
        """Effective priority: above 0 important, 0 normal, below 0 hidden."""
        return self._effective().priority

    @property
    def notes(self) -> str:
        """All notes as text: the sealed note, then later ones as `[YYYY-MM-DD HH:MM author] text`."""
        return "\n\n".join(
            note.text if note.id == SEALED_NOTE else f"[{note.at:%Y-%m-%d %H:%M} {note.by}] {note.text}"
            for note in self._effective().notes
        )

    @property
    def note_list(self) -> tuple[Note, ...]:
        """The notes one by one, oldest first: each has `at`, `by`, `text`, `id` and `edited`."""
        return self._effective().notes

    def _effective(self) -> State:
        if self._state is None:
            self._state = fold(self.record, self.journal)
        return self._state

    # --- copies and files -----------------------------------------------------------------

    @property
    def folders(self) -> tuple[Path, ...]:
        """The primary copy followed by its mirrors (asking for them may touch the network)."""
        if self._mirrors is None:
            self._mirrors = self._ask_for_mirrors()
        return (self.folder, *self._mirrors)

    @property
    def files(self) -> tuple[str, ...]:
        """Data file names relative to `data/` (POSIX), sorted."""
        prefix = DATA_DIR + "/"
        return tuple(sorted(name[len(prefix) :] for name in _manifest(self.record) if name.startswith(prefix)))

    @property
    def size(self) -> int:
        """Total bytes of all files in the manifest."""
        return sum(_as_int(info.get("size")) for info in _manifest(self.record).values())

    @property
    def complete(self) -> bool:
        """True when every manifest file is in the primary folder (False for a stub)."""
        present = {name for name, _path in _util.walk_files(self.folder)}
        return all(name in present for name in _manifest(self.record))

    @property
    def preview(self) -> Path | None:
        """The preview image, from the primary folder or else a mirror; None when there is none."""
        name = self.record.get("preview")
        try:
            return self._locate(relative_name(name)) if isinstance(name, str) else None
        except ValueError:  # a name that points out of the folder: not a record datman wrote
            return None

    def path(self, name: str | os.PathLike[str]) -> Path:
        """Path of a data file (`name` relative to `data/`), from the primary folder or else a mirror."""
        relative = relative_name(name)
        found = self._locate(f"{DATA_DIR}/{relative}")
        if found is None:
            raise FileNotFoundError(self._why_missing(relative))
        return found

    def open(self, name: str | os.PathLike[str], mode: str = "rb", **kw: Any) -> IO[Any]:
        """Open a data file for reading; modes that write are refused."""
        if set(mode) & set("wax+"):
            raise SealedError(f"entry {self.id} is sealed: its files open for reading only, not with mode {mode!r}")
        if "b" not in mode:
            kw.setdefault("encoding", "utf-8")  # not the encoding of this computer's locale, which others do not share
        return io.open(self.path(name), mode, **kw)

    def read(self, name: str | os.PathLike[str]) -> Any:
        """Load a data file by its extension: JSON, text, numpy, or CSV through pandas; bytes otherwise."""
        path = self.path(name)
        return _READERS.get(path.suffix.lower(), Path.read_bytes)(path)

    def _locate(self, relative: str) -> Path | None:
        """A file of the entry by its manifest name; mirrors are only asked when the primary lacks it."""
        primary = self.folder / relative
        if primary.exists():
            return primary
        for folder in self.folders[1:]:
            if (folder / relative).exists():
                return folder / relative
        return None

    def _why_missing(self, name: str) -> str:
        files = self.files
        if name in files or any(file.startswith(name + "/") for file in files):
            return (
                f"{name!r} of entry {self.id} is not in {self.folder} (a stub holds no data files) and no other "
                f"copy can be reached; connect the remote and bring the data here with datman.fetch({self.id!r})"
            )
        listing = ", ".join(files[:8]) + (", ..." if len(files) > 8 else "") if files else "no data files"
        return f"entry {self.id} has no data file {name!r}; it holds: {listing}"

    def _ask_for_mirrors(self) -> tuple[Path, ...]:
        if self._find_mirrors is None:
            return ()
        try:
            found = [Path(folder) for folder in self._find_mirrors()]
        except (OSError, DatmanError) as error:
            _warn(f"the other copies of entry {self.id} cannot be reached: {error}")
            return ()
        return tuple(folder for folder in dict.fromkeys(found) if folder != self.folder)

    # --- annotations ----------------------------------------------------------------------

    def rename(self, name: str) -> Entry:
        """Give the entry another name. Its folder keeps the name it was sealed with: the id is what identifies it."""
        name = _util.clean_name(name)
        return self if name == self.name else self._annotate([("name", name)])

    def note(self, text: str) -> Entry:
        """Add a note."""
        return self._annotate([("note", text)])

    def edit_note(self, which: int | str | Note, text: str) -> Entry:
        """Replace the text of a note. `which`: its number in `note_list` from 1, -1 for the last, or the note itself."""
        note = self._note(which)
        return self if str(text).strip() == note.text else self._annotate([("revise", (note.id, text))])

    def remove_note(self, which: int | str | Note) -> Entry:
        """Take a note away. The journal keeps what it said: `restore_note` brings it back."""
        return self._annotate([("retract", self._note(which).id)])

    def restore_note(self, which: str | Note) -> Entry:
        """Bring back a note that was removed: the note itself as `remove_note` found it, or its id."""
        ident = which.id if isinstance(which, Note) else which
        for note in self._effective().removed:
            if note.id == ident:
                return self._annotate([("revise", (note.id, note.text))])
        raise ValueError(f"entry {self.id} has no removed note {ident!r}")

    def _note(self, which: int | str | Note) -> Note:
        notes = self._effective().notes
        if isinstance(which, int) and not isinstance(which, bool):
            if which == 0 or abs(which) > len(notes):
                count = f"{len(notes)} note{'' if len(notes) == 1 else 's'}"
                raise ValueError(f"entry {self.id} has {count}: there is no note {which} (1 is the first, -1 the last)")
            return notes[which - 1 if which > 0 else which]
        ident = which.id if isinstance(which, Note) else which
        for note in notes:
            if note.id == ident:
                return note
        raise ValueError(f"entry {self.id} has no note {ident!r}")

    def tag(self, *tags: str) -> Entry:
        """Add tags."""
        return self._annotate([("tag", tag) for tag in _at_least_one_tag(tags)])

    def untag(self, *tags: str) -> Entry:
        """Remove tags."""
        return self._annotate([("untag", tag) for tag in _at_least_one_tag(tags)])

    def set_priority(self, level: int) -> Entry:
        """Set the priority: above 0 sorts first, below 0 hides the entry from searches."""
        return self._annotate([("priority", level)])

    def star(self) -> Entry:
        """Mark as important (priority 1)."""
        return self.set_priority(1)

    def hide(self) -> Entry:
        """Mark as abandoned (priority -1): left out of searches unless asked for."""
        return self.set_priority(-1)

    def refresh(self) -> Entry:
        """Forget the cached journal and mirrors, so that the next access reads them again."""
        self._events = None
        self._state = None
        self._mirrors = None
        return self

    @property
    def environment(self) -> dict[str, Any] | None:
        """Python and package versions this entry was made with, from the project's environment log; None if unknown."""
        from . import environment

        for folder in (self.folder, *(() if self._find_mirrors is None else self.folders[1:])):
            found = environment.lookup(
                folder.parent.parent, ident=self.source.get("environment"), host=self.host, at=self.sealed
            )
            if found is not None:
                return found
        return None

    def _annotate(self, actions: Sequence[tuple[str, Any]]) -> Entry:
        """Append one event per action to every copy. Every event is validated before any is written."""
        if self.newer_format:
            raise DatmanError(
                f"entry {self.id} was written by a newer datman (format {self.record.get('datman')}); "
                "this version only reads it. Run `datman update` to annotate it."
            )
        by, host = self._who()
        events = [make_event(action, value, by=by, host=host) for action, value in actions]
        reached: list[Path] = []
        missed: list[str] = []
        for folder in self.folders:
            try:
                append_event(folder, *events)
            except OSError as error:
                missed.append(f"{folder} ({error})")
            else:
                reached.append(folder)
        if not reached:
            raise DatmanError(f"entry {self.id} could not be annotated, no copy is writable: {'; '.join(missed)}")
        for copy in missed:
            _warn(f"the annotation of entry {self.id} did not reach {copy}; the next sync catches it up")
        self._stamp(reached)
        return self.refresh()

    def _stamp(self, folders: Sequence[Path]) -> None:
        """Stamp the copies that took an annotation; the annotation itself is already safe."""
        try:
            if len(folders) > 1:
                reconcile(folders, self.record)  # also hands a copy the annotations it missed earlier
            else:
                stamp(folders[0], self.record)
        except OSError as error:
            _warn(f"the copies of entry {self.id} could not be stamped ({error}); the next sync levels them")

    def _who(self) -> tuple[str, str]:
        """Identity for journal events: as given at construction, else the OS user and this machine."""
        author, host = self._annotator
        if not author or not host:
            user, machine = _util.whoami()
            author, host = author or user, host or machine
        return author, host

    # --- verification ---------------------------------------------------------------------

    def verify(self, deep: bool = True) -> list[str]:
        """Problems of the primary copy as readable text; empty when it is sound."""
        try:
            record = _load_record(self.folder)  # from disk again: the copy is what gets checked
        except (DatmanError, OSError) as error:
            return [str(error)]
        return _seal_problems(record) + _file_problems(self.folder, record, deep) + _journal_problems(self.folder)

    # --- identity and display -------------------------------------------------------------

    def __eq__(self, other: object) -> bool:
        return other.id == self.id if isinstance(other, Entry) else NotImplemented

    def __hash__(self) -> int:
        return hash(self.id)

    def __repr__(self) -> str:
        return f"Entry({self.id} {self.project} {self.name!r} [{', '.join(self.tags)}])"

    def _repr_html_(self) -> str:
        """Notebook card with the preview."""
        from . import display  # imported here so that reading entries does not need the display module

        return display.entry_html(self)


# --- names --------------------------------------------------------------------------------


def relative_name(name: str | os.PathLike[str]) -> str:
    """A file name inside an entry as checked POSIX text, e.g. 'sweep/scan.csv'.

    ValueError when it is absolute, climbs out with '..' or would not survive on another system.
    """
    text = name.as_posix() if isinstance(name, PurePath) else str(name)
    _util.check_portable(text)
    return text


def _at_least_one_tag(tags: Iterable[str]) -> list[str]:
    cleaned = _util.clean_tags(tags)
    if not cleaned:
        raise ValueError("expected at least one tag")
    return cleaned


def _warn(message: str) -> None:
    """Report something that did not stop the operation."""
    _util.warn(message)


# --- record -------------------------------------------------------------------------------


def _load_record(folder: Path) -> dict[str, Any]:
    """Read entry.json of an entry folder: EntryNotFound without one, IntegrityError when unreadable."""
    path = folder / ENTRY_FILE
    try:
        record = _util.read_json(path)
    except (FileNotFoundError, NotADirectoryError):
        raise EntryNotFound(f"{folder} is not an entry: it has no {ENTRY_FILE}") from None
    except ValueError as error:
        raise IntegrityError(f"{path} cannot be read as JSON: {error}") from error
    if not isinstance(record, dict):
        raise IntegrityError(f"{path} does not hold an entry record")
    return record


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _manifest(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The file list of a record: POSIX relative path -> {"size", "sha256"}."""
    return {str(name): info for name, info in _mapping(record.get("files")).items() if isinstance(info, dict)}


def _as_int(value: Any) -> int:
    return value if isinstance(value, int) else 0


# --- reading data files -------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    return json.loads(path.read_bytes())


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")  # exactly as stored, minus a byte-order mark


def _read_npy(path: Path) -> Any:
    import numpy

    return numpy.load(path, allow_pickle=False)


def _read_npz(path: Path) -> dict[str, Any]:
    import numpy

    with numpy.load(path, allow_pickle=False) as archive:  # read everything now, so the file is not left open
        return {name: archive[name] for name in archive.files}


def _read_csv(path: Path) -> Any:
    try:
        import pandas
    except ImportError:
        return _read_text(path)
    return pandas.read_csv(path)


_READERS: dict[str, Callable[[Path], Any]] = {
    ".json": _read_json,
    ".txt": _read_text,
    ".md": _read_text,
    ".log": _read_text,
    ".npy": _read_npy,
    ".npz": _read_npz,
    ".csv": _read_csv,
}


# --- verification -------------------------------------------------------------------------


def _seal_problems(record: dict[str, Any]) -> list[str]:
    try:
        sound = record.get("seal") == _util.seal_of(record)
    except ValueError:  # values that are not plain JSON, such as NaN
        sound = False
    return [] if sound else [f"{ENTRY_FILE}: does not match its seal (the record was changed after sealing)"]


def _file_problems(folder: Path, record: dict[str, Any], deep: bool) -> list[str]:
    """Manifest files that are missing or altered, and files that do not belong to the entry."""
    manifest = _manifest(record)
    present = dict(_util.walk_files(folder))
    preview = record.get("preview")
    left_out_of_stubs = [name for name in manifest if name != preview]
    is_stub = bool(left_out_of_stubs) and not any(name in present for name in left_out_of_stubs)
    problems: list[str] = []
    for name, info in sorted(manifest.items()):
        if name in present:
            problems += _content_problems(name, present[name], info, deep)
        elif name == preview or not is_stub:
            problems.append(f"{name}: missing")
    known = {*manifest, ENTRY_FILE, JOURNAL_FILE}
    problems += [f"{name}: not part of the sealed entry" for name in present if name not in known]
    return problems


def _content_problems(name: str, path: Path, info: dict[str, Any], deep: bool) -> list[str]:
    try:
        size = path.stat().st_size
        if size != info.get("size"):
            return [f"{name}: size is {size} bytes, sealed with {info.get('size')}"]
        if deep and _util.hash_file(path) != info.get("sha256"):
            return [f"{name}: content does not match its checksum"]
    except OSError as error:
        return [f"{name}: cannot be read ({error})"]
    return []


def _journal_problems(folder: Path) -> list[str]:
    """Journal lines that are not JSON objects: readers skip them, so what they said is lost."""
    try:
        raw = (folder / JOURNAL_FILE).read_bytes()
    except FileNotFoundError:
        return []
    except OSError as error:
        return [f"{JOURNAL_FILE}: cannot be read ({error})"]
    lines = enumerate(raw.split(b"\n"), start=1)
    return [f"{JOURNAL_FILE} line {number}: cannot be read" for number, line in lines if line.strip() and not _is_event(line)]


def _is_event(line: bytes) -> bool:
    """True for a journal line that `journal.read_events` accepts."""
    try:
        event = json.loads(line)
        _util.canonical_json(event)
    except ValueError:
        return False
    return isinstance(event, dict)


_warned_formats: set[int] = set()


def _warn_newer_format(written: int) -> None:
    """Say once per process that entries of a format this version does not know are being read."""
    if written not in _warned_formats:
        _warned_formats.add(written)
        _warn(
            f"some entries were written by a newer datman (format {written}, this version knows "
            f"{_util.FORMAT_VERSION}): they are read as far as possible. Run `datman update`."
        )
