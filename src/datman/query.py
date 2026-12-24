"""Filtering and sorting of entries, and `Entries`: the list that search results come in.

Works on entry-like objects through the documented `Entry` members only. Results are ordered by
priority (highest first), then by creation time (newest first). In a fuzzy search, entries of the
same priority are ordered by how literally they hold the words, before their age.
"""

from __future__ import annotations

import os
import re
import tempfile
import webbrowser
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, SupportsIndex, overload

from . import display
from ._util import clean_tags, dig, flatten, parse_time, to_jsonable
from .errors import DatmanError

if TYPE_CHECKING:  # for annotations only: nothing here needs more than the documented Entry members
    import pandas

    from .entry import Entry

When = str | date | datetime
Where = Callable[["Entry"], Any] | Mapping[str, Any]
Check = Callable[["Entry"], bool]

COLUMNS = ("id", "name", "project", "created", "author", "host", "tags", "priority", "notes", "size", "files")
REPR_ROWS = 50  # entries a result shows of itself in the terminal

_MISSING: Any = object()
_TOKEN = re.compile(r"\d+\.\d+|[^\W_]+|\n")  # a decimal number, a run of letters and digits, or a line end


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
    fuzzy: bool = False,
) -> bool:
    """True if the entry passes every given filter."""
    checks, _distances = _checks(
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
        fuzzy=fuzzy,
    )
    return all(check(entry) for check in checks)


def select(entries: Iterable[Entry], *, limit: int | None = None, **filters: Any) -> Entries:
    """The entries that pass the filters of `matches`: highest priority first, then newest; at most `limit`.

    With `fuzzy=True`, entries of the same priority that hold the words of `text` more literally come first.
    """
    if limit is not None and limit < 0:
        raise ValueError(f"limit must be 0 or more, got {limit}")
    checks, distances = _checks(**filters)
    found = Entries(entry for entry in entries if all(check(entry) for check in checks))
    found.sort(key=lambda entry: (entry.priority, -distances.get(entry.id, 0), entry.created, entry.id), reverse=True)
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
    fuzzy: bool = False,
) -> tuple[list[Check], dict[str, int]]:
    """One test per active filter, cheapest first, and the distances a fuzzy `text` test notes down (entry id -> distance).

    Tests on the sealed record come before those on the name, tags, notes and priority, which make
    an entry read its journal. A callable `where` runs last: it is the caller's code and may open data files.
    """
    checks: list[Check] = []
    distances: dict[str, int] = {}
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
    if words and fuzzy:
        loosely = _Fuzzy(words)

        def comes_close(entry: Entry) -> bool:
            distance = loosely.distance(_searchable(entry))
            if distance is not None:
                distances[entry.id] = distance
            return distance is not None

        checks.append(comes_close)
    elif words:
        checks.append(lambda entry: _mentions(entry, words))
    if callable(where):
        predicate = where
        checks.append(lambda entry: bool(predicate(entry)))
    return checks, distances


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


def _searchable(entry: Entry) -> str:
    """What the `text` filter looks at, caseless: the id, then name, project, author, tags, notes and metadata, one per line.

    An entry keeps the text for as long as its name, tags and notes stay as they are: a program that
    holds its entries, as the GUI does, puts it together once and not for every search.
    """
    state = entry._effective() if hasattr(entry, "_effective") else None
    kept = getattr(entry, "_searched", None)
    if kept is not None and state is not None and kept[0] is state:
        return kept[1]
    fields = [entry.id, entry.name, entry.project, entry.author, *entry.tags, entry.notes]
    sealed_as = str(entry.record.get("name", ""))
    if sealed_as != entry.name:  # a renamed entry is still found by the name its folder carries
        fields.append(sealed_as)
    fields += [f"{key}={value}" for key, value in display.meta_items(entry.meta)]
    text = "\n".join(fields).casefold()
    if state is not None:
        entry._searched = (state, text)
    return text


def _mentions(entry: Entry, words: Iterable[str]) -> bool:
    """Is every word found literally in the searchable text of the entry?"""
    searchable = _searchable(entry)
    return all(word in searchable for word in words)


def _typo_limit(word: str) -> int:
    """Typing errors a fuzzy search forgives in a word: none below 4 letters or with a digit in it, one below 8 letters, else two."""
    if len(word) < 4 or any(letter.isdigit() for letter in word):
        return 0
    return 1 if len(word) < 8 else 2


def _typos(word: str, token: str, limit: int) -> int:
    """Edits (a letter missing, added or wrong, two neighbours swapped) that turn `word` into a beginning of `token`.

    Counting stops above `limit`, which is reported as `limit + 1`.
    """
    if len(token) < len(word) - limit:
        return limit + 1
    token = token[: len(word) + limit]  # a longer beginning cannot be any closer
    two_up: list[int] = []
    above = list(range(len(token) + 1))
    for i, letter in enumerate(word, 1):
        row = [i]
        for j, other in enumerate(token, 1):
            edits = min(above[j] + 1, row[j - 1] + 1, above[j - 1] + (letter != other))
            if i > 1 and j > 1 and letter == token[j - 2] and word[i - 2] == other:
                edits = min(edits, two_up[j - 2] + 1)
            row.append(edits)
        if min(row) > limit:
            return limit + 1
        two_up, above = above, row
    return min(above)


class _Fuzzy:
    """Tells how loosely a text holds the words of a query.

    Per word: 0 when it is there literally; 1 when it is there once punctuation and spaces are left
    out on both sides ("r3c2" for "R3-C2"), within one line, from the beginning of a word on, and
    with decimal numbers kept whole; 2 or 3 when a word of the text begins with it apart from one or
    two typing errors (`_typo_limit`; an error in the first letter counts twice). A query word
    without a letter, a number, is only ever taken literally. The first line of a text is its entry
    id, where typing errors are not looked for: its last part is random letters. What a word of a
    text did for a query word is remembered, so a scan compares each distinct word only once.
    """

    def __init__(self, words: Sequence[str]) -> None:
        self._words: list[tuple[str, str, int, dict[str, int]]] = []
        for word in words:
            plain = "".join(_TOKEN.findall(word))
            if not any(letter.isalpha() for letter in plain):
                plain = ""  # a number: "155" must not find the time 15:52
            self._words.append((word, plain, _typo_limit(plain), {}))

    def distance(self, text: str) -> int | None:
        """The sum over the query words for a caseless text; None if one of them is nowhere near it."""
        total = 0
        tokens: list[str] | None = None
        squeezed = ""
        for word, plain, limit, known in self._words:
            if word in text:
                continue
            if tokens is None:
                tokens = _TOKEN.findall(text)
                squeezed = "".join(tokens)  # the line ends stay, so nothing is found across two fields
            if len(plain) > 2 and plain in squeezed and _begins_a_word(plain, tokens):
                total += 1
                continue
            closest = limit + 1
            past_id = tokens.index("\n") + 1 if limit and "\n" in tokens else len(tokens)
            for token in tokens[past_id:]:
                typos = known.get(token)
                if typos is None:
                    typos = known[token] = _misspelled(plain, token, limit)
                if typos < closest:
                    closest = typos
            if closest > limit:
                return None
            total += 1 + closest
        return total


def _begins_a_word(plain: str, tokens: Sequence[str]) -> bool:
    """Is `plain` found in the tokens run together, starting where one of them starts?"""
    return any(
        token[0] == plain[0] and "".join(tokens[index : index + len(plain)]).startswith(plain)
        for index, token in enumerate(tokens)
    )


def _misspelled(word: str, token: str, limit: int) -> int:
    """`_typos`, with an error in the first letter counted twice."""
    if token[0] == word[0]:
        return _typos(word, token, limit)
    return _typos(word, token, limit - 1) + 1 if limit > 1 else limit + 1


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

    # --- the same change to every entry ----------------------------------------------------

    def tag(self, *tags: str) -> Entries:
        """Add tags to every entry."""
        return self._each(lambda entry: entry.tag(*tags))

    def untag(self, *tags: str) -> Entries:
        """Remove tags from every entry."""
        return self._each(lambda entry: entry.untag(*tags))

    def set_priority(self, level: int) -> Entries:
        """Set the priority of every entry."""
        return self._each(lambda entry: entry.set_priority(level))

    def star(self) -> Entries:
        """Mark every entry as important (priority 1)."""
        return self.set_priority(1)

    def hide(self) -> Entries:
        """Mark every entry as abandoned (priority -1)."""
        return self.set_priority(-1)

    def note(self, text: str) -> Entries:
        """Add the same note to every entry."""
        return self._each(lambda entry: entry.note(text))

    def _each(self, change: Callable[[Entry], Any]) -> Entries:
        """Apply `change` to every entry; one that cannot be changed does not keep the others from it."""
        failed: list[str] = []
        for entry in self:
            try:
                change(entry)
            except (DatmanError, OSError) as error:
                failed.append(f"{entry.id}: {error}")
        if failed:
            raise DatmanError(f"{len(failed)} of {len(self)} entries were not changed:\n  " + "\n  ".join(failed))
        return self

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
