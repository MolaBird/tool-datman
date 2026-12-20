"""A draft: an entry that is still being written, and the sealing that turns it into an entry."""

from __future__ import annotations

import csv
import errno
import io
import os
import re
import secrets
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from . import _util
from ._util import DATA_DIR, DRAFT_FILE, ENTRY_FILE, JOURNAL_FILE
from .config import PROJECT_PATTERN
from .entry import Entry, relative_name
from .errors import ConflictError, DatmanError, IntegrityError, SealedError
from .journal import stamp

# The keys of entry.json in the order they are written.
RECORD_KEYS = (
    "datman", "id", "name", "project", "created", "sealed", "author", "host",
    "tags", "priority", "notes", "meta", "source", "preview", "files", "seal",
)  # fmt: skip

PREVIEW_DPI = 110

_DRAFTS_AREA = (_util.WORK_DIR, "drafts")  # drafts live in <root>/.datman/drafts/<project>/<folder>
# The temporary names a file is written under: `.<8 hex>.<name>` (`_replacing`) and `.<name>.<8 hex>.tmp` (`write_atomic`).
_UNFINISHED = re.compile(r"\.[0-9a-f]{8}\..+|\..+\.[0-9a-f]{8}\.tmp")
_TEXT_SUFFIXES = (".txt", ".md", ".log")
_FIGURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".pdf", ".svg")
_IMAGE_SIGNATURES = ((b"\x89PNG\r\n\x1a\n", ".png"), (b"\xff\xd8\xff", ".jpg"), (b"GIF87a", ".gif"), (b"GIF89a", ".gif"))

Writer = Callable[[Any, Path], None]


class Draft:
    """An entry that is still being written.

    Make one with `Draft.create` (normally through `Store.new`) or reopen one with `Draft.open`.
    Fixed at creation: `id`, `name`, `project`, `author`, `host`, `created`. Free to change until
    sealing: `meta`, `tags`, `notes`, `priority`, `source`. Files go below `data`, inside `folder`.
    The store sets `destination`, `on_sealed` and `path_budget`; `entry` is the result of sealing.
    """

    def __init__(self, folder: Path, header: Mapping[str, Any]) -> None:
        self.folder = Path(folder)
        self.data = self.folder / DATA_DIR
        self.id = str(header["id"])
        self.name = str(header["name"])
        self.project = str(header["project"])
        self.author = str(header["author"])
        self.host = str(header["host"])
        self.created: datetime = _util.parse_time(header["created"])
        self.meta: dict[str, Any] = dict(header.get("meta") or {})
        self.tags: list[str] = _util.clean_tags(header.get("tags"))
        self.notes = str(header.get("notes") or "")
        self.priority = _util.clean_priority(header.get("priority") or 0)
        self.source: dict[str, Any] = dict(header.get("source") or {})
        self.destination: Path | None = None
        self.on_sealed: Callable[[Path], Entry] | None = None
        self.path_budget: int | None = None
        self.entry: Entry | None = None
        self._preview: str | None = _preview_name(header.get("preview"))
        self._final: Path | None = None  # the sealed folder, once it has been moved into place
        self._discarded = False

    @classmethod
    def create(
        cls,
        drafts_dir: Path,
        *,
        name: str,
        project: str,
        author: str,
        host: str,
        meta: Mapping[str, Any] | None = None,
        tags: str | Iterable[str] = (),
        notes: str = "",
        priority: int = 0,
        source: Mapping[str, Any] | None = None,
        created: datetime | None = None,
    ) -> Draft:
        """Start a draft in a new folder below `drafts_dir`."""
        header: dict[str, Any] = {
            "name": _clean_name(name),
            "project": _clean_project(project),
            "author": str(author),
            "host": str(host),
            "created": _util.parse_time(created or _util.now()).astimezone(),
            "meta": _mapping(meta, "meta"),
            "tags": _util.clean_tags(tags),
            "notes": notes,
            "priority": _util.clean_priority(priority),
            "source": _mapping(source, "source"),
        }
        header["id"], folder = _claim_folder(Path(drafts_dir), header["name"], header["created"])  # the id uses the fraction
        header["created"] = header["created"].replace(microsecond=0)
        try:
            draft = cls(folder, header)
            draft.data.mkdir()
            draft.checkpoint()
        except BaseException:
            _util.remove_tree(folder)  # made a moment ago: nothing of the user's is in it
            raise
        return draft

    @classmethod
    def open(cls, folder: str | Path) -> Draft:
        """Reopen an unfinished draft from its folder. Nothing on disk is changed."""
        folder = Path(folder)
        header_file = _header_file(folder)
        try:
            return cls(folder, _util.read_json(header_file))
        except (FileNotFoundError, NotADirectoryError):
            raise DatmanError(f"{folder} is not a draft: it has no {DRAFT_FILE}") from None
        except (KeyError, TypeError, ValueError) as error:
            raise DatmanError(f"the draft at {folder} has an unusable {header_file.name}: {error!r}") from error

    # --- files ----------------------------------------------------------------------------

    def path(self, name: str | os.PathLike[str]) -> Path:
        """`data/<name>` with its parent folders created, for writing a file with any library."""
        self._require_open()
        relative = relative_name(name)
        self._check_length(relative)
        target = self.data / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def put(self, name: str | os.PathLike[str], obj: Any) -> Path:
        """Write an object as `data/<name>` in the format its extension names; replaces an existing file."""
        target = self.path(name)
        write = _writer(target.suffix.lower(), obj)
        if write is None:
            raise TypeError(
                f"datman does not know how to write a {type(obj).__name__} as {target.name!r}; "
                f"write the file yourself to draft.path({relative_name(name)!r})"
            )
        with _replacing(target) as temporary:
            write(obj, temporary)
        self.checkpoint()
        return target

    def add(
        self, source: str | os.PathLike[str], name: str | os.PathLike[str] | None = None, *, move: bool = False
    ) -> Path:
        """Copy (or move) an existing file or folder into `data/`; nothing already there is overwritten."""
        source = Path(source)
        if not source.exists():
            raise FileNotFoundError(f"cannot add {source}: there is no such file or folder")
        target = self.path(source.name if name is None else name)
        if source.is_dir():
            if _is_inside(self.folder, source):
                raise ValueError(f"cannot add {source}: it contains the draft itself")
            pairs = [(path, target / relative) for relative, path in _util.walk_files(source)]
        else:
            pairs = [(source, target)]
        for _old, new in pairs:
            self._check_length(relative_name(new.relative_to(self.data)))
        taken = [new.relative_to(self.data).as_posix() for _old, new in pairs if new.exists()]
        if taken:
            raise FileExistsError(f"add() never overwrites; these are in the draft already:{_listing(taken)}")
        if source.is_dir():
            target.mkdir(exist_ok=True)
        for old, new in pairs:
            new.parent.mkdir(parents=True, exist_ok=True)
            if move:
                _move_file(old, new)
            else:
                with _replacing(new) as temporary:  # a copy that is cut off never looks like the file
                    _util.copy_file(old, temporary)
        if move and source.is_dir():
            _remove_empty_folders(source)
        self.checkpoint()
        return target

    def preview(self, image: Any) -> Path:
        """Set the preview image: a path, bytes, a matplotlib figure or a PIL image; replaces an earlier one."""
        self._require_open()
        content, suffix = _preview_image(image)
        name = f"preview{suffix}"
        _util.write_atomic(self.folder / name, content)
        if self._preview not in (None, name):
            _remove_file(self.folder / self._preview)  # the earlier preview had another format
        self._preview = name
        self.checkpoint()
        return self.folder / name

    def checkpoint(self) -> None:
        """Write the current header to draft.json, so that the draft can be reopened later."""
        self._require_open()
        _util.write_atomic(self.folder / DRAFT_FILE, _util.dump_json(self._header()))

    def discard(self) -> None:
        """Delete the draft folder and everything in it."""
        if self._final is not None:
            raise SealedError(f"draft {self.id} is sealed; datman never deletes a sealed entry")
        if self.folder.exists():
            _util.remove_tree(self.folder)
        self._discarded = True

    # --- sealing --------------------------------------------------------------------------

    def seal(self, destination: str | Path | None = None) -> Entry:
        """Seal the draft into `destination` (default: `self.destination`) and return the entry."""
        if self._discarded:
            raise SealedError(f"draft {self.id} was discarded; there is nothing to seal")
        if self.entry is None:
            if self._final is None:
                try:
                    self._final = self._seal_into(self._final_folder(destination))
                except DatmanError as error:
                    error.add_note(f"The draft is kept at {self.folder} ('datman drafts' lists unfinished drafts).")
                    raise
            self.entry = self._wrap(self._final)
        return self.entry

    def _final_folder(self, destination: str | Path | None) -> Path:
        if destination is not None:
            self.destination = Path(destination)
        if self.destination is None:
            raise DatmanError(
                f"draft {self.id} has no destination: pass seal(destination=...) or make the draft with Store.new()"
            )
        return self.destination / _util.folder_name(self.id, self.name)

    def _seal_into(self, final: Path) -> Path:
        """Check, checksum, write entry.json and move the folder; a failure leaves a draft that can be sealed again."""
        if not self.folder.is_dir():
            raise DatmanError(f"the folder of draft {self.id} no longer exists: {self.folder}")
        if final.exists():
            raise ConflictError(f"{final} exists already; draft {self.id} is not sealed over it")
        contents = self._contents()
        self._check_folder([name for name, _path in contents])
        self._check_names([name for name, _path in contents], final.name)
        record = self._record(_manifest(contents))  # the slow part; nothing has been written so far
        sealed_files = [path for _name, path in contents]
        try:
            final.parent.mkdir(parents=True, exist_ok=True)
            _util.write_atomic(self.folder / ENTRY_FILE, _util.dump_json(record))
            for path in (*sealed_files, self.folder / ENTRY_FILE):
                _util.set_readonly(path)
            (self.folder / DRAFT_FILE).unlink(missing_ok=True)
            _util.retry(lambda: os.rename(self.folder, final))
        except OSError as error:
            self._roll_back(sealed_files)
            raise DatmanError(
                f"draft {self.id} could not be sealed into {final}: {error}. If a file of the draft is still "
                "open, close it; then call seal() again. Nothing is lost."
            ) from error
        except BaseException:  # an interrupt
            self._roll_back(sealed_files)
            raise
        stamp(final, record, [])
        return final

    def _wrap(self, final: Path) -> Entry:
        """The entry for the sealed folder: from the store's hook, or a plain one."""
        if self.on_sealed is not None:
            return self.on_sealed(final)
        return Entry(final, author=self.author, host=self.host)

    def _contents(self) -> list[tuple[str, Path]]:
        """Every file that becomes part of the entry, as (POSIX relative path, path), sorted."""
        tool_files = {ENTRY_FILE, JOURNAL_FILE, DRAFT_FILE}  # a journal is refused by `_check_folder`
        return [(name, path) for name, path in _util.walk_files(self.folder) if name not in tool_files]

    def _check_folder(self, names: Sequence[str]) -> None:
        """Refuse what an entry cannot hold: links, a journal of its own, files of a write that was cut off."""
        problems = [f"{name}: a link (an entry holds its own copy of every file)" for name in _links(self.folder)]
        problems += [
            f"{name}: left by a write that did not finish (delete it)"
            for name in names
            if _UNFINISHED.fullmatch(name.rsplit("/", 1)[-1])
        ]
        if (self.folder / JOURNAL_FILE).exists():
            problems.append(f"{JOURNAL_FILE}: the name under which datman keeps the notes of a sealed entry (rename it)")
        if problems:
            raise DatmanError(
                f"draft {self.id} cannot be sealed with these in it; put them right and call seal() again:"
                + _listing(problems)
            )

    def _check_length(self, relative: str) -> None:
        """Refuse a data file whose path could not be sealed, at the moment it is named: before anything is written."""
        if self.path_budget is None:
            return
        length = len(f"{self.project}/{_util.month_of(self.id)}/{self.folder.name}/{DATA_DIR}/{relative}")
        if length > self.path_budget:
            raise ValueError(
                f"{relative!r} would be stored under a path of {length} characters, and {self.path_budget} is the "
                "most that fits on Windows here: shorten the file name, its folders or the name of the entry"
            )

    def _check_names(self, names: Sequence[str], folder: str) -> None:
        """Every file must be storable on any root, under a path that is short enough."""
        unportable = [problem for problem in map(_portability_problem, names) if problem] + _case_clashes(names)
        if unportable:
            raise DatmanError(
                "these files could not be stored on Windows or a network drive; rename them and call seal() "
                f"again:{_listing(unportable)}"
            )
        if self.path_budget is None:
            return
        prefix = f"{self.project}/{_util.month_of(self.id)}/{folder}/"
        too_long = [f"{prefix}{name} ({len(prefix + name)})" for name in names if len(prefix + name) > self.path_budget]
        if too_long:
            raise DatmanError(
                f"these paths are longer than the {self.path_budget} characters allowed; shorten the entry name "
                f"or the file names and call seal() again:{_listing(too_long)}"
            )

    def _header(self) -> dict[str, Any]:
        """Every record field known before sealing, as plain JSON in record order."""
        return {
            "datman": _util.FORMAT_VERSION,
            "id": self.id,
            "name": self.name,
            "project": self.project,
            "created": _util.iso(self.created),
            "author": self.author,
            "host": self.host,
            "tags": _util.clean_tags(self.tags),
            "priority": _util.clean_priority(self.priority),
            "notes": str(self.notes or "").strip(),
            "meta": _util.to_jsonable(_mapping(self.meta, "meta")),
            "source": _util.to_jsonable(_mapping(self.source, "source")),
            "preview": self._preview,
        }

    def _record(self, manifest: dict[str, dict[str, Any]]) -> dict[str, Any]:
        """The sealed record: the header plus sealing time, file list and seal."""
        fields = self._header()
        fields["sealed"] = _util.iso(_util.now())
        fields["preview"] = self._preview if self._preview in manifest else None
        fields["files"] = manifest
        record = {key: fields[key] for key in RECORD_KEYS[:-1]}
        record["seal"] = _util.seal_of(record)
        return record

    def _roll_back(self, sealed_files: Iterable[Path]) -> None:
        """Make the folder a plain draft again after a failed seal. Best effort: seal() copes either way."""
        try:
            for path in sealed_files:
                _util.set_writable(path)
            _remove_file(self.folder / ENTRY_FILE)
            self.checkpoint()
        except OSError:
            pass

    def _require_open(self) -> None:
        if self._discarded:
            raise SealedError(f"draft {self.id} was discarded")
        if self._final is not None:
            raise SealedError(f"draft {self.id} is sealed and cannot change any more; annotate draft.entry instead")

    # --- context manager ------------------------------------------------------------------

    def __enter__(self) -> Draft:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        """Seal when the block ends normally; after an error keep the draft and say where it is."""
        if self._discarded or self.entry is not None:
            return
        if kind is None:
            self.seal()
        elif self._final is None:
            self._keep()

    def _keep(self) -> None:
        """After an error: keep the draft and say where it is. One that holds no file yet is dropped instead."""
        try:
            if not self._contents():
                return self.discard()
            self.checkpoint()
        except Exception:  # the error that ended the block matters more than a header that cannot be saved
            pass
        print(f"datman: draft {self.id} kept at {_util.shown(self.folder)} ('datman drafts' lists unfinished drafts)", file=sys.stderr)

    def __repr__(self) -> str:
        return f"Draft({self.id} {self.project} {self.name!r})"


# --- creation -----------------------------------------------------------------------------


def _clean_name(name: str) -> str:
    """An entry name on one line; it must show at least one character."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"an entry needs a name with at least one visible character, got {name!r}")
    return " ".join(name.split())


def _clean_project(project: str) -> str:
    if not isinstance(project, str) or not PROJECT_PATTERN.fullmatch(project):
        raise ValueError(
            f"{project!r} is not a project name: use letters, digits, '.', '_' and '-', starting with a letter or digit"
        )
    _util.check_portable(project)
    return project


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    """The free-form fields `meta` and `source` must be mappings; None counts as empty."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{what} must be a mapping such as a dict, got {type(value).__name__}")
    return value


def _header_file(folder: Path) -> Path:
    """The file that holds the header of a draft: draft.json, with one exception.

    A seal that was cut off between writing entry.json and moving the folder leaves a draft without
    draft.json; its header is then read from entry.json. Only inside a drafts area, though: anywhere
    else a folder with entry.json is a sealed entry, which must never be opened as a draft.
    """
    in_drafts_area = folder.absolute().parts[-4:-2] == _DRAFTS_AREA
    if in_drafts_area and not (folder / DRAFT_FILE).exists():
        return folder / ENTRY_FILE
    return folder / DRAFT_FILE


def _preview_name(name: Any) -> str | None:
    """The preview recorded in a header, if it is a name `preview()` could have given."""
    return name if isinstance(name, str) and re.fullmatch(r"preview\.[a-z]+", name) else None


def _claim_folder(drafts_dir: Path, name: str, created: datetime) -> tuple[str, Path]:
    """Create the folder of a new draft. Creating it exclusively is what makes the id unique."""
    for _attempt in range(100):
        entry_id = _util.new_id(created)
        folder = drafts_dir / _util.folder_name(entry_id, name)
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            continue
        return entry_id, folder
    raise DatmanError(f"could not create a draft folder in {drafts_dir}: every id tried was taken")


# --- sealing ------------------------------------------------------------------------------


def _manifest(contents: Iterable[tuple[str, Path]]) -> dict[str, dict[str, Any]]:
    """Size and SHA-256 of every file, by POSIX relative path."""
    manifest: dict[str, dict[str, Any]] = {}
    for name, path in contents:
        try:
            manifest[name] = {"size": path.stat().st_size, "sha256": _util.hash_file(path)}
        except OSError as error:
            raise DatmanError(
                f"{path} cannot be read for sealing ({error}); close it if it is still open and call seal() again"
            ) from error
    return manifest


def _portability_problem(name: str) -> str | None:
    try:
        _util.check_portable(name)
    except ValueError as error:
        return str(error)
    return None


def _case_clashes(names: Iterable[str]) -> list[str]:
    """Paths that differ only in letter case: Windows would keep just one of each pair."""
    spelled: dict[str, str] = {}
    clashes: set[str] = set()
    for name in names:
        parts = name.split("/")
        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])
            first = spelled.setdefault(path.casefold(), path)
            if first != path:
                clashes.add(f"{first!r} and {path!r} differ only in letter case")
    return sorted(clashes)


def _links(folder: Path) -> list[str]:
    """Symbolic links below `folder`, as POSIX relative paths."""
    found: list[str] = []
    for directory, subdirectories, names in os.walk(folder):
        for name in (*subdirectories, *names):
            path = Path(directory) / name
            if path.is_symlink():
                found.append(path.relative_to(folder).as_posix())
    return sorted(found)


def _listing(items: Sequence[str], limit: int = 10) -> str:
    """Items one per line for an error message, cut short when there are many."""
    lines = [f"\n  {item}" for item in items[:limit]]
    if len(items) > limit:
        lines.append(f"\n  ... and {len(items) - limit} more")
    return "".join(lines)


# --- careful file operations --------------------------------------------------------------


@contextmanager
def _replacing(target: Path) -> Iterator[Path]:
    """Yield a temporary sibling of `target` to write to; it takes the place of `target` only on success.

    A writer that fails half-way therefore leaves neither a broken file nor a lost earlier one.
    """
    temporary = target.with_name(f".{secrets.token_hex(4)}.{target.name}")  # same suffix: writers go by it
    try:
        yield temporary
        if target.exists():
            _util.set_writable(target)  # Windows refuses to replace a read-only file
        _util.retry(lambda: os.replace(temporary, target))
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _remove_file(path: Path) -> None:
    if path.exists():
        _util.set_writable(path)  # Windows refuses to delete a read-only file
        path.unlink()


def _move_file(source: Path, target: Path) -> None:
    """Move a file. Across volumes the source goes only after the copy has been read back intact."""
    try:
        os.rename(source, target)
        return
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    with _replacing(target) as temporary:
        _size, digest = _util.copy_file(source, temporary)
        if _util.hash_file(temporary) != digest:
            raise IntegrityError(f"the copy of {source} in the draft does not match it; the source was left in place")
    source.unlink()


def _remove_empty_folders(folder: Path) -> None:
    """Remove what is left of a folder whose files were moved away; anything not empty stays."""
    for directory, _subdirectories, _names in os.walk(folder, topdown=False):
        try:
            os.rmdir(directory)
        except OSError:
            pass


def _is_inside(path: Path, folder: Path) -> bool:
    path, folder = path.resolve(), folder.resolve()
    return path == folder or folder in path.parents


# --- put: one writer per kind of object ---------------------------------------------------


def _writer(suffix: str, obj: Any) -> Writer | None:
    """How to write `obj` to a file with this suffix; None when datman does not know."""
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return _write_bytes
    if isinstance(obj, os.PathLike):
        return _copy_existing
    if isinstance(obj, str) and suffix in (*_TEXT_SUFFIXES, ".csv"):
        return _write_text
    if suffix == ".csv" and _has(obj, "to_csv"):
        return _write_frame
    if suffix == ".csv" and (isinstance(obj, Mapping) or _has(obj, "tolist")):
        return _write_table
    if suffix == ".npz" and isinstance(obj, Mapping):
        return _write_npz
    if suffix in _FIGURE_SUFFIXES and _has(obj, "savefig"):
        return _write_figure
    if suffix in _FIGURE_SUFFIXES and _has(obj, "save"):
        return _write_image
    if _has(obj, "to_file"):  # the object's own writer goes before the catch-all formats below
        return _write_own
    if suffix == ".json":
        return _write_json
    if suffix == ".npy":
        return _write_npy
    return None


def _has(obj: Any, method: str) -> bool:
    return callable(getattr(obj, method, None))


def _write_bytes(obj: Any, path: Path) -> None:
    path.write_bytes(obj)


def _copy_existing(obj: Any, path: Path) -> None:
    source = Path(obj)
    if not source.is_file():
        raise FileNotFoundError(f"{source} is not an existing file (a folder goes in with add())")
    _util.copy_file(source, path)


def _write_text(obj: Any, path: Path) -> None:
    path.write_bytes(obj.encode("utf-8"))  # as given: no newline translation


def _write_json(obj: Any, path: Path) -> None:
    """As JSON, and whole: unlike metadata, a data file is never shortened, so what has no JSON form is refused."""
    try:
        plain = _util.to_jsonable(obj, strict=True)
    except TypeError as error:
        raise TypeError(
            f"this cannot be stored as a .json file: {error}. Convert it first, or write the file yourself "
            "to draft.path(name)"
        ) from None
    path.write_bytes(_util.dump_json(plain).encode("utf-8"))


def _write_frame(obj: Any, path: Path) -> None:
    """pandas objects: the index is written only when it says more than the row number."""
    obj.to_csv(path, index=not _is_plain_range(getattr(obj, "index", None)))


def _is_plain_range(index: Any) -> bool:
    plain = type(index).__name__ == "RangeIndex" and getattr(index, "name", None) is None
    return plain and index.start == 0 and index.step == 1


def _write_table(obj: Any, path: Path) -> None:
    header, rows = _table(obj)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        if header:
            writer.writerow(header)
        writer.writerows(rows)


def _table(obj: Any) -> tuple[list[str], Iterable[Sequence[Any]]]:
    """Header and rows of a mapping of columns, or of a 1-D, 2-D or structured array."""
    fields = getattr(getattr(obj, "dtype", None), "names", None)
    dimensions = getattr(obj, "ndim", None)
    if fields and dimensions == 1:
        obj = {field: obj[field] for field in fields}
    if isinstance(obj, Mapping):
        columns = [_column(key, values) for key, values in obj.items()]
        if len({len(column) for column in columns}) > 1:
            lengths = ", ".join(f"{key}: {len(column)}" for key, column in zip(obj, columns))
            raise ValueError(f"the columns of a CSV table need equal lengths, got {lengths}")
        return [str(key) for key in obj], zip(*columns)
    if not fields and dimensions == 1:
        return [], ([value] for value in obj.tolist())
    if not fields and dimensions == 2:
        return [], obj.tolist()
    raise TypeError(f"a CSV file holds a table, which an array of shape {getattr(obj, 'shape', '?')} is not")


def _column(name: Any, values: Any) -> list[Any]:
    column = values.tolist() if _has(values, "tolist") else values
    if isinstance(column, (str, bytes)) or not isinstance(column, Iterable):
        raise TypeError(f"column {name!r} of a CSV table must be a sequence, got {type(values).__name__}")
    return list(column)


def _write_npy(obj: Any, path: Path) -> None:
    import numpy

    with path.open("wb") as file:  # an open file: given a name, numpy appends ".npy" unless it ends in just that
        numpy.save(file, obj, allow_pickle=False)


def _write_npz(obj: Any, path: Path) -> None:
    import numpy

    arrays = {str(key): numpy.asanyarray(value) for key, value in obj.items()}
    unusable = sorted({"file", "allow_pickle"} & arrays.keys())  # parameters of numpy.savez_compressed
    unusable += [key for key, array in arrays.items() if array.dtype.hasobject]  # would be pickled
    if unusable:
        raise ValueError(f"these cannot be stored in an .npz file under their names or as they are: {unusable}")
    with path.open("wb") as file:  # an open file, for the same reason as in `_write_npy`
        numpy.savez_compressed(file, **arrays)


def _write_figure(obj: Any, path: Path) -> None:
    obj.savefig(path)


def _write_image(obj: Any, path: Path) -> None:
    obj.save(path)


def _write_own(obj: Any, path: Path) -> None:
    obj.to_file(str(path))


# --- preview ------------------------------------------------------------------------------


def _preview_image(image: Any) -> tuple[bytes, str]:
    """Content and file suffix of a preview given as bytes, a path, a figure or a PIL image."""
    if isinstance(image, (bytes, bytearray, memoryview)):
        content = bytes(image)
    elif isinstance(image, (str, os.PathLike)):
        content = Path(image).read_bytes()
    elif _has(image, "savefig"):
        return _rendered(lambda file: image.savefig(file, format="png", dpi=PREVIEW_DPI, bbox_inches="tight")), ".png"
    elif _has(image, "save"):
        return _rendered(lambda file: image.save(file, format="PNG")), ".png"
    else:
        raise TypeError(f"a preview is a path, bytes, a matplotlib figure or a PIL image, not a {type(image).__name__}")
    return content, _image_suffix(content)


def _rendered(draw: Callable[[io.BytesIO], Any]) -> bytes:
    buffer = io.BytesIO()
    draw(buffer)
    return buffer.getvalue()


def _image_suffix(content: bytes) -> str:
    """File suffix of an image, recognised by its first bytes; ValueError for anything else."""
    for signature, suffix in _IMAGE_SIGNATURES:
        if content.startswith(signature):
            return suffix
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    head = content[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<") and b"<svg" in head:
        return ".svg"
    raise ValueError("a preview must be a PNG, JPEG, GIF, WebP or SVG image; what was given is none of these")
