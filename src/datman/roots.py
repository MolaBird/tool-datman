"""Roots and their layout: locating entry folders, copying entries between roots, syncing two roots.

A root holds `<project>/<YYYY-MM>/<id>[_<slug>]/` folders and the tool's working area `.datman/`.
Listings cost one `os.scandir` per directory and nothing else, because every single file operation
on the network drive is a round trip of about 50 ms: an entry that is in step on both roots is
never opened.
"""

from __future__ import annotations

import os
import re
import secrets
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import environment, journal
from ._util import (
    ENTRY_FILE,
    FORMAT_VERSION,
    ID_LENGTH,
    ID_PATTERN,
    JOURNAL_FILE,
    ROOT_MARKER,
    WORK_DIR,
    check_portable,
    copy_file,
    dump_json,
    is_entry_folder_name,
    iso,
    month_of,
    now,
    parse_time,
    read_json,
    remove_tree,
    retry,
    seal_of,
    set_readonly,
    set_writable,
    split_folder_name,
    walk_files,
    whoami,
)
from .config import PROJECT_PATTERN
from .errors import ConflictError, DatmanError, EntryNotFound, IntegrityError, NotARootError

DRAFTS = "drafts"  # <root>/.datman/drafts/<project>/<folder>
INCOMING = "incoming"  # <root>/.datman/incoming/<folder>.<hex>
PULL_MODES = ("stubs", "full", "none")
MIN_PREFIX = 4  # shortest id prefix that identifies entries
ABANDONED = 7 * 86400  # seconds after which a copy still in the incoming area will never be finished

Listed = tuple[Path, int]  # an entry folder and its stamp in nanoseconds, as a directory listing shows them

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])", re.ASCII)
_ID_FILLER = "00000000-000000-0000"  # completes any id prefix to a full id
_LISTS = {"push": "pushed", "pull": "pulled", "merge": "merged", "conflict": "conflicts", "error": "errors"}
_PARTIAL = re.compile(r"\.[0-9a-f]{4}\.tmp$")  # the name a file is fetched under until it is complete (`_fill`)


# --- roots --------------------------------------------------------------------------------


def init_root(root: Path, *, author: str = "") -> Path:
    """Make `root` a datman root: create the folder and its marker. An existing marker is never touched."""
    root = Path(root)
    marker = root / ROOT_MARKER
    if not os.path.lexists(marker):
        content = {"datman_root": FORMAT_VERSION, "created": iso(now()), "by": author or whoami()[0]}
        try:
            root.mkdir(parents=True, exist_ok=True)
            with open(marker, "x", encoding="utf-8", newline="\n") as file:
                file.write(dump_json(content))
                file.flush()
                os.fsync(file.fileno())
        except FileExistsError:
            pass  # another process set up the same root at the same moment
        except OSError as error:
            raise NotARootError(f"cannot set up a datman root at {root}: {error}") from None
    require_root(root)
    return root


def is_root(root: Path) -> bool:
    """True if `root` carries a readable root marker."""
    return _marker_problem(Path(root)) is None


def require_root(root: Path) -> None:
    """Raise NotARootError unless `root` is a reachable, initialised root."""
    problem = _marker_problem(Path(root))
    if problem:
        raise NotARootError(f"{root} cannot be used as a datman root: {problem}")


def _marker_problem(root: Path) -> str | None:
    """Why `root` cannot serve as a root; None if its marker is in order."""
    try:
        marker = read_json(root / ROOT_MARKER)
    except FileNotFoundError:
        if root.is_dir():
            return f"it has no {ROOT_MARKER} marker; set it up once with `datman setup` or Store.init()"
        return "the folder does not exist or cannot be reached (is the drive connected?)"
    except (OSError, ValueError) as error:
        return f"its {ROOT_MARKER} cannot be read ({error})"
    version = marker.get("datman_root") if isinstance(marker, dict) else None
    if version != FORMAT_VERSION:
        return f"its {ROOT_MARKER} states format {version!r}, but this datman works with format {FORMAT_VERSION}"
    return None


# --- layout -------------------------------------------------------------------------------


def drafts_dir(root: Path, project: str) -> Path:
    """Where the unsealed drafts of a project live: <root>/.datman/drafts/<project>."""
    return Path(root) / WORK_DIR / DRAFTS / project


def month_dir(root: Path, project: str, entry_id: str) -> Path:
    """The month folder of an entry: <root>/<project>/<YYYY-MM>."""
    return Path(root) / project / month_of(entry_id)


def entry_folder(root: Path, project: str, folder: str) -> Path:
    """Where an entry folder belongs: <root>/<project>/<YYYY-MM>/<folder>. ValueError for any other folder name."""
    entry_id, _slug = split_folder_name(folder)
    return month_dir(root, project, entry_id) / folder


# --- listings -----------------------------------------------------------------------------


def list_projects(root: Path) -> list[str]:
    """Project folders of a root, sorted. Names starting with '.' or '_' are not projects."""
    return [item.name for item in _subfolders(Path(root)) if not item.name.startswith((".", "_"))]


def list_months(root: Path, project: str) -> list[str]:
    """Month folders ('YYYY-MM') of a project, sorted."""
    return [item.name for item in _subfolders(Path(root) / project) if _MONTH.fullmatch(item.name)]


def list_entries(root: Path, project: str, month: str) -> dict[str, Listed]:
    """Entries of one month as id -> (folder, folder time in nanoseconds), from a single directory listing."""
    found: dict[str, Listed] = {}
    for item in _subfolders(Path(root) / project / month):
        if is_entry_folder_name(item.name):
            found.setdefault(item.name[:ID_LENGTH], (Path(item.path), item.stat().st_mtime_ns))
    return found


def iter_entry_folders(
    root: Path, project: str | None = None, *, since: datetime | None = None, until: datetime | None = None
) -> Iterator[Path]:
    """Entry folders of one project (or of all), newest first. Month folders outside `since`..`until` are skipped."""
    root = Path(root)
    first, last = _month_span(since, until)
    months: dict[str, list[str]] = {}
    for name in [project] if project else list_projects(root):
        for month in list_months(root, name):
            if first <= month <= last:
                months.setdefault(month, []).append(name)
    for month in sorted(months, reverse=True):
        folders = [folder for name in months[month] for folder, _stamp in list_entries(root, name, month).values()]
        yield from sorted(folders, key=lambda folder: folder.name, reverse=True)


def find_folders(root: Path, ident: str, project: str | None = None) -> list[Path]:
    """Every entry folder matching a folder name, an id, or the first characters (4 or more) of an id."""
    ident = ident.strip()
    if len(ident) < MIN_PREFIX:
        raise ValueError(f"{ident!r} is too short to identify an entry: give at least {MIN_PREFIX} characters")
    by_name = len(ident) > ID_LENGTH
    key = ident if by_name else ident.lower()
    if not (is_entry_folder_name(key) if by_name else ID_PATTERN.fullmatch(key + _ID_FILLER[len(key) :])):
        return []
    found: list[Path] = []
    for name in [project] if project else list_projects(root):
        for month in _months_for(Path(root), name, key):
            for item in _subfolders(Path(root) / name / month):
                if is_entry_folder_name(item.name) and (item.name == key if by_name else item.name.startswith(key)):
                    found.append(Path(item.path))
    return sorted(found, key=lambda folder: (folder.name, str(folder)))


def _subfolders(path: Path) -> list[os.DirEntry[str]]:
    """Sub-directories of `path` from a single listing, sorted by name; none if `path` does not exist."""
    try:
        with os.scandir(path) as listing:
            return sorted((item for item in listing if item.is_dir()), key=lambda item: item.name)
    except (FileNotFoundError, NotADirectoryError):
        return []


def _month_span(since: datetime | None, until: datetime | None) -> tuple[str, str]:
    """First and last month folder that can hold entries created between `since` and `until`.

    A month folder follows the local date of the computer that made the entry, so both ends get two
    days of slack: enough for any time zone, and for an `until` that names a day rather than a moment.
    """
    first, last = "0000-00", "9999-99"
    slack = timedelta(days=2)
    with suppress(OverflowError, OSError):  # a date at the edge of the calendar: no limit on that side
        if since is not None:
            first = _month_name(parse_time(since).astimezone(timezone.utc) - slack)
    with suppress(OverflowError, OSError):
        if until is not None:
            last = _month_name(parse_time(until).astimezone(timezone.utc) + slack)
    return first, last


def _month_name(moment: datetime) -> str:
    return f"{moment.year:04d}-{moment.month:02d}"


def _months_for(root: Path, project: str, key: str) -> list[str]:
    """Month folders that can hold ids starting with `key`. Nothing is listed when the key spells out its month."""
    digits = key[:6]
    if len(digits) == 6 and digits.isdigit():
        return [month_of(key)]
    return [month for month in list_months(root, project) if month.replace("-", "").startswith(digits)]


# --- copying entries ----------------------------------------------------------------------


def is_complete(folder: Path, record: Mapping[str, Any] | None = None) -> bool:
    """True if every file of the record is present in `folder`. A stub, which lacks its data files, is not."""
    if record is None:
        try:
            record = read_json(Path(folder) / ENTRY_FILE)
        except (FileNotFoundError, ValueError):
            return False
    if not isinstance(record, Mapping):
        return False
    present = {name for name, _path in walk_files(folder)}
    return all(name in present for name in record.get("files") or {})


def copy_entry(source: Path, target_root: Path, *, stub: bool = False) -> Path:
    """Replicate a sealed entry into another root, checked against its checksums; returns the folder of the copy.

    A stub takes only the record, the preview and the journal. An existing copy is never overwritten:
    it must carry the same seal, then receives the files it lacks, and the journals of both are merged.
    """
    require_root(target_root)
    return _replicate(Path(source), Path(target_root), stub)


def _replicate(source: Path, target_root: Path, stub: bool) -> Path:
    """copy_entry without the root check (a sync checks both roots once, not once per entry)."""
    record = _read_record(source)
    project, files = _layout(source, record)
    target = entry_folder(target_root, project, source.name)
    wanted = {name: info for name, info in files.items() if not stub or name == record.get("preview")}
    if target.is_dir() or not _copy_new(source, record, wanted, target_root, target):
        _same_entry(target, record)
        if not stub:
            _fill(source, files, target)
    journal.reconcile([source, target], record)  # always last: it also sets the folder stamps of both copies
    return target


def _read_record(folder: Path) -> dict[str, Any]:
    """The sealed record of an entry folder, checked against its seal.

    An entry of a newer format is refused before anything else: what this version would check, copy
    or merge by its own rules may mean something else there, so such an entry is left exactly as it is.
    """
    path = folder / ENTRY_FILE
    try:
        record = read_json(path)
        written = record.get("datman") if isinstance(record, dict) else None
        if isinstance(written, int) and not isinstance(written, bool) and written > FORMAT_VERSION:
            raise DatmanError(
                f"{folder.name} was written by a newer datman (format {written}, this version knows "
                f"{FORMAT_VERSION}) and is left as it is. Run `datman update`."
            )
        intact = isinstance(record, dict) and record.get("seal") == seal_of(record)
    except FileNotFoundError:
        raise EntryNotFound(f"{folder} is not an entry: it has no {ENTRY_FILE}") from None
    except ValueError as error:  # not JSON, or values that a sealed record cannot hold
        raise IntegrityError(f"{path} cannot be read as a sealed record: {error}") from None
    if not intact:
        raise IntegrityError(f"{path} does not match its seal: the record was changed after sealing or is damaged")
    return record


def _layout(folder: Path, record: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """(project, file list) of a record, checked so that a copy can only land inside its own entry folder."""
    project, files = record.get("project"), record.get("files")
    try:
        if split_folder_name(folder.name)[0] != record.get("id"):
            raise ValueError(f"the folder name does not carry the id of its record ({record.get('id')!r})")
        if not isinstance(project, str) or not PROJECT_PATTERN.fullmatch(project):
            raise ValueError(f"{project!r} is not a project name")
        if not isinstance(files, dict):
            raise ValueError("the record has no file list")
        for name in files:
            check_portable(name)
        parse_time(str(record.get("sealed")))
    except ValueError as error:
        raise IntegrityError(f"{folder} cannot be copied as an entry: {error}") from None
    return project, files


def _copy_new(
    source: Path, record: Mapping[str, Any], wanted: Mapping[str, Any], target_root: Path, target: Path
) -> bool:
    """Copy an entry by way of the incoming area; False if the target folder appeared in the meantime."""
    staging = _new_staging(target_root, source.name)
    try:
        for name, expected in wanted.items():
            _fetch(source / name, staging / name, expected)
        copy_file(source / ENTRY_FILE, staging / ENTRY_FILE)
        if _read_record(staging) != record:
            raise IntegrityError(f"{source / ENTRY_FILE} changed while it was being copied")
        set_readonly(staging / ENTRY_FILE)
        with suppress(FileNotFoundError):  # an entry without annotations has no journal
            copy_file(source / JOURNAL_FILE, staging / JOURNAL_FILE)
        return _place(staging, target)
    except BaseException:
        _discard(staging)
        raise


def _fill(source: Path, files: Mapping[str, Any], target: Path) -> None:
    """Give an existing copy (a stub) the files it lacks, one at a time; files that are there are left alone."""
    present = dict(walk_files(target))
    for name, path in present.items():
        if name not in files and _PARTIAL.search(name):  # what an earlier fetch left when it was cut off
            _discard(path)
    for name, expected in files.items():
        if name in present:
            continue
        partial = target / f"{name}.{secrets.token_hex(2)}.tmp"  # beside its final place: long paths fail on Windows
        try:
            _fetch(source / name, partial, expected)
            _place(partial, target / name)
        except BaseException:
            _discard(partial)
            raise


def _fetch(original: Path, copy: Path, expected: Any) -> None:
    """Copy one file of the record: it must arrive with the recorded size and SHA-256, then it is set read-only."""
    try:
        arrived = copy_file(original, copy)
    except FileNotFoundError:
        if os.path.lexists(original):
            raise
        raise IntegrityError(
            f"{original} is listed in the record but is not there (a stub, or a damaged copy): "
            "a full copy cannot be made from this folder"
        ) from None
    recorded = (expected.get("size"), expected.get("sha256")) if isinstance(expected, dict) else None
    if arrived != recorded:
        raise IntegrityError(
            f"{original} does not match its record: read {arrived[0]} bytes with SHA-256 {arrived[1]}, "
            f"sealed as {expected}. It was changed after sealing or is damaged; the copy was discarded"
        )
    set_readonly(copy)


def _same_entry(folder: Path, record: Mapping[str, Any]) -> None:
    """ConflictError unless `folder` holds exactly this sealed record."""
    try:
        other = _read_record(folder)
    except EntryNotFound:
        raise ConflictError(f"{folder} exists but holds no {ENTRY_FILE}; it was left untouched") from None
    if other != record:
        raise ConflictError(
            f"{folder} holds different content under the same id (its seal is {other.get('seal')}, "
            f"the other copy has {record.get('seal')}); neither copy was changed"
        )


def _new_staging(target_root: Path, name: str) -> Path:
    """Create a private folder <root>/.datman/incoming/<name>.<hex> for a copy in flight."""
    area = target_root / WORK_DIR / INCOMING
    staging = area / f"{name}.{secrets.token_hex(3)}"
    try:
        staging.mkdir()
    except FileNotFoundError:  # first copy into this root: make the working area, but never the root itself
        (target_root / WORK_DIR).mkdir(exist_ok=True)
        area.mkdir(exist_ok=True)
        staging.mkdir()
    return staging


def _place(staged: Path, final: Path) -> bool:
    """Rename a verified copy to its final name. A name that is taken is never replaced: the copy is dropped."""
    if not os.path.lexists(final):  # Windows refuses to rename onto a taken name anyway; POSIX would replace a file
        try:
            _rename(staged, final)
            return True
        except OSError:
            if not os.path.lexists(final):
                raise
    _discard(staged)
    return False


def _rename(staged: Path, final: Path) -> None:
    """os.rename that creates the receiving folder when it is missing, rather than asking for it every time."""
    try:
        retry(lambda: os.rename(staged, final))
    except FileNotFoundError:
        final.parent.mkdir(parents=True, exist_ok=True)
        retry(lambda: os.rename(staged, final))


def _discard(partial: Path) -> None:
    """Remove a partial copy of our own making, file or folder. A failure here must not hide the error before it."""
    with suppress(OSError):
        if partial.is_dir():
            remove_tree(partial)
        else:
            set_writable(partial)
            partial.unlink()


# --- syncing two roots --------------------------------------------------------------------


@dataclass
class SyncReport:
    """What a sync did, as entry ids. `conflicts` and `errors` hold "id: explanation"."""

    pushed: list[str] = field(default_factory=list)
    pulled: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True if the run met no conflict and no error."""
        return not (self.conflicts or self.errors)

    def __str__(self) -> str:
        counts = ((label, len(getattr(self, label))) for label in _LISTS.values())
        done = ", ".join(f"{label} {count}" for label, count in counts if count) or "nothing to do"
        problems = [f"  conflict {text}" for text in self.conflicts] + [f"  error {text}" for text in self.errors]
        if len(problems) > 20:
            problems[20:] = [f"  ... and {len(problems) - 20} more"]
        return "\n".join([f"sync: {done}", *problems])


def sync_roots(
    local: Path,
    remote: Path,
    *,
    projects: Iterable[str] | None = None,
    pull: str = "stubs",
    deep: bool = False,
    on_event: Callable[[str, str], None] | None = None,
) -> SyncReport:
    """Bring two roots in step: push complete local entries, pull remote ones, merge journals that differ."""
    if pull not in PULL_MODES:
        raise ValueError(f"pull must be one of {', '.join(map(repr, PULL_MODES))}, not {pull!r}")
    local, remote = Path(local), Path(remote)
    require_root(local)
    require_root(remote)
    for root in (local, remote):
        with suppress(OSError):
            _sweep(root)
    report = SyncReport()

    def note(action: str, label: str, detail: str = "") -> None:
        getattr(report, _LISTS[action]).append(f"{label}: {detail}" if detail else label)
        if on_event is not None:
            on_event(action, label)

    for project in _projects(local, remote, projects):
        try:
            found = list(_both_sides(local, remote, project))
        except OSError as error:  # entries are guarded one by one below; a failed listing costs the whole project
            note("error", project, f"its folders cannot be listed ({error})")
            continue
        for entry_id, mine, theirs in found:
            try:
                action = _sync_entry(mine, theirs, local, remote, pull, deep)
            except ConflictError as error:
                note("conflict", entry_id, str(error))
            except Exception as error:  # one bad entry never stops the run
                note("error", entry_id, _explain(error))
            else:
                if action:
                    note(action, entry_id)
        with suppress(OSError):  # the package versions the project's entries were made with
            environment.reconcile(local / project, remote / project)
    return report


def _sweep(root: Path) -> None:
    """Remove copies that were abandoned in flight (a crash, a lost connection) more than a week ago."""
    oldest = time.time() - ABANDONED
    for item in _subfolders(root / WORK_DIR / INCOMING):
        if item.stat().st_mtime < oldest:
            _discard(Path(item.path))


def _projects(local: Path, remote: Path, projects: Iterable[str] | None) -> list[str]:
    """The projects a sync covers: the named ones, or every project found on either root."""
    if projects is None:
        return sorted({*list_projects(local), *list_projects(remote)})
    names = [projects] if isinstance(projects, str) else list(projects)
    for name in names:
        if not PROJECT_PATTERN.fullmatch(name):
            raise ValueError(f"{name!r} is not a project name")
    return names


def _both_sides(local: Path, remote: Path, project: str) -> Iterator[tuple[str, Listed | None, Listed | None]]:
    """Every entry of a project as (id, local listing, remote listing), newest first, from listings alone."""
    here, there = list_months(local, project), list_months(remote, project)
    for month in sorted({*here, *there}, reverse=True):
        mine = list_entries(local, project, month) if month in here else {}
        theirs = list_entries(remote, project, month) if month in there else {}
        for entry_id in sorted({*mine, *theirs}, reverse=True):
            yield entry_id, mine.get(entry_id), theirs.get(entry_id)


def _sync_entry(
    mine: Listed | None, theirs: Listed | None, local: Path, remote: Path, pull: str, deep: bool
) -> str | None:
    """Bring one entry in step. Returns "push", "pull" or "merge" if something changed, None otherwise."""
    if mine is not None and theirs is not None:
        if deep or mine[1] != theirs[1]:
            return "merge" if _merge(mine[0], theirs[0]) else None
    elif mine is not None:
        if not is_complete(mine[0], _read_record(mine[0])):
            raise IntegrityError(
                f"{mine[0]} is a stub and the remote holds no copy of the entry: its data files cannot be pushed"
            )
        _replicate(mine[0], remote, stub=False)
        return "push"
    elif theirs is not None and pull != "none":
        _replicate(theirs[0], local, stub=pull == "stubs")
        return "pull"
    return None


def _merge(mine: Path, theirs: Path) -> bool:
    """Give two copies of one entry the union of their journals; True if a journal file changed."""
    record = _read_record(mine)
    _same_entry(theirs, record)
    return journal.reconcile([mine, theirs], record)


def _explain(error: Exception) -> str:
    """Text of an error for the report; errors from outside datman keep their type name."""
    return str(error) if isinstance(error, DatmanError) else f"{type(error).__name__}: {error}"
