"""Filtering and sorting of entries, and `Entries`: the list that search results come in.

Works on entry-like objects through the documented `Entry` members only. Results are ordered by
priority (highest first), then by creation time (newest first).
"""

from __future__ import annotations

import os
import tempfile
import webbrowser
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, SupportsIndex, overload

from . import display
from ._util import clean_tags, dig, flatten, parse_time, to_jsonable

if TYPE_CHECKING:  # for annotations only: nothing here needs more than the documented Entry members
    import pandas

    from .entry import Entry

When = str | date | datetime
Where = Callable[["Entry"], Any] | Mapping[str, Any]
Check = Callable[["Entry"], bool]

COLUMNS = ("id", "name", "project", "created", "author", "host", "tags", "priority", "notes", "size", "files")
REPR_ROWS = 50  # entries a result shows of itself in the terminal

_MISSING: Any = object()


def matches(
    entry: Entry,
    *,
    text: str | Iterable[str] | None = None,
    tags: str | Iterable[str] | None = None,
    since: When | None = None,
    until: When | None = None,
    author: str | None = None,
    host: str | None = None,
    name: str | None = None,
    where: Where | None = None,
    hidden: bool = False,
    min_priority: int | None = None,
) -> bool:
    """True if the entry passes every given filter."""
    checks = _checks(
        text=text,
        tags=tags,
        since=since,
        until=until,
        author=author,
        host=host,
        name=name,
        where=where,
        hidden=hidden,
        min_priority=min_priority,
    )
    return all(check(entry) for check in checks)


def select(entries: Iterable[Entry], *, limit: int | None = None, **filters: Any) -> Entries:
    """The entries that pass the filters of `matches`: highest priority first, then newest; at most `limit`."""
    if limit is not None and limit < 0:
        raise ValueError(f"limit must be 0 or more, got {limit}")
    checks = _checks(**filters)
    found = Entries(entry for entry in entries if all(check(entry) for check in checks))
    found.sort(key=lambda entry: (entry.priority, entry.created, entry.id), reverse=True)
    return found if limit is None else found[:limit]


def _checks(
    *,
    text: str | Iterable[str] | None = None,
    tags: str | Iterable[str] | None = None,
    since: When | None = None,
    until: When | None = None,
    author: str | None = None,
    host: str | None = None,
    name: str | None = None,
    where: Where | None = None,
    hidden: bool = False,
    min_priority: int | None = None,
) -> list[Check]:
    """One test per active filter, cheapest first.

    Tests on the sealed record come before those on tags, notes and priority, which make an entry
    read its journal. A callable `where` runs last: it is the caller's code and may open data files.
    """
    checks: list[Check] = []
    if since is not None:
        start = parse_time(since)
        checks.append(lambda entry: entry.created >= start)
    if until is not None:
        end = _end(until)
        checks.append(lambda entry: entry.created <= end)
    if author is not None:
        wanted_author = author.strip().casefold()
        checks.append(lambda entry: entry.author.casefold() == wanted_author)
    if host is not None:
        wanted_host = host.strip().casefold()
        checks.append(lambda entry: entry.host.casefold() == wanted_host)
    if name is not None:
        fragment = name.strip().casefold()
        checks.append(lambda entry: fragment in entry.name.casefold())
    if isinstance(where, Mapping):
        # A wanted value is reduced to plain JSON types, exactly as the metadata was when it was sealed.
        wanted_meta = {path: value if callable(value) else to_jsonable(value) for path, value in where.items()}
        checks.append(lambda entry: all(_holds(entry.meta, path, value) for path, value in wanted_meta.items()))
    elif where is not None and not callable(where):
        raise TypeError(f"where must be a callable or a mapping of metadata path to value, got {where!r}")
    if not hidden:
        checks.append(lambda entry: entry.priority >= 0)
    if min_priority is not None:
        lowest = min_priority
        checks.append(lambda entry: entry.priority >= lowest)
    if tags is not None:
        present, absent = _tag_sets(tags)
        checks.append(lambda entry: _carries(entry, present, absent))
    words = _words(text)
    if words:
        checks.append(lambda entry: _mentions(entry, words))
    if callable(where):
        predicate = where
        checks.append(lambda entry: bool(predicate(entry)))
    return checks


def _words(text: str | Iterable[str] | None) -> list[str]:
    """The caseless words of a `text` filter; several texts count as the words of all of them."""
    if text is None:
        return []
    pieces = [text] if isinstance(text, str) or not isinstance(text, Iterable) else text
    return [word for piece in pieces for word in str(piece).casefold().split()]


def _end(until: When) -> datetime:
    """The latest creation time that `until` includes: a bare date covers its whole day."""
    day: date | None = None
    if isinstance(until, str):
        try:
            day = date.fromisoformat(until.strip())
        except ValueError:
            day = None  # the text carries a time of day
    elif not isinstance(until, datetime):
        day = until
    if day is None:
        return parse_time(until)
    return parse_time(day + timedelta(days=1)) - timedelta(microseconds=1)


def _holds(meta: Mapping[str, Any], path: str, wanted: Any) -> bool:
    """Does the metadata value at a dotted path equal `wanted`, or satisfy it when it is a predicate?"""
    found = dig(meta, path, _MISSING)
    if found is _MISSING:
        return False
    return bool(wanted(found)) if callable(wanted) else bool(found == wanted)


def _tag_sets(tags: str | Iterable[str]) -> tuple[set[str], set[str]]:
    """(tags that must be present, tags that must be absent); '!x' and '-x' ask for absence."""
    present: set[str] = set()
    absent: set[str] = set()
    for tag in clean_tags(tags):
        if tag[0] in "!-":
            absent.add(tag[1:].strip().casefold())
        else:
            present.add(tag.casefold())
    absent.discard("")
    return present, absent


def _carries(entry: Entry, present: set[str], absent: set[str]) -> bool:
    carried = {tag.casefold() for tag in entry.tags}
    return present <= carried and absent.isdisjoint(carried)


def _mentions(entry: Entry, words: Iterable[str]) -> bool:
    """Is every word found in what the `text` filter looks at: id, name, project, author, tags, notes, metadata?"""
    fields = [entry.id, entry.name, entry.project, entry.author, *entry.tags, entry.notes]
    fields += [f"{key}={value}" for key, value in display.meta_items(entry.meta)]
    searchable = "\n".join(fields).casefold()
    return all(word in searchable for word in words)


def _row(entry: Entry) -> dict[str, Any]:
    """One entry as a flat dict: the common fields, then one 'meta.<dotted path>' item per metadata value."""
    row: dict[str, Any] = {column: getattr(entry, column) for column in COLUMNS}
    row["tags"], row["files"] = list(entry.tags), list(entry.files)
    row.update(flatten(entry.meta, "meta."))
    return row


class Entries(list["Entry"]):
    """A list of entries that shows itself as a table in the terminal and as cards in a notebook."""

    @overload
    def __getitem__(self, index: SupportsIndex) -> Entry: ...
    @overload
    def __getitem__(self, index: slice) -> Entries: ...
    def __getitem__(self, index: SupportsIndex | slice) -> Entry | Entries:
        if isinstance(index, slice):
            return Entries(super().__getitem__(index))
        return super().__getitem__(index)

    def __repr__(self) -> str:
        if not self:
            return "no entries"
        return f"{display.entries_table(self, REPR_ROWS)}\n{len(self)} {'entry' if len(self) == 1 else 'entries'}"

    def _repr_html_(self) -> str:
        return display.entries_html(self)

    def rows(self) -> list[dict[str, Any]]:
        """One flat dict per entry: the common fields plus a 'meta.<dotted path>' item per metadata value."""
        return [_row(entry) for entry in self]

    def frame(self) -> pandas.DataFrame:
        """The rows as a pandas DataFrame, one line per entry (needs pandas)."""
        try:
            import pandas
        except ImportError as error:
            message = "Entries.frame() needs pandas (pip install pandas); rows() gives the same data as plain dicts"
            raise ImportError(message) from error
        return pandas.DataFrame(self.rows(), columns=None if self else list(COLUMNS))

    def gallery(self, path: str | os.PathLike[str] | None = None, open_browser: bool = True) -> Path:
        """Write the entries as a standalone HTML page (default: a new file in the temp folder); return its path."""
        if path is None:
            handle, path = tempfile.mkstemp(prefix="datman-gallery-", suffix=".html")
            os.close(handle)
        page = Path(path).absolute()
        page.write_text(display.gallery_page(self), encoding="utf-8")
        if open_browser:
            webbrowser.open(page.as_uri())
        return page
