"""What the GUI knows about the entries on this computer, kept in memory and in step with the data folder.

Reading every record and journal takes seconds once a store has grown. The index does it once and then
only looks at the folder listings: datman stamps an entry folder whenever its journal changes
(`journal.stamp`), so one directory listing per month shows which entries are new or changed.
"""

from __future__ import annotations

import os
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .. import roots
from .._store import Store
from .._util import ID_LENGTH, shown
from ..entry import Entry
from ..errors import EntryNotFound
from ..query import _searchable

STALE_AFTER = 1.5  # seconds a listing is trusted at least before the folders are looked at again
LOOK_SHARE = 20  # a look that took t seconds is trusted for 20 t: looking costs a twentieth of one processor at most
AT_ONCE = 1000  # entries read before they are handed on: a large store shows up piece by piece
READERS = 16  # a cold disk answers slowly, one file at a time: many are asked at once
PATIENCE = 0.3  # seconds a question waits for a look that is under way
RETRIED = 50  # unreadable folders that every look tries again; beyond that they wait for a change of their folder

Listed = tuple[str, int]  # the path of an entry folder and its time: what a look compares


class Index:
    """Every entry of the local root, by id. Safe to use from several threads."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.version = 0  # grows whenever an entry appeared, changed or went: pages ask for it to know when to reload
        self.problem: str | None = None  # why there is nothing to show
        # (entries read, entries to read) while many are being read; (0, 0) until the first look is done
        self.reading: tuple[int, int] | None = (0, 0)
        self.pause = STALE_AFTER  # seconds until the next look is worth it
        self._entries: dict[str, Entry] = {}
        self._seen: dict[str, Listed] = {}  # as last listed, readable or not
        self._looked = float("-inf")
        self._lock = threading.RLock()  # guards the two dictionaries
        self._looking = threading.Lock()  # one look at a time
        self._readers: ThreadPoolExecutor | None = None

    # --- keeping in step --------------------------------------------------------------------

    def refresh(self, force: bool = False) -> int:
        """Look at the folder listings, read what is new or changed, and return the version.

        A look is skipped while the last one is fresh. While another thread is looking, `force`
        waits for it to finish; without it the version of the moment is returned after a short wait.
        """
        if not force and time.monotonic() - self._looked < self.pause:
            return self.version
        if not self._looking.acquire(timeout=-1 if force else PATIENCE):
            return self.version
        try:
            if force or time.monotonic() - self._looked >= self.pause:
                self._look()
            return self.version
        finally:
            self._looking.release()

    def _look(self) -> None:
        began = time.monotonic()
        listed = self._listing()
        self.pause = max(STALE_AFTER, LOOK_SHARE * (time.monotonic() - began))
        if listed is None:  # the folder did not answer this time: what is known stays
            self._done_reading()
            self._looked = time.monotonic()
            return
        with self._lock:
            todo = [(ident, found) for ident, found in listed.items() if self._seen.get(ident) != found]
            unread = self._seen.keys() - self._entries.keys()
            if len(unread) <= RETRIED:  # a folder that was half written may be whole now; its listing need not tell
                todo += [(ident, listed[ident]) for ident in sorted(unread) if self._seen.get(ident) == listed.get(ident)]
            gone = self._seen.keys() - listed.keys()
            for ident in gone:
                self._entries.pop(ident, None)
                del self._seen[ident]
            if gone:
                self.version += 1
        many = len(todo) > AT_ONCE
        for start in range(0, len(todo), AT_ONCE):
            if many:
                self.reading = (start, len(todo))
            part = todo[start : start + AT_ONCE]
            entries = self._read_all([path for _ident, (path, _stamp) in part])
            with self._lock:
                changed = False
                for (ident, found), entry in zip(part, entries, strict=True):
                    if entry is not None and entry.id != ident:
                        entry = None  # a record that does not belong into this folder
                    changed = changed or entry is not None or self._seen.get(ident) != found
                    self._seen[ident] = found
                    if entry is None:
                        self._entries.pop(ident, None)  # half written or damaged
                    else:
                        self._entries[entry.id] = entry
                if start + AT_ONCE >= len(todo):
                    self.reading = None  # before the version grows: whoever asks because of it sees the reading done
                self.version += changed  # trying an unreadable folder once more in vain is no change
        self._done_reading()
        self._looked = time.monotonic()

    def _done_reading(self) -> None:
        """A look ends that found nothing to read: if a page was told "reading", it is told that this is over."""
        with self._lock:
            if self.reading is not None:
                self.reading = None
                self.version += 1

    def _read_all(self, paths: list[str]) -> list[Entry | None]:
        if len(paths) < 2 * READERS:
            return [self._read(path) for path in paths]
        if self._readers is None:
            self._readers = ThreadPoolExecutor(READERS, thread_name_prefix="datman-gui-read")
        return list(self._readers.map(self._read, paths))

    def _read(self, path: str) -> Entry | None:
        try:
            entry = self.store._entry(Path(path), "local")
            _searchable(entry)  # the journal is read and the text for searching put together now, not in the first search
            return entry
        except Exception:  # whatever is wrong with one folder, the others are shown: `datman verify` tells what
            return None

    def _listing(self) -> dict[str, Listed] | None:
        """Every entry folder of the local root as id -> (path, folder time), from one listing per month folder.

        None when the folder could not be listed this time.
        """
        local = self.store.local
        self.problem = None
        if local is None:
            self.problem = "No data folder is configured on this computer. Run `datman setup` in a terminal."
            return {}
        listed: dict[str, Listed] = {}
        try:
            if not roots.is_root(local):
                self.problem = f"{shown(local)} is not set up as a datman data folder. Run `datman setup` in a terminal."
                return {}
            for project in roots.list_projects(local):
                for month in roots.list_months(local, project):
                    with os.scandir(os.path.join(local, project, month)) as items:
                        found = [(item.name, item.path, item.stat().st_mtime_ns) for item in items if item.is_dir()]
                    for name, path, stamp in sorted(found):
                        if roots.is_entry_folder_name(name):
                            listed.setdefault(name[:ID_LENGTH], (path, stamp))
        except OSError as error:
            self.problem = f"The data folder {shown(local)} cannot be read: {error}"
            return None
        return listed

    def touched(self, entries: list[Entry]) -> None:
        """Entries this process has just changed: what is cached of them is dropped and the version grows."""
        with self._lock:
            for entry in entries:
                entry.refresh()
                self._entries[entry.id] = entry
                seen = self._seen.get(entry.id)
                try:
                    self._seen[entry.id] = (seen[0] if seen else str(entry.folder), entry.folder.stat().st_mtime_ns)
                except OSError:
                    self._seen.pop(entry.id, None)
            self.version += 1

    # --- reading ----------------------------------------------------------------------------

    def entries(self) -> list[Entry]:
        with self._lock:
            return list(self._entries.values())

    def get(self, ident: str) -> Entry:
        with self._lock:
            entry = self._entries.get(ident)
        if entry is None:
            raise EntryNotFound(f"no entry {ident!r} on this computer")
        return entry

    def projects(self) -> list[tuple[str, int]]:
        """Projects with the number of their entries, by name."""
        counts = Counter(entry.project for entry in self.entries())
        return sorted(counts.items())

    def tags(self) -> list[str]:
        """Every tag in use, for completion."""
        return sorted({tag for entry in self.entries() for tag in entry.tags}, key=str.casefold)

    def describe(self) -> dict[str, Any]:
        store = self.store
        return {
            "index": self.version,
            "problem": self.problem,
            "reading": self.reading,
            "total": len(self._entries),
            "unreadable": len(self._seen) - len(self._entries) if self.reading is None else 0,
            "projects": self.projects(),
            "author": store.author,
            "host": store.host,
            "local": shown(store.local) if store.local else None,
            "remote": shown(store.remote) if store.remote else None,
        }
