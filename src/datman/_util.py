"""Shared helpers: names and ids, time, JSON, hashing, and careful filesystem operations."""

from __future__ import annotations

import dataclasses
import getpass
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import stat
import sys
import time
import warnings
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from enum import Enum
from pathlib import Path, PurePath, PurePosixPath
from typing import Any, TypeVar

from .errors import DatmanWarning

T = TypeVar("T")

FORMAT_VERSION = 1

ENTRY_FILE = "entry.json"  # the sealed record of an entry
JOURNAL_FILE = "journal.jsonl"  # append-only annotations of an entry
DRAFT_FILE = "draft.json"  # header of a draft that is not sealed yet
DATA_DIR = "data"  # raw data files of an entry
ROOT_MARKER = "datman.json"  # marks a directory as a datman root
WORK_DIR = ".datman"  # tool-owned area inside a root (drafts, copies in flight)

ID_LENGTH = 20
ID_PATTERN = re.compile(r"\d{8}-\d{6}-[0-9a-hjkmnp-tv-z]{4}", re.ASCII)
_ID_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"  # Crockford base32: no i, l, o, u

CHUNK = 1 << 20
MAX_META_ARRAY = 10_000  # elements; larger arrays belong in data files, not metadata
MAX_META_DEPTH = 50  # levels of nesting; whatever lies deeper is stored as text
OS_CLUTTER = {"thumbs.db", "desktop.ini", ".ds_store"}  # dropped into folders by the system; never part of an entry


_PACKAGE_DIR = os.path.normcase(os.path.dirname(os.path.abspath(__file__))) + os.sep


def warn(message: str, category: type[Warning] = DatmanWarning) -> None:
    """Warn in the name of the line that called datman: the nearest one up the stack that is not datman's own.

    Python shows a warning with the file and line it is attributed to, and repeats it once per such line.
    """
    frame, level = sys._getframe(1), 2
    while frame.f_back is not None and os.path.normcase(frame.f_code.co_filename).startswith(_PACKAGE_DIR):
        frame, level = frame.f_back, level + 1
    warnings.warn(message, category, stacklevel=level)


# --- time ---------------------------------------------------------------------------------


def now() -> datetime:
    """Current local time, timezone-aware."""
    return datetime.now().astimezone()


def iso(moment: datetime, timespec: str = "seconds") -> str:
    """ISO-8601 text with UTC offset, e.g. 2026-12-16T21:58:06-07:00."""
    return moment.isoformat(timespec=timespec)


def parse_time(value: str | date | datetime) -> datetime:
    """Parse an ISO date or time into an aware datetime; naive values are taken as local time."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    else:
        moment = datetime.fromisoformat(str(value).strip())
    return moment if moment.tzinfo else moment.astimezone()


# --- ids and names ------------------------------------------------------------------------


_last_id = ""  # the id this process made last: its next one of the same second is made to sort after it


def new_id(moment: datetime) -> str:
    """Entry id: local creation time plus four characters, e.g. 20261216-215806-k3f9.

    The first of the four counts 32nds of the second and the other three are random, so ids sort by
    age to about 30 ms. A process that makes several ids within one second moves that first character
    on each time, which keeps entries saved in quick succession in order (up to 32 of them a second).
    """
    global _last_id
    second = f"{moment:%Y%m%d-%H%M%S}-"
    slice_ = moment.microsecond * len(_ID_ALPHABET) // 1_000_000
    if _last_id.startswith(second):
        slice_ = min(max(slice_, _ID_ALPHABET.index(_last_id[len(second)]) + 1), len(_ID_ALPHABET) - 1)
    _last_id = second + _ID_ALPHABET[slice_] + "".join(secrets.choice(_ID_ALPHABET) for _ in range(3))
    return _last_id


def slugify(name: str, max_length: int = 40) -> str:
    """Reduce a free-form name to a short ASCII fragment that is safe in any file system."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip())
    return slug[:max_length].strip("-._")


def folder_name(entry_id: str, name: str = "") -> str:
    """Folder of an entry: '<id>_<slug>', or just '<id>' when the name has no usable characters."""
    slug = slugify(name)
    return f"{entry_id}_{slug}" if slug else entry_id


def split_folder_name(folder: str) -> tuple[str, str]:
    """('20261216-215806-k3f9', 'test-device') from an entry folder name; ValueError otherwise."""
    entry_id, rest = folder[:ID_LENGTH], folder[ID_LENGTH:]
    if not ID_PATTERN.fullmatch(entry_id) or (rest and not rest.startswith("_")):
        raise ValueError(f"not an entry folder name: {folder!r}")
    return entry_id, rest[1:]


def is_entry_folder_name(folder: str) -> bool:
    """True if a folder name begins with an entry id, as entry folders do."""
    try:
        split_folder_name(folder)
    except ValueError:
        return False
    return True


def month_of(entry_id: str) -> str:
    """'2026-12' for an id that starts with 202612."""
    return f"{entry_id[:4]}-{entry_id[4:6]}"


def clean_name(name: str) -> str:
    """An entry name on one line; it must show at least one character."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"an entry needs a name with at least one visible character, got {name!r}")
    return " ".join(name.split())


def clean_tags(tags: str | Iterable[str] | None) -> list[str]:
    """Normalise tags to a sorted list without duplicates. A single string may list several, comma-separated."""
    if tags is None:
        return []
    pieces = [tags] if isinstance(tags, str) else list(tags)
    cleaned: set[str] = set()
    for piece in pieces:
        if not isinstance(piece, str):
            raise TypeError(f"a tag must be text, got {piece!r}")
        for tag in piece.split(","):
            tag = tag.strip()
            if "\n" in tag or "\r" in tag:
                raise ValueError(f"a tag cannot span lines: {tag!r}")
            if tag:
                cleaned.add(tag)
    return sorted(cleaned)


def clean_priority(value: Any) -> int:
    """Priority is a whole number: above 0 sorts first, below 0 is hidden by default."""
    if callable(getattr(value, "tolist", None)):  # numpy integer
        value = value.tolist()
    if type(value) is not int:
        raise TypeError(f"priority must be a whole number, got {value!r}")
    return value


def check_portable(relative_path: str) -> None:
    """Raise ValueError if a relative path would not survive on Windows or a network share."""
    parts = PurePosixPath(relative_path).parts
    if not parts or PurePosixPath(relative_path).is_absolute() or ".." in parts:
        raise ValueError(f"expected a relative path inside the entry, got {relative_path!r}")
    for part in parts:
        stem = part.split(".")[0].upper()
        if _BAD_CHARACTERS.search(part) or part != part.rstrip(" .") or stem in _RESERVED_NAMES:
            raise ValueError(f"{relative_path!r} is not a portable file name (problem in {part!r})")


_BAD_CHARACTERS = re.compile(r'[<>:"|?*\\\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def whoami() -> tuple[str, str]:
    """(user, host) of this process: the fallback identity when no author is configured."""
    try:
        user = getpass.getuser()
    except Exception:  # no login name available (some services and containers)
        user = "unknown"
    return user, socket.gethostname()


def shown(path: Any) -> str:
    """A path as text for a person to read and to paste back into a shell.

    On Windows with forward slashes. PowerShell, the Explorer and Python take those as well, and Git Bash
    takes nothing else: it removes the backslashes of a path that is typed or pasted without quotes.
    """
    text = str(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):  # elsewhere "\\" is part of a name; \\?\ paths take no "/"
        return text
    return text.replace("\\", "/")


def human_size(size: float) -> str:
    """1536 -> '1.5 kB'."""
    for unit in ("B", "kB", "MB", "GB"):
        if abs(size) < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# --- JSON ---------------------------------------------------------------------------------


def to_jsonable(value: Any, _depth: int = 0, *, strict: bool = False) -> Any:
    """Reduce a value to plain JSON types.

    Non-finite floats become null, complex numbers {"re", "im"}, numpy scalars and arrays plain
    numbers and lists, dates and paths text. As used for metadata this never raises: an unknown
    object becomes its text form (the first 1000 characters) and an array above MAX_META_ARRAY
    elements a note that says so. With `strict`, as used for data files, nothing is shortened or
    reworded: an array is kept whatever its size, and a value without a JSON form raises TypeError.
    """

    def plain(item: Any) -> Any:
        return to_jsonable(item, _depth + 1, strict=strict)

    if value is None or isinstance(value, bool):
        return value
    if _depth > MAX_META_DEPTH:  # nested absurdly deep, or a container that holds itself
        if strict:
            raise TypeError(f"it is nested more than {MAX_META_DEPTH} levels deep, or holds itself")
        return _text(value, 1000)
    if isinstance(value, Enum):  # before str and int: `class Mode(str, Enum)` is its value, not "Mode.TE"
        return plain(value.value)
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, complex):
        return {"re": plain(value.real), "im": plain(value.imag)}
    if isinstance(value, Mapping):
        return {_text(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((plain(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, PurePath):
        return value.as_posix()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        # not asdict(): it deep-copies every field, which fails for locks, instrument handles and the like
        return {field.name: plain(getattr(value, field.name)) for field in dataclasses.fields(value)}
    if callable(getattr(value, "tolist", None)):  # numpy arrays and scalars
        size = getattr(value, "size", 1)  # a number for numpy, a method for torch
        if not strict and isinstance(size, int) and size > MAX_META_ARRAY:
            shape, dtype = getattr(value, "shape", "?"), getattr(value, "dtype", "?")
            warn(f"metadata array of shape {shape} is too large; save it as a data file")
            return f"<array shape={shape} dtype={dtype}: too large for metadata, save it as a data file>"
        try:
            listed = value.tolist()
        except Exception:  # has `tolist` without being an array (a pint quantity around a plain number)
            listed = value
        if listed is not value:
            return plain(listed)
    if strict:
        raise TypeError(f"a {type(value).__name__} has no JSON form")
    return _text(value, 1000)


def _text(value: Any, limit: int | None = None) -> str:
    """`value` as text that can be stored as UTF-8: cut at `limit`, half a surrogate pair replaced by "?"."""
    try:
        text = str(value)
    except Exception:  # an object that cannot even describe itself
        text = f"<{type(value).__name__}>"
    if limit is not None and len(text) > limit:
        text = text[:limit] + "..."
    return text.encode("utf-8", "replace").decode("utf-8")


def canonical_json(value: Any) -> bytes:
    """Deterministic JSON bytes (sorted keys, no whitespace, UTF-8): what gets hashed."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text.encode("utf-8")


def dump_json(value: Any) -> str:
    """Readable JSON text, as written to disk."""
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def read_json(path: str | os.PathLike[str]) -> Any:
    """The content of a UTF-8 JSON file."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def seal_of(record: Mapping[str, Any]) -> str:
    """Fingerprint of a record: SHA-256 over its canonical JSON without the 'seal' field."""
    body = {key: value for key, value in record.items() if key != "seal"}
    return "sha256:" + hashlib.sha256(canonical_json(body)).hexdigest()


def flatten(mapping: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    """{'a': {'b': 1}} -> {'a.b': 1}. Lists and empty mappings stay as values."""
    flat: dict[str, Any] = {}
    for key, value in mapping.items():
        name = f"{prefix}{key}"
        if isinstance(value, Mapping) and value:
            flat.update(flatten(value, name + "."))
        else:
            flat[name] = value
    return flat


def dig(mapping: Mapping[str, Any], dotted: str, default: Any = None) -> Any:
    """Look up 'a.b.c' in nested mappings and lists. A literal key that contains dots wins."""
    if dotted in mapping:
        return mapping[dotted]
    current: Any = mapping
    for part in dotted.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdecimal() and int(part) < len(current):
            current = current[int(part)]
        else:
            return default
    return current


# --- hashing ------------------------------------------------------------------------------


def hash_file(path: str | os.PathLike[str]) -> str:
    """SHA-256 of a file as lowercase hex (the same value `Get-FileHash` and `sha256sum` print)."""
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


# --- careful filesystem operations --------------------------------------------------------


def retry(action: Callable[[], T], attempts: int = 6, delay: float = 0.05) -> T:
    """Run `action`, retrying briefly on PermissionError.

    On Windows an antivirus scan or the search indexer can hold a file for a moment after it is written.
    """
    for attempt in range(attempts):
        try:
            return action()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * 2**attempt)
    raise AssertionError("unreachable")


def set_readonly(path: str | os.PathLike[str]) -> None:
    """Protect a file against accidental modification (Windows read-only attribute / no write bits)."""
    if os.name == "nt":
        os.chmod(path, stat.S_IREAD)
    else:
        os.chmod(path, os.stat(path).st_mode & ~0o222)


def set_writable(path: str | os.PathLike[str]) -> None:
    """Undo `set_readonly`, for the few moments at which datman itself replaces or removes a file."""
    if os.name == "nt":
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    else:
        os.chmod(path, os.stat(path).st_mode | stat.S_IWUSR)


def write_atomic(path: str | os.PathLike[str], data: bytes | str) -> None:
    """Write a file so that it is either completely there or untouched (temp file, flush, rename)."""
    path = Path(path)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    temp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(temp, "wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        if os.name == "nt" and path.exists():
            set_writable(path)  # Windows refuses to replace a read-only file
        retry(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


def append_line(path: str | os.PathLike[str], line: str) -> None:
    """Append one line durably. Repairs a missing final newline left by an interrupted write."""
    payload = line.rstrip("\n").encode("utf-8") + b"\n"
    with open(path, "ab+") as file:
        if file.seek(0, os.SEEK_END) > 0:
            file.seek(-1, os.SEEK_END)
            if file.read(1) != b"\n":
                payload = b"\n" + payload
        file.write(payload)
        file.flush()
        os.fsync(file.fileno())


def copy_file(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> tuple[int, str]:
    """Copy a file to a name that is still free and return (size, sha256) of the bytes that were read.

    Nothing is ever overwritten: FileExistsError if `target` exists. The copy is flushed to the device
    before returning and keeps the source's modification time.
    """
    target = Path(target)
    digest, size = hashlib.sha256(), 0
    with open(source, "rb") as reader:
        try:
            writer = open(target, "xb")
        except FileNotFoundError:  # no folder yet. Made only now: every request to a network drive costs time
            target.parent.mkdir(parents=True, exist_ok=True)
            writer = open(target, "xb")
        with writer:
            while chunk := reader.read(CHUNK):
                writer.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        info = os.fstat(reader.fileno())
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    return size, digest.hexdigest()


def walk_files(folder: str | os.PathLike[str]) -> list[tuple[str, Path]]:
    """Every file below `folder` as (posix relative path, path), sorted by relative path.

    Files that the operating system adds on its own (Thumbs.db, desktop.ini, .DS_Store) are left out.
    """
    folder = Path(folder)
    found: list[tuple[str, Path]] = []
    for directory, _subdirectories, names in os.walk(folder):
        for name in names:
            if name.lower() not in OS_CLUTTER:
                path = Path(directory) / name
                found.append((path.relative_to(folder).as_posix(), path))
    return sorted(found)


def remove_tree(folder: str | os.PathLike[str]) -> None:
    """Delete a folder and everything in it, including read-only files."""

    def clear_and_retry(function: Callable[[str], Any], path: str, _error: Any) -> None:
        set_writable(path)
        function(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=clear_and_retry)
    else:
        shutil.rmtree(folder, onerror=clear_and_retry)
