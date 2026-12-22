"""datman: sealed, searchable storage for research data.

    import datman as dm

    entry = dm.save("test-device", data={"scan.csv": table}, meta={"points": 41}, preview=figure)
    dm.find(tags="good")

Each entry is one folder holding the raw data, a sealed record with checksums, a preview image and
a journal of later notes. Entries are written to a local root and mirrored to a remote root.
"""

from __future__ import annotations

__version__ = "0.2.1"

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from os import PathLike
from typing import Any

from . import updates
from ._store import ALL_PROJECTS, Store
from .config import Config, load_config
from .draft import Draft
from .entry import Entry
from .errors import (
    AmbiguousId,
    ConfigError,
    ConflictError,
    DatmanError,
    DatmanWarning,
    EntryNotFound,
    IntegrityError,
    NotARootError,
    RemoteUnavailable,
    SealedError,
)
from .query import Entries
from .roots import SyncReport

__all__ = [
    "ALL_PROJECTS",
    "AmbiguousId",
    "Config",
    "ConfigError",
    "ConflictError",
    "DatmanError",
    "DatmanWarning",
    "Draft",
    "Entries",
    "Entry",
    "EntryNotFound",
    "IntegrityError",
    "NotARootError",
    "RemoteUnavailable",
    "SealedError",
    "Store",
    "SyncReport",
    "configure",
    "drafts",
    "fetch",
    "find",
    "get",
    "last",
    "new",
    "save",
    "status",
    "store",
    "sync",
    "verify",
]

_Source = str | PathLike[str]
_When = str | date | datetime
_UNSET: Any = object()
_default: Store | None = None


def store() -> Store:
    """The default store, built from the configuration on first use."""
    global _default
    if _default is None:
        _default = Store.from_config()
        updates.remind()
    return _default


def configure(
    *,
    local: _Source | None = _UNSET,
    remote: _Source | None = _UNSET,
    author: str | None = _UNSET,
    project: str | None = _UNSET,
    mirror: bool = _UNSET,
) -> Store:
    """Set the default store in code. Anything not given comes from the configuration; `remote=None` turns the remote off."""
    global _default
    config = load_config()
    _default = Store(
        config.local if local is _UNSET else local,
        config.remote if remote is _UNSET else remote,
        author=(config.author if author is _UNSET else author) or None,
        host=config.host or None,
        project=config.project if project is _UNSET else project,
        mirror=config.mirror if mirror is _UNSET else mirror,
    )
    updates.remind()
    return _default


def new(
    name: str,
    *,
    meta: Mapping[str, Any] | None = None,
    tags: str | Iterable[str] = (),
    notes: str = "",
    priority: int = 0,
    project: str | None = None,
    created: _When | None = None,
) -> Draft:
    """Start an entry. Write files below `draft.data`, then `seal()` it (or use it in a `with` block)."""
    return store().new(
        name, meta=meta, tags=tags, notes=notes, priority=priority, project=project, created=created
    )


def save(
    name: str,
    data: Mapping[str, Any] | None = None,
    *,
    files: _Source | Iterable[_Source] | Mapping[str, _Source] | None = None,
    meta: Mapping[str, Any] | None = None,
    tags: str | Iterable[str] = (),
    notes: str = "",
    priority: int = 0,
    preview: Any = None,
    project: str | None = None,
    created: _When | None = None,
) -> Entry:
    """Save an entry in one call: `data` maps file names to objects, `files` names existing files to copy in."""
    return store().save(
        name,
        data,
        files=files,
        meta=meta,
        tags=tags,
        notes=notes,
        priority=priority,
        preview=preview,
        project=project,
        created=created,
    )


def get(ident: str | Entry, *, project: str | None = None) -> Entry:
    """The entry with this id, unique id prefix, or folder name."""
    return store().get(ident, project=project)


def last(*, project: str | None = None) -> Entry | None:
    """The newest entry that is not hidden, or None."""
    return store().last(project=project)


def find(
    text: str | None = None,
    *,
    project: str | None = None,
    tags: str | Iterable[str] | None = None,
    since: _When | None = None,
    until: _When | None = None,
    author: str | None = None,
    host: str | None = None,
    name: str | None = None,
    where: Callable[[Entry], bool] | Mapping[str, Any] | None = None,
    hidden: bool = False,
    min_priority: int | None = None,
    limit: int | None = None,
    root: str = "local",
    fuzzy: bool = False,
) -> Entries:
    """Entries matching every given filter, most important first, then newest first.

    `fuzzy=True` also accepts words of `text` that are punctuated differently or mistyped.
    """
    return store().find(
        text,
        project=project,
        tags=tags,
        since=since,
        until=until,
        author=author,
        host=host,
        name=name,
        where=where,
        hidden=hidden,
        min_priority=min_priority,
        limit=limit,
        root=root,
        fuzzy=fuzzy,
    )


def drafts(*, project: str | None = None) -> list[Draft]:
    """Entries that were started but never sealed."""
    return store().drafts(project=project)


def sync(
    *,
    project: str | None = None,
    pull: str = "stubs",
    deep: bool = False,
    on_event: Callable[[str, str], None] | None = None,
) -> SyncReport:
    """Bring local and remote in step: push new entries, pull stubs of foreign ones, merge journals."""
    return store().sync(project=project, pull=pull, deep=deep, on_event=on_event)


def fetch(ident: str | Entry, *, project: str | None = None) -> Entry:
    """Bring an entry's data files to this computer."""
    return store().fetch(ident, project=project)


def verify(*, project: str | None = None, root: str = "local", deep: bool = True) -> dict[str, list[str]]:
    """Check entries against their checksums. Returns the problems found, by entry id."""
    return store().verify(project=project, root=root, deep=deep)


def status() -> dict[str, Any]:
    """A summary of the configuration and of what is stored."""
    return {"version": __version__, **store().status()}
