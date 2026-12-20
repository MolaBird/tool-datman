"""The store: a local root, an optional remote root, and the operations a project uses on them."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import date, datetime
from os import PathLike
from pathlib import Path
from typing import Any

from . import environment, roots
from ._util import ENTRY_FILE, ID_LENGTH, WORK_DIR, parse_time, shown, warn, whoami
from .config import PROJECT_PATTERN, Config, collect_source, config_path, detect_project, hint_unpinned, load_config
from .draft import Draft
from .entry import Entry
from .errors import AmbiguousId, ConfigError, DatmanError, EntryNotFound, RemoteUnavailable
from .query import Entries, select
from .roots import SyncReport

ALL_PROJECTS = "*"

_REMOTE_RECHECK_SECONDS = 30.0
# Windows refuses paths beyond 260 characters. This is what remains for "<root>/<project>/<month>/<folder>/<file>"
# after leaving room for the working folders and temporary names used while copying.
_PATH_ROOM = 228

Source = str | PathLike[str]
When = str | date | datetime


class Store:
    """Where entries live (a local root and an optional remote root) and who writes them."""

    def __init__(
        self,
        local: Source | None = None,
        remote: Source | None = None,
        *,
        author: str | None = None,
        host: str | None = None,
        project: str | None = None,
        mirror: bool = True,
    ) -> None:
        user, machine = whoami()
        self.local: Path | None = Path(local).expanduser() if local else None
        self.remote: Path | None = Path(remote).expanduser() if remote else None
        self.author: str = author or user
        self.host: str = host or machine
        self.default_project: str | None = project
        self.mirror: bool = mirror
        self._remote_state: tuple[float, bool] | None = None
        self._environment_news: set[str] = set()  # projects whose environment log grew here and not yet on the remote

    @classmethod
    def from_config(cls, config: Config | None = None) -> Store:
        """The store described by the configuration file and environment."""
        config = load_config() if config is None else config
        return cls(
            config.local,
            config.remote,
            author=config.author or None,
            host=config.host or None,
            project=config.project,
            mirror=config.mirror,
        )

    def __repr__(self) -> str:
        remote = str(self.remote) if self.remote else None
        return f"Store(local={str(self.local) if self.local else None!r}, remote={remote!r}, author={self.author!r})"

    # --- roots and projects -------------------------------------------------------------

    def init(self) -> Store:
        """Create and mark the local root, and the remote root if the folder above it exists."""
        roots.init_root(self._local(), author=self.author)
        if self.remote is not None and self.remote.parent.is_dir():
            roots.init_root(self.remote, author=self.author)
            self._remote_state = None
        return self

    def project(self, explicit: str | None = None) -> str:
        """The project to write to: the given one, the store's default, or the one around the working directory."""
        name = explicit or self.default_project
        if not name:
            detected = detect_project()
            if detected is None:
                raise ConfigError(
                    "cannot tell which project this is: work inside a git repository, add a datman.toml "
                    'containing project = "name", or pass project="name"'
                )
            name = detected[0]
        if not PROJECT_PATTERN.fullmatch(name):
            raise ConfigError(f"{name!r} is not a usable project name (letters, digits, '.', '_', '-')")
        return name

    def remote_ready(self) -> bool:
        """True when a remote root is configured, reachable and initialised. Re-checked every 30 seconds."""
        if self.remote is None:
            return False
        if self._remote_state is None or time.monotonic() - self._remote_state[0] > _REMOTE_RECHECK_SECONDS:
            try:
                ready = roots.is_root(self.remote)
            except OSError:
                ready = False
            self._remote_state = (time.monotonic(), ready)
        return self._remote_state[1]

    # --- writing ------------------------------------------------------------------------

    def new(
        self,
        name: str,
        *,
        meta: Mapping[str, Any] | None = None,
        tags: str | Iterable[str] = (),
        notes: str = "",
        priority: int = 0,
        project: str | None = None,
        created: When | None = None,
    ) -> Draft:
        """Start an entry. Write files below `draft.data`, then `seal()` it (or use it in a `with` block).

        `created` backdates the entry, for data that was recorded before it was saved here.
        """
        local = self._writable_local()
        if not (project or self.default_project):
            hint_unpinned()
        project = self.project(project)
        source = collect_source()
        try:  # best effort, like all provenance
            if environment.record(local / project, self.host):
                self._environment_news.add(project)
            source["environment"] = environment.fingerprint()
        except Exception:
            source["environment"] = None
        draft = Draft.create(
            roots.drafts_dir(local, project),
            name=name,
            project=project,
            author=self.author,
            host=self.host,
            meta=meta,
            tags=tags,
            notes=notes,
            priority=priority,
            source=source,
            created=parse_time(created) if created is not None else None,
        )
        return self._attach(draft)

    def save(
        self,
        name: str,
        data: Mapping[str, Any] | None = None,
        *,
        files: Source | Iterable[Source] | Mapping[str, Source] | None = None,
        meta: Mapping[str, Any] | None = None,
        tags: str | Iterable[str] = (),
        notes: str = "",
        priority: int = 0,
        preview: Any = None,
        project: str | None = None,
        created: When | None = None,
    ) -> Entry:
        """Save an entry in one call.

        `data` maps file names to objects (written by extension, see `Draft.put`); `files` names
        existing files or folders to copy in, optionally as a mapping of new name to source.
        If anything fails, the files written up to then are kept as a draft (`datman drafts`).
        """
        with self.new(
            name, meta=meta, tags=tags, notes=notes, priority=priority, project=project, created=created
        ) as draft:
            for file_name, content in (data or {}).items():
                draft.put(file_name, content)
            for source, new_name in _sources(files):
                draft.add(source, new_name)
            if preview is not None:
                draft.preview(preview)
        return draft.seal()  # sealed where the block ended: this only hands back the entry

    def drafts(self, *, project: str | None = None) -> list[Draft]:
        """Entries that were started but never sealed, oldest first."""
        base = self._local() / WORK_DIR / "drafts"
        scope = self._scope(project)
        found: list[Draft] = []
        if not base.is_dir():
            return found
        for project_dir in sorted(base.iterdir()):
            if not project_dir.is_dir() or (scope and project_dir.name != scope):
                continue
            for folder in sorted(project_dir.iterdir()):
                try:
                    found.append(self._attach(Draft.open(folder)))
                except (OSError, ValueError, DatmanError):
                    continue  # not a draft folder
        return found

    # --- reading ------------------------------------------------------------------------

    def get(self, ident: str | Entry, *, project: str | None = None) -> Entry:
        """The entry with this id, unique id prefix, or folder name. Looks locally first, then on the remote."""
        if isinstance(ident, Entry):
            return ident
        ident = str(ident).strip()
        if len(ident) < 4:
            raise EntryNotFound(f"{ident!r} is too short: give at least the first 4 characters of the id")
        scope = self._scope(project)
        for location, root in self._roots("all", strict=False):
            for where in dict.fromkeys((scope, None)):  # the current project first, then everywhere
                folders = roots.find_folders(root, ident, where)
                if len(folders) == 1:
                    return self._entry(folders[0], location)
                if len(folders) > 1:
                    shown = ", ".join(folder.name for folder in folders[:5]) + (", ..." if len(folders) > 5 else "")
                    raise AmbiguousId(f"{ident!r} matches {len(folders)} entries ({shown}): give more characters")
        raise EntryNotFound(f"no entry matches {ident!r}")

    def last(self, *, project: str | None = None) -> Entry | None:
        """The newest entry that is not hidden, or None."""
        local = self._local()
        scope = self._scope(project)
        newest: Entry | None = None
        for name in [scope] if scope else roots.list_projects(local):
            for entry in self._entries(local, "local", name):
                if entry.priority >= 0:
                    if newest is None or entry.created > newest.created:
                        newest = entry
                    break
        return newest

    def find(
        self,
        text: str | None = None,
        *,
        project: str | None = None,
        tags: str | Iterable[str] | None = None,
        since: When | None = None,
        until: When | None = None,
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

        Hidden entries (priority below 0) are left out unless `hidden=True`. `root` chooses where to
        look: "local" (fast; complete once `sync` has pulled stubs), "remote", or "all".

        With `fuzzy=True` a word of `text` also counts when it is punctuated differently ("r3c2" for
        "R3-C2") or mistyped: one error in a word of 4 to 7 letters, two in a longer one, none in a
        word with a digit. Among entries of the same priority the more literal matches come first.
        """
        found = self._scan(
            self._scope(project),
            root,
            since=parse_time(since) if since is not None else None,
            until=parse_time(until) if until is not None else None,
        )
        return select(
            found,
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
            limit=limit,
            fuzzy=fuzzy,
        )

    # --- keeping the roots in step ------------------------------------------------------

    def sync(
        self,
        *,
        project: str | None = None,
        pull: str = "stubs",
        deep: bool = False,
        on_event: Callable[[str, str], None] | None = None,
    ) -> SyncReport:
        """Bring local and remote in step: push new entries, pull stubs of foreign ones, merge journals.

        Covers every project unless one is given.
        """
        local = self._writable_local()
        self._require_remote()
        scope = None if project in (None, ALL_PROJECTS) else self.project(project)
        return roots.sync_roots(
            local, self.remote, projects=[scope] if scope else None, pull=pull, deep=deep, on_event=on_event
        )

    def fetch(self, ident: str | Entry, *, project: str | None = None) -> Entry:
        """Bring an entry's data files to the local root (completes a stub, or copies a remote-only entry)."""
        entry = self.get(ident, project=project)
        if entry.location == "local" and entry.complete:
            return entry
        local = self._writable_local()
        self._require_remote()
        source = roots.entry_folder(self.remote, entry.project, entry.folder.name)
        if not (source / ENTRY_FILE).is_file():
            raise EntryNotFound(f"{entry.id} has no copy on the remote to fetch from")
        return self._entry(roots.copy_entry(source, local), "local")

    def verify(self, *, project: str | None = None, root: str = "local", deep: bool = True) -> dict[str, list[str]]:
        """Check entries against their checksums. Returns the problems found, by entry id (empty when all is sound)."""
        scope = self._scope(project)
        chosen = self._roots(root, strict=True)
        problems: dict[str, list[str]] = {}
        for location, base in chosen:
            prefix = f"[{location}] " if len(chosen) > 1 else ""
            for name in [scope] if scope else roots.list_projects(base):
                for folder in roots.iter_entry_folders(base, name):
                    try:
                        found = Entry(folder).verify(deep=deep)
                    except (OSError, ValueError, DatmanError) as error:
                        found = [f"cannot be read: {error}"]
                    if found:
                        problems.setdefault(folder.name[:ID_LENGTH], []).extend(prefix + problem for problem in found)
        return problems

    def status(self) -> dict[str, Any]:
        """A summary of the configuration and of what is stored."""
        local_ready = self.local is not None and roots.is_root(self.local)
        remote_ready = self.remote_ready()
        counts: dict[str, int] = {}
        unsynced: int | None = 0 if remote_ready else None
        if local_ready:
            for name in roots.list_projects(self.local):
                counts[name] = 0
                for month in roots.list_months(self.local, name):
                    here = roots.list_entries(self.local, name, month)
                    counts[name] += len(here)
                    if remote_ready:
                        unsynced += len(here.keys() - roots.list_entries(self.remote, name, month).keys())
        detected = self.default_project or (detect_project() or (None, None))[0]
        return {
            "config": str(config_path()),
            "author": self.author,
            "host": self.host,
            "local": str(self.local) if self.local else None,
            "local_ready": local_ready,
            "remote": str(self.remote) if self.remote else None,
            "remote_ready": remote_ready,
            "mirror": self.mirror,
            "project": detected,
            "entries": counts,
            "drafts": len(self.drafts(project=ALL_PROJECTS)) if local_ready else 0,
            "unsynced": unsynced,
        }

    # --- internals ----------------------------------------------------------------------

    def _local(self) -> Path:
        if self.local is None:
            raise ConfigError("no local data folder is configured: run `datman setup`")
        return self.local

    def _writable_local(self) -> Path:
        local = self._local()
        roots.require_root(local)
        return local

    def _require_remote(self) -> None:
        if self.remote is None:
            raise RemoteUnavailable("no remote data folder is configured: run `datman setup`")
        self._remote_state = None  # ask again rather than trust an old answer
        if not self.remote_ready():
            raise RemoteUnavailable(f"{shown(self.remote)} cannot be reached or is not set up (run `datman setup`)")

    def _scope(self, project: str | None) -> str | None:
        """The project a read is limited to; None means every project."""
        if project == ALL_PROJECTS:
            return None
        if project:
            return self.project(project)
        if self.default_project:
            return self.default_project
        detected = detect_project()
        return detected[0] if detected else None

    def _roots(self, which: str, *, strict: bool) -> list[tuple[str, Path]]:
        """The (location, root) pairs a read covers. With `strict`, an unreachable remote is an error."""
        if which not in ("local", "remote", "all"):
            raise ValueError(f'root must be "local", "remote" or "all", not {which!r}')
        chosen: list[tuple[str, Path]] = []
        if which in ("local", "all") and self.local is not None and self.local.is_dir():
            chosen.append(("local", self.local))
        if which in ("remote", "all"):
            if self.remote_ready():
                chosen.append(("remote", self.remote))
            elif strict or which == "remote":
                raise RemoteUnavailable(f"the remote {shown(self.remote)} cannot be reached or is not set up")
        if which == "local" and not chosen:
            self._local()  # raises when nothing is configured
        return chosen

    def _entry(self, folder: Path, location: str) -> Entry:
        """An entry whose other copy (on the opposite root) is looked up only when it is needed."""
        twin_root = self.remote if location == "local" else self.local

        def mirrors() -> list[Path]:
            if twin_root is None or (location == "local" and not self.remote_ready()):
                return []
            twin = roots.entry_folder(twin_root, folder.parent.parent.name, folder.name)
            try:
                return [twin] if (twin / ENTRY_FILE).is_file() else []
            except OSError:
                return []

        return Entry(folder, mirrors=mirrors, author=self.author, host=self.host, location=location)

    def _entries(
        self,
        root: Path,
        location: str,
        project: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> Iterator[Entry]:
        """Entries of one project in one root, newest first. Unreadable folders are reported and skipped."""
        for folder in roots.iter_entry_folders(root, project, since=since, until=until):
            try:
                yield self._entry(folder, location)
            except (OSError, ValueError, DatmanError) as error:
                warn(f"skipping unreadable entry {shown(folder)}: {error}")

    def _scan(
        self, scope: str | None, which: str, since: datetime | None = None, until: datetime | None = None
    ) -> Iterator[Entry]:
        """Every entry in scope, each id once (the local copy wins over the remote one)."""
        seen: set[str] = set()
        for location, root in self._roots(which, strict=False):
            for name in [scope] if scope else roots.list_projects(root):
                for entry in self._entries(root, location, name, since, until):
                    if entry.id not in seen:
                        seen.add(entry.id)
                        yield entry

    def _attach(self, draft: Draft) -> Draft:
        """Tell a draft where it goes when sealed and what happens next."""
        local = self._local()
        draft.destination = roots.month_dir(local, draft.project, draft.id)
        draft.on_sealed = self._sealed
        draft.path_budget = _PATH_ROOM - max(len(str(root)) for root in (local, self.remote) if root is not None)
        return draft

    def _sealed(self, folder: Path) -> Entry:
        """Runs once a sealed folder is in place: mirror it to the remote, hand back the entry."""
        if self.mirror and self.remote is not None:
            try:
                if not self.remote_ready():
                    raise RemoteUnavailable(f"{shown(self.remote)} cannot be reached or is not set up")
                roots.copy_entry(folder, self.remote)
                project = folder.parent.parent.name
                if project in self._environment_news:
                    environment.reconcile(folder.parent.parent, self.remote / project)
                    self._environment_news.discard(project)
            except (OSError, DatmanError) as error:
                self._remote_state = None
                warn(f"saved on this computer only; the remote copy is pending ({error}). `datman sync` will catch up.")
        return self._entry(folder, "local")


def _sources(files: Source | Iterable[Source] | Mapping[str, Source] | None) -> list[tuple[Path, str | None]]:
    """Normalise the `files` argument of `save` to (source path, new name or None) pairs."""
    if files is None:
        return []
    if isinstance(files, (str, PathLike)):
        return [(Path(files), None)]
    if isinstance(files, Mapping):
        return [(Path(source), str(name)) for name, source in files.items()]
    return [(Path(source), None) for source in files]
