# datman design

The reference for the on-disk format and the module contracts. The format (section 2) is permanent:
entries written today must stay readable forever, so change it only by adding optional fields.

## 1. Concepts

| Term | Meaning |
| --- | --- |
| **Root** | A directory that holds data. Each computer has a *local* root; all computers share one *remote* root (a backed-up network drive). Both have the same layout. |
| **Project** | Top-level folder of a root, named after the research project (default: the git repository folder name, e.g. `exp-cavity_scan`). |
| **Entry** | One folder = one saved dataset: raw data, metadata, notes, preview. **Sealed** when saved and never modified afterwards. |
| **Draft** | An entry that is still being written. Lives only in the local root. |
| **Journal** | Notes, tag changes and priority changes made after sealing. Appended to `journal.jsonl` inside the entry; never rewritten in place. |
| **Priority** | A whole number per entry. Above 0: important, sorted to the front. 0: normal. Below 0: abandoned, hidden from searches unless asked for. Changed through the journal. |
| **Stub** | A local copy of an entry without its data files (record + preview + journal), so that every computer can search everything. |

Design rules: the entry folders are the only source of truth (no database); everything else is
derived and rebuildable. Nothing is ever overwritten: sealing writes once, journals only grow,
copies are verified against checksums and never replace differing content. The package has no
runtime dependencies (numpy, pandas, matplotlib are used through duck typing when present).

## 2. On-disk format (version 1)

```
<root>/
  datman.json                         root marker
  .datman/                            tool-owned working area
    drafts/<project>/<folder>/        unsealed drafts (local root only)
    incoming/<folder>.<hex>/          copies in flight; renamed into place once verified
  <project>/
    <YYYY-MM>/                        month in which the entry was created
      <id>[_<slug>]/                  one entry
        entry.json                    sealed record (written once)
        preview.<ext>                 optional preview image
        data/                         raw data files: any format, any depth
        journal.jsonl                 optional, append-only annotations
```

**Root marker** `datman.json`: `{"datman_root": 1, "created": "<iso>", "by": "<author>"}`. Writing to
a root requires the marker, which guards against a mistyped path or an unmounted drive.

**Entry id** `YYYYMMDD-HHMMSS-xxxx`: local creation time plus four random characters from
`0123456789abcdefghjkmnpqrstvwxyz`. Always 20 characters, unique across computers, sorts by time.

**Entry folder** `<id>_<slug>`, or `<id>` when the name yields no slug. The slug is the entry name
reduced to `[A-Za-z0-9._-]`, at most 40 characters. The id is `folder[:20]`. The month folder is
derived from the id (`2026-12` for `202612...`), so an id alone locates its folder inside a project.

**Project names** match `[A-Za-z0-9][A-Za-z0-9._-]*`.

### entry.json

```json
{
  "datman": 1,
  "id": "20261216-215806-k3f9",
  "name": "test-device",
  "project": "exp-cavity_scan",
  "created": "2026-12-16T21:58:06-07:00",
  "sealed": "2026-12-16T22:00:31-07:00",
  "author": "Ruiheng Yin",
  "host": "XIAOXIN",
  "tags": ["manual"],
  "priority": 0,
  "notes": "current tuned by hand",
  "meta": {"lockin": {"time_constant_s": 0.3}, "points": 41},
  "source": {"repo": "https://github.com/user/exp-cavity_scan", "commit": "3f2a9c1...", "dirty": true,
             "script": "cavity_scan.ipynb", "python": "3.12.10", "datman": "0.1.0", "platform": "Windows-11"},
  "preview": "preview.png",
  "files": {
    "data/scan.csv": {"size": 18234, "sha256": "<64 hex>"},
    "preview.png": {"size": 83211, "sha256": "<64 hex>"}
  },
  "seal": "sha256:<64 hex>"
}
```

- Keys appear in exactly this order. `tags` is sorted and unique. `notes` is `""` when absent.
  `preview` is the preview file name or `null`. `meta` is project-specific and free-form.
- `files` maps POSIX relative paths to size and SHA-256, sorted by path. It lists every file in the
  folder at sealing time except `entry.json` and `journal.jsonl`. Files that the operating system
  drops into folders on its own (`Thumbs.db`, `desktop.ini`, `.DS_Store`) never count as part of an
  entry: they are not listed, not copied and not reported.
- `seal` is `"sha256:" + sha256(canonical JSON of the record without "seal")`, where canonical JSON
  is `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`
  encoded as UTF-8 (`_util.seal_of`). The seal covers the checksums, so it fingerprints the entry.
- All values are plain JSON (`_util.to_jsonable`): non-finite floats are `null`.
- Times are ISO-8601 with UTC offset, seconds precision.
- After sealing, every file except `journal.jsonl` is set read-only.

### journal.jsonl

One JSON object per line, UTF-8, `\n` line ends. Each event has `at` (ISO time with milliseconds),
`by`, `host` and exactly one action: `note` (text), `tag` (text), `untag` (text) or `priority`
(integer). Readers skip lines they cannot parse and ignore unknown actions. The effective state
of an entry is its record with all events applied in time order (`journal.fold`): tags are added
and removed, notes accumulate after the sealed note, the last priority wins.

Copies of an entry are reconciled by taking the union of their events (`journal.reconcile`).

### Folder stamp

After any change, the modification time of the entry folder is set explicitly (`journal.stamp`) to
a value that follows from the entry alone (`journal.stamp_ns`):

- its whole seconds are the time of the latest change: `sealed`, or the newest journal event;
- its microseconds are 0 while there is no journal, and `1 + crc32(journal) % 999999` otherwise,
  the journal being the canonical JSON of its events in time order, joined by `\n`.

Copies therefore show the same folder time exactly when they hold the same events, on every root,
and a sync can tell from one directory listing which journals need merging, even when two changes
fall into the same second. The stamp is a hint only: a file system that rounds directory times
makes a sync look more often than it needs to, and `deep` sync ignores the stamp altogether.

## 3. Behaviour

### Saving

1. `Store.new()` creates a draft folder `<local>/.datman/drafts/<project>/<folder>/` containing
   `data/` and `draft.json` (the header: every record field known so far).
2. The caller writes files below `data/` with any library, and may set a preview.
3. `Draft.seal()`:
   1. normalise metadata; refuse links, a `journal.jsonl` of the draft's own and files left by a
      write that was cut off; check that file names are portable and paths short enough;
   2. hash every file, build the record, compute the seal, write `entry.json` atomically;
   3. delete `draft.json`, set files read-only;
   4. rename the folder to `<local>/<project>/<YYYY-MM>/<folder>` (atomic, same volume), stamp it;
   5. call the `on_sealed` hook (the store mirrors the entry to the remote) and return the `Entry`.
4. A failure before step 4 leaves the draft in place; nothing half-written ever appears among the
   entries. `seal()` can simply be called again.

A `with store.new(...) as draft:` block seals on normal exit. If the block raises, the draft is
kept (data already written is not lost; a draft without any file is dropped) and the exception
propagates. `Store.save` is such a block, so a save that fails half-way keeps what it had written.

`put` and `add` write under a temporary name (`.<8 hex>.<name>`) and rename when the file is
complete, so a file that carries its final name is whole.

### Mirroring and sync

`roots.copy_entry(source_folder, target_root, stub=False)` replicates one entry:

1. read the source record; refuse if its seal does not match (`IntegrityError`);
2. if the target folder exists: its seal must be equal (`ConflictError` otherwise); unless `stub`,
   fetch each missing file under `<name>.<4 hex>.tmp` and rename it once its checksum is right;
   reconcile journals; done;
3. otherwise copy into `<target>/.datman/incoming/<folder>.<hex>/`; every manifest file must
   arrive with the recorded size and SHA-256 (hash of the stream read from the source), and the
   copied `entry.json` must reproduce the seal; set files read-only;
4. rename into `<target>/<project>/<YYYY-MM>/<folder>` and stamp it.

A stub copies only `entry.json`, the preview and the journal.

`roots.sync_roots(local, remote, projects=None, pull="stubs", deep=False)` walks both roots month by
month using directory listings only:

- entry only local and complete: push it (`copy_entry` to remote);
- entry only remote: pull a stub (`pull="stubs"`), the full entry (`"full"`) or nothing (`"none"`);
- entry on both: reconcile journals when the folder stamps differ, or always when `deep` (which
  also compares the seals and reports a conflict if they differ).

Each entry is handled independently; errors are collected in the report and never stop the run.
Files are copied with exclusive creation (`_util.copy_file`), so no copy can overwrite anything. A
sync starts by removing copies in `incoming` that were abandoned more than a week ago.

Sealing mirrors immediately. If the remote is unreachable the entry stays local, a warning is
shown, and the next sync pushes it. Annotations are appended to every reachable copy at once;
copies that missed an annotation are caught up by sync.

### Searching

`find()` scans the local root (fast; complete once stubs are pulled), filters, and sorts by
priority (highest first) then creation time (newest first). Entries with priority below 0 are
left out unless `hidden=True`.

## 4. Modules

All paths are `pathlib.Path`. Public functions are typed and carry a one-line docstring.

| Module | Owns |
| --- | --- |
| `_util.py` | constants, time, ids, names, JSON, hashing, atomic and read-only file operations |
| `errors.py` | exception types |
| `journal.py` | events: make, read, append, merge, fold, stamp, reconcile |
| `entry.py` | `Entry`: a sealed entry (read side, annotations, verification) |
| `draft.py` | `Draft`: an entry being written (files, preview, sealing) |
| `config.py` | per-computer configuration, project detection, provenance |
| `roots.py` | roots and layout, locating folders, copying entries, syncing roots |
| `query.py` | filtering and sorting, the `Entries` result list |
| `display.py` | text and HTML rendering (terminal, notebook, static gallery page) |
| `_store.py` | `Store`: ties everything together (new, save, get, find, sync, verify) |
| `cli.py` | the `datman` command |
| `__init__.py` | module-level API bound to a default store |

### entry.py

```python
class Entry:
    def __init__(self, folder: str | Path, *, mirrors: Callable[[], Iterable[Path]] | None = None,
                 author: str | None = None, host: str | None = None, location: str = "") -> None: ...
```

- `folder`: the primary copy; must contain `entry.json` (`EntryNotFound` otherwise). The record is
  read once at construction.
- `mirrors`: optional zero-argument callable returning other existing folders that hold the same
  entry (for example the copy on the remote). It may touch the network, so it is called lazily,
  only when needed (annotating; a data file or preview missing from the primary folder), and its
  result is cached.
- `author`, `host`: identity written into journal events (default `_util.whoami()`).
- `location`: informational label of the root holding the primary copy (`"local"`, `"remote"`).

| Member | Meaning |
| --- | --- |
| `record: dict` | parsed `entry.json` (treat as read-only) |
| `id, name, project, author, host: str` | from the record |
| `created: datetime`, `sealed: datetime` | aware datetimes |
| `meta: dict`, `source: dict`, `seal: str` | from the record |
| `tags: tuple[str, ...]` | effective tags, sorted |
| `priority: int` | effective priority |
| `notes: str` | all notes as text: the sealed note first, then each later note as `[YYYY-MM-DD HH:MM author] text`, separated by blank lines |
| `journal: list[dict]` | events of the primary copy, time-ordered |
| `folder: Path`, `folders: tuple[Path, ...]` | primary copy; primary plus mirrors |
| `files: tuple[str, ...]` | data file names relative to `data/` (POSIX), sorted |
| `size: int` | total bytes of all files in the manifest |
| `complete: bool` | every manifest file exists in the primary folder (False for a stub) |
| `preview: Path \| None` | preview image, from the primary folder or else a mirror |
| `path(name) -> Path` | a data file (`name` relative to `data/`), from the primary folder or else a mirror; `FileNotFoundError` with a helpful message if it is nowhere |
| `open(name, mode="rb", **kw)` | open a data file; only read modes are accepted (`SealedError` otherwise); text modes read UTF-8 unless told otherwise |
| `read(name) -> Any` | load by extension: `.json` object, `.txt/.md/.log` text, `.npy/.npz` via numpy, `.csv` via pandas if installed; otherwise bytes |
| `note(text)`, `tag(*tags)`, `untag(*tags)`, `set_priority(level)`, `star()`, `hide()` | append journal events to every copy (`folders`), stamp them, refresh; return `self`. `star()` is priority 1, `hide()` is priority -1. A copy that cannot be written is skipped with a warning as long as one copy succeeded |
| `refresh() -> Entry` | forget cached journal and mirrors |
| `verify(deep=True) -> list[str]` | problems of the primary copy as readable text; empty when sound. Checks: record parses and reproduces its seal; each manifest file exists with the recorded size and, if `deep`, SHA-256 (a stub, where no data file exists at all, is not a problem; a partly missing set is); no unexpected files; journal lines parse |
| `__repr__` | one line: `Entry(20261216-215806-k3f9 exp-cavity_scan 'test-device' [good, manual])` |
| `_repr_html_` | `display.entry_html(self)` (import inside the method) |

`Entry` instances are equal and hashable by `id`.

### draft.py

```python
class Draft:
    @classmethod
    def create(cls, drafts_dir: Path, *, name: str, project: str, author: str, host: str,
               meta: Mapping[str, Any] | None = None, tags: str | Iterable[str] = (), notes: str = "",
               priority: int = 0, source: Mapping[str, Any] | None = None,
               created: datetime | None = None) -> "Draft": ...
    @classmethod
    def open(cls, folder: str | Path) -> "Draft": ...   # reopen an unfinished draft from draft.json
```

`create` makes `<drafts_dir>/<folder>/` with `data/` and `draft.json`; the id is unique because the
folder is created exclusively (retry with a new id if it exists). `name` must contain at least one
non-space character.

| Member | Meaning |
| --- | --- |
| `id, name, project, author, host`, `created: datetime` | fixed at creation |
| `meta: dict`, `tags: list[str]`, `notes: str`, `priority: int`, `source: dict` | freely changeable until sealing |
| `folder: Path`, `data: Path` | the draft folder and its `data/` subfolder |
| `destination: Path \| None` | directory that receives the sealed folder (`<local>/<project>/<YYYY-MM>`); set by the store |
| `on_sealed: Callable[[Path], Entry] \| None` | hook called with the final folder; its result is what `seal()` returns; set by the store |
| `path_budget: int \| None` | longest allowed `<project>/<YYYY-MM>/<folder>/<relative file>` in characters; set by the store |
| `entry: Entry \| None` | the sealed entry once `seal()` has run |
| `path(name) -> Path` | `data/<name>` with parent folders created; `name` must be a relative, portable path |
| `put(name, obj) -> Path` | write an object as `data/<name>`, format chosen by extension (below); overwrites |
| `add(source, name=None, *, move=False) -> Path` | copy (or move) an existing file or folder into `data/`; refuses to overwrite |
| `preview(image) -> Path` | set the preview: a path, bytes, a matplotlib figure (anything with `savefig`), or a PIL image (anything with `save`); replaces an earlier preview |
| `checkpoint()` | write the current header to `draft.json` (also done by `put`, `add`, `preview`) |
| `seal(destination=None) -> Entry` | section 3; idempotent after success; `SealedError` if discarded |
| `discard()` | delete the draft folder |
| context manager | `__enter__` returns the draft; `__exit__` seals on success, keeps the draft and prints where it is on error |

`put` formats: `bytes` are written as they are, for any extension; a `Path` is copied; `.json` any
JSON-able object; `.txt .md .log` text; `.csv` text, an object with `to_csv` (index written only
when it is not a plain `RangeIndex`), a mapping of column name to equal-length sequence (written with
the `csv` module), or a 2-D / structured numpy array; `.npy` via `numpy.save(allow_pickle=False)`;
`.npz` a mapping of arrays via `numpy.savez_compressed`; `.png .jpg .jpeg .pdf .svg` anything with
`savefig` or `save`; any other object that has `to_file(path)` (tidy3d and similar). Anything else
raises `TypeError` telling the user to write the file themselves to `draft.path(name)`.

### config.py

```python
@dataclass(frozen=True)
class Config:
    local: Path | None = None
    remote: Path | None = None
    author: str = ""            # falls back to the OS user name
    host: str = ""              # falls back to the machine name
    project: str | None = None  # explicit project; otherwise detected per call
    mirror: bool = True         # copy to the remote as soon as an entry is sealed

def config_path() -> Path: ...                                   # $DATMAN_CONFIG, else ~/.datman/config.toml
def load_config(path: Path | None = None) -> Config: ...         # file, then DATMAN_LOCAL / DATMAN_REMOTE / DATMAN_AUTHOR / DATMAN_PROJECT override
def save_config(config: Config, path: Path | None = None) -> Path: ...
def detect_project(start: Path | None = None) -> tuple[str, Path] | None: ...   # (name, folder)
def collect_source(start: Path | None = None) -> dict[str, Any]: ...            # provenance; never raises
```

`detect_project` walks up from `start` (default: current directory): a `datman.toml` with
`project = "name"` wins; otherwise the folder containing `.git` gives the name. `collect_source`
returns `repo` (origin URL with credentials removed), `commit`, `dirty`, `script` (running script or
notebook, relative to the project folder when inside it), `python`, `datman`, `platform`; unknown
values are `None`. Git is called without a shell, with a short timeout, and may be absent.

### roots.py

```python
def init_root(root: Path, *, author: str = "") -> Path: ...        # create folder and marker; idempotent
def is_root(root: Path) -> bool: ...
def require_root(root: Path) -> None: ...                           # NotARootError
def drafts_dir(root: Path, project: str) -> Path: ...               # <root>/.datman/drafts/<project>
def month_dir(root: Path, project: str, entry_id: str) -> Path: ... # <root>/<project>/<YYYY-MM>
def entry_folder(root: Path, project: str, folder: str) -> Path: ...
def list_projects(root: Path) -> list[str]: ...                     # sorted; skips names starting with "." or "_"
def list_months(root: Path, project: str) -> list[str]: ...         # sorted "YYYY-MM"
def list_entries(root: Path, project: str, month: str) -> dict[str, tuple[Path, int]]: ...  # id -> (folder, stamp in ns); one scandir
def iter_entry_folders(root: Path, project: str | None = None, *, since: datetime | None = None,
                       until: datetime | None = None) -> Iterator[Path]: ...   # newest month first; months outside the range skipped
def find_folders(root: Path, ident: str, project: str | None = None) -> list[Path]: ...   # id, id prefix, or folder name
def is_complete(folder: Path, record: Mapping[str, Any] | None = None) -> bool: ...
def copy_entry(source: Path, target_root: Path, *, stub: bool = False) -> Path: ...
def sync_roots(local: Path, remote: Path, *, projects: Iterable[str] | None = None, pull: str = "stubs",
               deep: bool = False, on_event: Callable[[str, str], None] | None = None) -> SyncReport: ...

@dataclass
class SyncReport:
    pushed: list[str]; pulled: list[str]; merged: list[str]; conflicts: list[str]; errors: list[str]
    # entry ids; errors and conflicts are "id: explanation". `ok` is True without errors or conflicts; `__str__` summarises.
```

`on_event(action, entry_id)` is called per entry with `"push"`, `"pull"`, `"merge"`, `"conflict"` or
`"error"`. Listings must use `os.scandir` so that names and times come from one request per
directory (a file operation on the network drive costs about 50 ms).

### query.py

```python
def matches(entry, *, text=None, tags=None, since=None, until=None, author=None, host=None, name=None,
            where=None, hidden=False, min_priority=None) -> bool: ...
def select(entries: Iterable[Entry], *, limit: int | None = None, **filters) -> Entries: ...
class Entries(list): ...   # list of Entry with rows(), frame(), gallery(), __repr__, _repr_html_
```

- `text`: case-insensitive substring looked for in id, name, project, author, tags, notes and the
  flattened metadata (keys and values). Several words must all match.
- `tags`: a tag or list of tags the entry must all carry; a tag written `!x` or `-x` must be absent.
- `since`, `until`: date, datetime or ISO text compared with `created` (a bare date for `until`
  includes that whole day).
- `author`, `host`, `name`: case-insensitive; `name` is a substring match, the others exact.
- `where`: a callable `Entry -> bool`, or a mapping of dotted metadata path to either a value
  (equality) or a callable predicate; a missing path does not match.
- `hidden=False` drops priority below 0; `min_priority=n` keeps priority `>= n`.
- Order: priority descending, then `created` descending.
- `Entries.rows()` gives one flat dict per entry (`id, name, project, created, author, host, tags,
  priority, notes, size, files` plus `meta.<dotted>` columns); `frame()` wraps it in a pandas
  DataFrame; `gallery(path=None, open_browser=True)` writes `display.gallery_page` and returns the path.

### display.py

Pure functions over entry-like objects (they use only the `Entry` members documented above).

```python
def entry_line(entry) -> str: ...                      # one line for lists
def entry_text(entry) -> str: ...                      # full plain-text description
def entries_table(entries, limit=None) -> str: ...     # aligned plain-text table
def entry_html(entry) -> str: ...                      # notebook card with embedded preview
def entries_html(entries, limit=24) -> str: ...        # notebook gallery of cards
def gallery_page(entries, title="datman") -> str: ...  # standalone HTML page with client-side search
```

Priority shows as `★` per level above 0 and as `hidden` below 0. HTML escapes every value. Notebook
HTML embeds previews as data URIs (downscaled with Pillow when available), the standalone page
links them by file URI.

### _store.py and the module-level API

```python
class Store:
    def __init__(self, local=None, remote=None, *, author=None, host=None, project=None, mirror=True): ...
    @classmethod
    def from_config(cls, config: Config | None = None) -> "Store": ...
    def project(self, explicit: str | None = None) -> str: ...     # explicit > store default > detected; ConfigError
    def remote_ready(self) -> bool: ...
    def init(self) -> "Store": ...                                 # create and mark the roots
    def new(self, name, *, meta=None, tags=(), notes="", priority=0, project=None, created=None) -> Draft: ...
    def save(self, name, data=None, *, files=None, meta=None, tags=(), notes="", priority=0,
             preview=None, project=None, created=None) -> Entry: ...
    def get(self, ident, *, project=None) -> Entry: ...            # EntryNotFound, AmbiguousId
    def last(self, *, project=None) -> Entry | None: ...
    def find(self, text=None, *, project=None, tags=None, since=None, until=None, author=None, host=None,
             name=None, where=None, hidden=False, min_priority=None, limit=None, root="local") -> Entries: ...
    def drafts(self, *, project=None) -> list[Draft]: ...
    def sync(self, *, project=None, pull="stubs", deep=False, on_event=None) -> SyncReport: ...
    def fetch(self, ident, *, project=None) -> Entry: ...           # bring a stub's data to the local root
    def verify(self, *, project=None, root="local", deep=True) -> dict[str, list[str]]: ...   # id -> problems
    def status(self) -> dict[str, Any]: ...
```

For reads, `project=None` means the current project when one is detected and every project
otherwise; `project="*"` always means every project. `sync` is the exception: it covers every
project unless one is named. `save(data=...)` takes a mapping of file name to object (written with
`Draft.put`); `files=` takes paths of existing files or folders (`Draft.add`), or a mapping of new
name to source. `created=` backdates an entry, for data recorded before it was saved here.

Roots are never created implicitly: writing needs a root initialised by `datman setup` or
`Store.init()`. Paths are kept below the Windows limit of 260 characters: the store gives each
draft a `path_budget` of `228 - len(longest root path)`.

`datman/__init__.py` exposes the same operations as functions on a default store built from the
configuration: `new, save, get, last, find, drafts, sync, fetch, verify, status`, plus
`configure(local=None, remote=None, author=None, project=None, mirror=None) -> Store` to set the
default store in code, `store() -> Store`, the classes, the errors and `__version__`.
