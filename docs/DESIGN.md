# datman design

The reference for the on-disk format and the module contracts. The format (section 2) is permanent:
entries written today must stay readable forever, so change it only by adding optional fields.

## 1. Concepts

| Term | Meaning |
| --- | --- |
| **Root** | A directory that holds data. Each computer has a *local* root; all computers share one *remote* root (a backed-up network drive). Both have the same layout. |
| **Project** | Top-level folder of a root, named after the research project (default: the git repository folder name, e.g. `exp-cavity_scan`). |
| **Entry** | One folder = one saved dataset: raw data, metadata, notes, preview. **Sealed** when saved: its files, its metadata and its origin are never modified afterwards. Its name, tags, notes and priority are judgements of it and change through the journal. |
| **Draft** | An entry that is still being written. Lives only in the local root. |
| **Journal** | What was changed about an entry after sealing (name, tags, notes, priority): events in `journal.jsonl` inside the entry. Events are only ever added. |
| **Priority** | A whole number per entry. Above 0: important, sorted to the front. 0: normal. Below 0: abandoned, hidden from searches unless asked for. Changed through the journal. |
| **Stub** | A local copy of an entry without its data files (record + preview + journal), so that every computer can search everything. |

Design rules: the entry folders are the only source of truth (no database); everything else is
derived and rebuildable, except the environment log of a project, which is provenance kept beside
its entries. Nothing is ever overwritten: sealing writes once, journals only gain events, copies
are verified against checksums and never replace differing content. The package has no runtime
dependencies: numpy, pandas, matplotlib and Pillow are recognised by duck typing and imported only
by the calls that need them (`.npy` and `.npz` files, reading `.csv`, `frame()`, thumbnails).

## 2. On-disk format (version 1)

```
<root>/
  datman.json                         root marker
  .datman/                            tool-owned working area
    drafts/<project>/<folder>/        unsealed drafts (local root only)
    incoming/<folder>.<hex>/          copies in flight; renamed into place once verified
  <project>/
    environment.jsonl                 package versions over time, one line per change
    <YYYY-MM>/                        month in which the entry was created
      <id>[_<slug>]/                  one entry
        entry.json                    sealed record (written once)
        preview.<ext>                 optional preview image
        data/                         raw data files: any format, any depth
        journal.jsonl                 optional: what was noted, tagged and starred after sealing
```

**Root marker** `datman.json`: `{"datman_root": 1, "created": "<iso>", "by": "<author>"}`. Writing to
a root requires the marker, which guards against a mistyped path or an unmounted drive; the remote
is not even read without it. A marker that states another format number than the reader's own is
refused (`NotARootError`).

**Entry id** `YYYYMMDD-HHMMSS-cxxx`: local creation time to the second, then four characters from
`0123456789abcdefghjkmnpqrstvwxyz`. `c` counts 32nds of that second, and a process that makes
several ids within one second moves `c` on by at least one each time, so that entries saved in quick
succession still sort by age (up to 32 a second; beyond that the order within the second is given
up, the ids stay valid). `xxx` are random. Always 20 characters. Ids sort by creation time and are
unique in practice (32 768 possibilities per 1/32 s), not by construction.

**Entry folder** `<id>_<slug>`, or `<id>` when the name yields no slug. The slug is the entry name
with every run of characters outside `[A-Za-z0-9._-]` replaced by one `-`, cut to 40 characters,
then stripped of `-`, `.` and `_` at both ends. The id is `folder[:20]`. The month folder is
derived from the id (`2026-12` for `202612...`), so an id alone locates its folder inside a project.

**Project names** match `[A-Za-z0-9][A-Za-z0-9._-]*` and are portable file names (below).

**File names** inside an entry are portable to every file system in use: none of `< > : " | ? * \`,
no control character, no part that ends in a space or a dot, no Windows device name (`CON`, `PRN`,
`AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9`, with or without an extension), and no two names that
differ only in letter case.

### entry.json

```json
{
  "datman": 1,
  "id": "20261216-215806-k3f9",
  "name": "test-device",
  "project": "exp-cavity_scan",
  "created": "2026-12-16T21:58:06-07:00",
  "sealed": "2026-12-16T22:00:31-07:00",
  "author": "Henry Yin",
  "host": "LAB-PC",
  "tags": ["manual"],
  "priority": 0,
  "notes": "current tuned by hand",
  "meta": {"lockin": {"time_constant_s": 0.3}, "points": 41},
  "source": {"repo": "https://github.com/user/exp-cavity_scan", "commit": "3f2a9c1...", "dirty": true,
             "script": "cavity_scan.ipynb", "python": "3.12.10", "datman": "0.2.0", "platform": "Windows-11",
             "environment": "a3f9c2d41b07"},
  "preview": "preview.png",
  "files": {
    "data/scan.csv": {"size": 18234, "sha256": "<64 hex>"},
    "preview.png": {"size": 83211, "sha256": "<64 hex>"}
  },
  "seal": "sha256:<64 hex>"
}
```

- Keys appear in exactly this order. `name` is one line (white space collapsed to single spaces).
  `tags` is sorted and unique; a tag is stripped, case-sensitive and holds no comma. `notes` is
  stripped, `""` when absent. `preview` is the preview file name or `null`: `preview.png`, `.jpg`,
  `.gif`, `.webp` or `.svg`, after its content. `meta` is project-specific and free-form.
- `created` is when the data came into being, `sealed` when the entry was sealed. An entry that is
  backdated (`created=`) takes its id and its month folder from `created`.
- `source.environment` names a line of the project's environment log (below); entries written by
  0.1.0 lack it.
- `files` maps POSIX relative paths to size and SHA-256 (lower-case hex of the file's bytes), sorted
  by path. It lists every file in the folder at sealing time except `entry.json`, `journal.jsonl`
  and `draft.json`: the data files, the preview, and anything else placed beside `data/`. Empty
  folders are not part of an entry. Files that the operating system drops into folders on its own
  (`Thumbs.db`, `desktop.ini`, `.DS_Store`) never count as part of an entry: they are not listed,
  not copied and not reported.
- `seal` is `"sha256:" + sha256(canonical JSON of the record without "seal")`, where canonical JSON
  is `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)`
  encoded as UTF-8 (`_util.seal_of`). The seal covers the checksums, so it fingerprints the entry.
- The file is UTF-8 without a byte order mark, indented by 2, with non-ASCII characters written as
  they are and a final newline. The seal is taken over the parsed values, so the layout of the file
  does not matter to it.
- All values are plain JSON (`_util.to_jsonable`). What is handed over as `meta` is reduced to it:
  non-finite floats become `null`, complex numbers `{"re", "im"}`, sets sorted lists, dates and times
  ISO text, paths POSIX text, enums their value, dataclasses objects, numpy arrays and scalars lists
  and numbers, keys text. An array of more than 10 000 elements is replaced by a text that says so,
  with a warning; any other object, and whatever is nested deeper than 50 levels, becomes its text,
  cut at 1000 characters.
- Times are ISO-8601 with UTC offset, seconds precision.
- After sealing, every file except `journal.jsonl` is set read-only.
- `datman` is the format number. Optional fields may be added without raising it, and readers keep
  fields they do not know. A reader that meets a higher number than its own reads the entry as far
  as it can and warns once to update. It neither annotates such an entry nor copies it nor merges
  its journal: a sync reports the entry and leaves every copy of it exactly as it is.

### journal.jsonl

One JSON object per line, UTF-8, `\n` line ends and nothing else (a note may hold other characters
that break lines). Each event has `at` (ISO time with milliseconds), `by`, `host` and exactly one
action, in this order of keys:

| Action | Value | Since |
| --- | --- | --- |
| `note` | text, not empty: a note is added | 0.1 |
| `tag`, `untag` | one tag | 0.1 |
| `priority` | a whole number | 0.1 |
| `name` | the new name, on one line, not empty | 0.3 |
| `revise` | a note; the event also carries `text`, what the note reads from now on | 0.3 |
| `retract` | a note: it is taken away | 0.3 |

`revise` and `retract` name a note by the `at` of the event that added it, exactly as written
there, or by `"sealed"` for the note the entry was sealed with. Should two notes of an entry carry
the same `at`, the later one in event order is named with a `'` appended.

Readers skip lines they cannot parse and ignore actions they do not know, which are kept all the
same. That is what lets the format grow: a datman before 0.3 reads an entry that was renamed or
whose notes were edited, and shows the sealed name and the notes as first written.

The effective state of an entry is its record with all events applied (`journal.fold`). The notes
are collected first, the sealed one and then each `note` in order. Then the other events are applied
in order: tags are added and removed, the last priority and the last name win, a `revise` replaces
the text of its note and brings the note back if it was retracted, a `retract` takes its note away.
A `revise` whose text is what the note reads already changes nothing else: that is how a retracted
note is restored. Events that name a note the entry does not have are ignored. `fold` also gives the
retracted notes as they last read. Collecting the notes first means that a computer whose clock runs
behind cannot lose its revision to the note it revises.

Events are ordered by time and then by the bytes of their canonical JSON; identical events count
once; an event without a readable `at` comes first. Events written by one process are at least 1 ms
apart. Nothing is ever taken out of a journal: "removing" a note or "undoing" a change appends the
event that reverses it, so the history of an entry is complete and two copies always merge.

Copies of an entry are reconciled by taking the union of their events (`journal.reconcile`). A
copy that lacks events is replaced as a whole (written beside the file, then renamed into place) by
that union in order: no readable event is ever dropped, while a line that could not be parsed is
not carried over (`verify` reports such lines as long as they exist).

### environment.jsonl

One per project and root. When an entry is started, the running environment is compared with the
last line of the same computer (once per process), and a line is added if it differs, so the file
grows with changes of the environment, not with entries:

```json
{"at": "2026-12-19T15:02:11-07:00", "host": "LAB-PC", "id": "a3f9c2d41b07", "python": "3.12.10",
 "packages": {"numpy": "2.1.0", "tidy3d": "2.7.3"}, "changed": {"tidy3d": ["2.7.1", "2.7.3"]}}
```

`packages` lists every installed distribution, names in lower case with `_` written as `-`, and
`datman` with the version that is running. `id` is the first 12 hex digits of the SHA-256 of the
canonical JSON of `{"packages": ..., "python": ...}`. `changed` lists the packages that differ from
the computer's previous line as `name: [before, now]`, `null` standing for absent; it is `{}` on a
computer's first line and when only Python changed.

An entry names its line in `source.environment` and gets exactly that line, looked for in the log
beside each copy of the entry that can be reached; if none holds it, the environment is unknown. An
entry that names no line (written by 0.1.0) gets the latest line of its `host` at or before `sealed`.
Copies of the log are reconciled by the union of their lines, ordered by `at` (when an entry is
mirrored after the log grew, and on every sync). A line that cannot be read is skipped, and is not
carried over when the file is rewritten. The log is not sealed: it is provenance, not data.

### Folder stamp

After any change, the modification time of the entry folder is set explicitly (`journal.stamp`) to
a value that follows from the entry alone (`journal.stamp_ns`):

- its whole seconds are the time of the latest change: `sealed`, or the newest journal event;
- its microseconds are 0 while there is no journal, and `1 + crc32(journal) % 999999` otherwise,
  the journal being the canonical JSON of its events in time order, joined by `\n`.

Copies therefore show the same folder time exactly when they hold the same events, on every root,
and a sync can tell from one directory listing which journals need merging, even when two changes
fall into the same second. Stamps are compared for equality. The stamp is a hint only: a file
system that rounds directory times makes a sync look more often than it needs to, two different
journals with the same newest second share a stamp about once in a million times, and `deep` sync
ignores the stamp altogether.

## 3. Behaviour

### Saving

1. `Store.new()` creates a draft folder `<local>/.datman/drafts/<project>/<folder>/` containing
   `data/` and `draft.json` (the header: every record field known so far).
2. The caller writes files below `data/` with any library, and may set a preview.
3. `Draft.seal()`:
   1. refuse a destination that exists already (`ConflictError`), links, a `journal.jsonl` of the
      draft's own, files left by a write that was cut off, names that are not portable or differ
      only in letter case, and paths that are too long;
   2. hash every file, normalise the metadata, build the record, compute the seal;
   3. write `entry.json` atomically, set the files read-only, delete `draft.json`;
   4. rename the folder to `<local>/<project>/<YYYY-MM>/<folder>` (atomic, same volume), stamp it;
   5. call the `on_sealed` hook (the store mirrors the entry to the remote) and return the `Entry`.
4. A failure before step 4 leaves the draft in place; nothing half-written ever appears among the
   entries. `seal()` can simply be called again.

A `with store.new(...) as draft:` block seals on normal exit. If the block raises, the draft is
kept (data already written is not lost; a draft without any file is dropped) and the exception
propagates. `Store.save` is such a block, so a save that fails half-way keeps what it had written.

`put` and `add` write under a temporary name (`.<8 hex>.<name>`) and rename when the file is
complete, so a file that carries its final name is whole. datman's own files (`draft.json`,
`entry.json`, the preview, a merged journal) are written as `.<name>.<8 hex>.tmp` and renamed in
the same way. A leftover of either kind in a draft stops it from being sealed until it is removed.
A file whose final path would be too long is refused when it is named (`path`, `put`, `add`),
before anything is written, and once more at sealing.

### Mirroring and sync

`roots.copy_entry(source_folder, target_root, stub=False)` replicates one entry:

1. read the source record; refuse it if it is of a newer format (`DatmanError`) or does not match
   its seal (`IntegrityError`);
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

- entry only local and complete: push it (`copy_entry` to remote); a local stub whose remote copy
  is gone is reported as an error;
- entry only remote: pull a stub (`pull="stubs"`), the full entry (`"full"`) or nothing (`"none"`);
  stubs that exist already are not completed by a sync (`fetch` does that);
- entry on both: when the folder stamps differ, or always when `deep`, both records are read,
  checked against their seals and compared (a difference is a conflict), then the journals are
  reconciled.

Entries are paired by id. Each is handled independently; errors are collected in the report and
never stop the run (a project whose folders cannot be listed is one error under the project's
name). After the entries of a project, the two copies of its environment log are reconciled.
Files are copied with exclusive creation (`_util.copy_file`), so no copy can overwrite anything. A
sync starts by removing copies in `incoming` that were abandoned more than a week ago.

Sealing mirrors immediately. If the remote is unreachable the entry stays local, a warning is
shown, and the next sync pushes it. Annotations are appended to every reachable copy at once;
copies that missed an annotation are caught up by sync.

### Searching

`find()` scans the local root (fast; complete once stubs are pulled), filters, and sorts by
priority (highest first) then creation time (newest first), ties going to the greater id. Entries
with priority below 0 are left out unless `hidden=True`.

A search reads `entry.json` and the journal of every entry in scope: about 0.45 ms per entry on a
laptop SSD with the files in the system cache, several times that right after a restart. Limiting
the scope (one project, `since=`) is what keeps a search fast; `fuzzy=True` adds up to a tenth.
`datman ls WORDS` searches fuzzily in one pass and lists the close matches only when nothing
matches exactly, or when `-z` asks for them.

## 4. Modules

All paths are `pathlib.Path`. Public functions are typed and carry a one-line docstring.

| Module | Owns |
| --- | --- |
| `_util.py` | constants, time, ids, names, JSON, hashing, atomic and read-only file operations, warnings |
| `errors.py` | exception types and the warning type |
| `environment.py` | the per-project log of package versions: snapshot, record, reconcile, lookup |
| `journal.py` | events: make, read, append, merge, fold, stamp, reconcile |
| `entry.py` | `Entry`: a sealed entry (read side, annotations, verification) |
| `draft.py` | `Draft`: an entry being written (files, preview, sealing) |
| `config.py` | per-computer configuration, project detection, provenance |
| `updates.py` | the daily look for a newer release, the changelog |
| `roots.py` | roots and layout, locating folders, copying entries, syncing roots |
| `query.py` | filtering and sorting, the `Entries` result list |
| `display.py` | text and HTML rendering (terminal, notebook, static gallery page) |
| `gui/` | `datman gui`: a web server for this computer and the page it serves. Loaded by that command only |
| `_store.py` | `Store`: ties everything together (new, save, get, find, sync, verify) |
| `cli.py` | the `datman` command (`__main__.py` makes it `python -m datman`) |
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
| `id, project, author, host: str` | from the record |
| `name: str` | the name as it is now: the record's unless a `name` event changed it (the sealed one stays in `record["name"]`) |
| `created: datetime`, `sealed: datetime` | aware datetimes |
| `meta: dict`, `source: dict`, `seal: str` | from the record |
| `tags: tuple[str, ...]` | effective tags, sorted |
| `priority: int` | effective priority |
| `notes: str` | all notes as text: the sealed note first, then each later note as `[YYYY-MM-DD HH:MM author] text`, separated by blank lines |
| `note_list: tuple[Note, ...]` | the notes one by one, oldest first: `Note(at, by, text, id, edited)`; `id` is what the journal names the note by, `edited` the time of its last revision or `None` |
| `journal: list[dict]` | events of the primary copy, time-ordered |
| `folder: Path`, `folders: tuple[Path, ...]` | primary copy; primary plus mirrors |
| `files: tuple[str, ...]` | data file names relative to `data/` (POSIX), sorted |
| `size: int` | total bytes of all files in the manifest |
| `complete: bool` | every manifest file exists in the primary folder (False for a stub) |
| `preview: Path \| None` | preview image, from the primary folder or else a mirror |
| `path(name) -> Path` | a data file (`name` relative to `data/`), from the primary folder or else a mirror; `FileNotFoundError` with a helpful message if it is nowhere |
| `open(name, mode="rb", **kw)` | open a data file; only read modes are accepted (`SealedError` otherwise); text modes read UTF-8 unless told otherwise |
| `read(name) -> Any` | load by extension: `.json` object, `.txt/.md/.log` text, `.npy` array and `.npz` dict of arrays via numpy, `.csv` via pandas if installed and as text otherwise; any other extension as bytes |
| `note(text)`, `tag(*tags)`, `untag(*tags)`, `set_priority(level)`, `star()`, `hide()` | append journal events to every copy (`folders`), stamp them, refresh; return `self`. `star()` is priority 1, `hide()` is priority -1. A copy that cannot be written is skipped with a warning as long as one copy succeeded; `DatmanError` if none can be written or the entry is of a newer format, `ValueError` for an empty note or no tag, `TypeError` for a priority that is not a whole number |
| `environment: dict \| None` | the line of the project's environment log this entry belongs to (`python`, `packages`, ...), from the log beside the primary copy or else beside a mirror; `None` if unknown |
| `location: str`, `newer_format: bool` | the label given at construction; whether the record states a higher format number than this version knows |
| `refresh() -> Entry` | forget cached journal and mirrors |
| `verify(deep=True) -> list[str]` | problems of the primary copy as readable text; empty when sound. Checks: record parses and reproduces its seal; each manifest file exists with the recorded size and, if `deep`, SHA-256 (a stub, where no data file exists at all, is not a problem; a partly missing set is); no unexpected files; journal lines parse |
| `__repr__` | one line: `Entry(20261216-215806-k3f9 exp-cavity_scan 'test-device' [good, manual])` |
| `_repr_html_` | `display.entry_html(self)` (import inside the method) |

| `rename(name)`, `edit_note(which, text)`, `remove_note(which)`, `restore_note(which)` | append `name`, `revise` and `retract` events in the same way. `which` is the number of a note in `note_list` counted from 1 (-1: the last), its `id`, or the `Note`; `restore_note` takes the id or the `Note` of a removed one. A rename to the present name and an edit to the present text write nothing. `ValueError` for a note the entry does not have, an empty name or an empty text. The folder of a renamed entry is not renamed: folders are found by the id |

`Entry` instances are equal and hashable by `id`. Assigning to `name`, `tags`, `notes` or `priority`
raises `SealedError` and names the methods that change them; a record that cannot be used at all is
an `IntegrityError`.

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

`create` makes `<drafts_dir>/<folder>/` with `data/` and `draft.json`. The folder is created
exclusively, which rules out two drafts of the same id and name (another id is taken if it exists);
beyond that, uniqueness rests on the random part of the id. `name` must contain at least one
non-space character. `draft.json` holds every record field known so far; a seal that was cut off
after `entry.json` was written leaves a draft without it, which `open` reads from `entry.json`.

| Member | Meaning |
| --- | --- |
| `id, name, project, author, host`, `created: datetime` | fixed at creation |
| `meta: dict`, `tags: list[str]`, `notes: str`, `priority: int`, `source: dict` | freely changeable until sealing |
| `folder: Path`, `data: Path` | the draft folder and its `data/` subfolder |
| `destination: Path \| None` | directory that receives the sealed folder (`<local>/<project>/<YYYY-MM>`); set by the store |
| `on_sealed: Callable[[Path], Entry] \| None` | hook called with the final folder; its result is what `seal()` returns; set by the store |
| `path_budget: int \| None` | longest allowed `<project>/<YYYY-MM>/<folder>/<relative file>` in characters; set by the store |
| `entry: Entry \| None` | the sealed entry once `seal()` has run |
| `path(name) -> Path` | `data/<name>` with parent folders created; `name` must be a relative, portable path whose final path fits `path_budget` (`ValueError`) |
| `put(name, obj) -> Path` | write an object as `data/<name>`, format chosen by extension (below); overwrites |
| `add(source, name=None, *, move=False) -> Path` | copy (or move) an existing file or folder into `data/`; refuses to overwrite |
| `preview(image) -> Path` | set the preview: a path, bytes, a matplotlib figure (anything with `savefig`), or a PIL image (anything with `save`); replaces an earlier preview |
| `checkpoint()` | write the current header to `draft.json` (also done by `put`, `add`, `preview`) |
| `seal(destination=None) -> Entry` | section 3; idempotent after success; `SealedError` if discarded |
| `discard()` | delete the draft folder |
| context manager | `__enter__` returns the draft; `__exit__` seals on success, keeps the draft and prints where it is on error |

`path`, `put`, `add`, `preview` and `checkpoint` raise `SealedError` once the draft is sealed or
discarded. A seal that fails raises `DatmanError` with a note that says where the draft is kept.

`put` picks the writer by the object first and the extension second, in this order (the extension
without regard to case):

1. `bytes`, `bytearray` and `memoryview` are written as they are, for any extension;
2. a path (`os.PathLike`) is copied, for any extension;
3. text is written as UTF-8 for `.txt .md .log .csv`;
4. `.csv`: an object with `to_csv` (the index is written only when it is not a plain `RangeIndex`),
   a mapping of column name to equal-length sequence (written with the `csv` module), or a 1-D, 2-D
   or structured numpy array;
5. `.npz`: a mapping of arrays, via `numpy.savez_compressed`;
6. `.png .jpg .jpeg .pdf .svg`: anything with `savefig`; for the first three also anything with
   `save` (a PIL image);
7. any object that has `to_file(path)` (tidy3d and similar), for any extension;
8. `.json`: anything that has a JSON form (`to_jsonable(strict=True)`): arrays are written whole,
   whatever their size, and a value without a JSON form raises `TypeError`, where metadata would
   store its text;
9. `.npy`: via `numpy.save(allow_pickle=False)`.

Anything else raises `TypeError` telling the user to write the file themselves to `draft.path(name)`.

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
    check_updates: bool = True  # look for a newer release upstream, at most once a day

def config_path() -> Path: ...                                   # $DATMAN_CONFIG, else ~/.datman/config.toml
def load_config(path: Path | None = None) -> Config: ...         # file, then DATMAN_LOCAL / DATMAN_REMOTE / DATMAN_AUTHOR / DATMAN_PROJECT override
def save_config(config: Config, path: Path | None = None) -> Path: ...
def detect_project(start: Path | None = None) -> tuple[str, Path] | None: ...   # (name, folder)
def collect_source(start: Path | None = None) -> dict[str, Any]: ...            # provenance; never raises
```

`detect_project` walks up from `start` (default: current directory) to the nearest folder that
holds a `datman.toml` naming a project or a `.git`. With both in that folder the `datman.toml` wins;
otherwise the folder name is the project name (a name that cannot serve as one gives a warning and
no project). `pin_project(start=None, name=None) -> (name, file, written)` (`datman init`) writes
`project = "name"` into that file and keeps a name that is pinned already (`ConfigError` if another
is asked for). `hint_unpinned` warns once per process and project folder when an entry is started
under a folder name. `collect_source` returns `repo` (origin URL with credentials removed), `commit`,
`dirty` (the commit is not the code that ran: tracked files differ from it, or the running script
or notebook lies in the repository but is not in the index, being new or ignored), `script` (running script or notebook, relative to
the project folder when inside it), `python`, `datman`, `platform`; unknown values are `None`. Git
is called without a shell, with a short timeout, and may be absent.

`config.toml` holds the fields of `Config` as TOML keys. `save_config` writes only what is set
(`check_updates` only when false), paths with `/`. A wrong type or a file that is not TOML is a
`ConfigError`.

`local` and `remote` are full paths, wherever they come from: the file, `DATMAN_LOCAL` and
`DATMAN_REMOTE`, or `datman setup`. `typed_folder(text) -> Path` reads what a person typed. On
Windows it takes `/d/Data-Storage`, the way Git Bash shows that folder, for `D:/Data-Storage`, and
raises `ValueError` for a drive letter that no slash follows (`D:Data-Storage` is what Git Bash
leaves of an unquoted `D:\Data-Storage`) and for a rooted path that names no drive: Windows would
read both as a folder below wherever the command happens to run. `load_config` reports that, and
any relative folder, as a `ConfigError`. `datman setup` reports it without changing anything, and
makes a relative folder absolute against the current directory before it stores it.

### updates.py

A release is the git tag `v<version>`; `src/datman/CHANGELOG.md` (shipped inside the package) has
one `## <version>` section per release. `remind()` runs when the default store is first made and on
`configure`: it prints the notice from `update-check.json` (beside the configuration file) to
stderr once per process, and if the last look is older than `INTERVAL` it starts
`python -m datman.updates` as a detached process. That process calls `refresh()`:
`git ls-remote --tags` on the repository the installation came from (the upstream otherwise), then,
if that tag is newer than what is installed and the repository is on github.com, its changelog from
raw.githubusercontent.com. The result goes to the cache as `{"checked", "latest", "tag", "changes"}`:
Unix seconds, the version without `v`, the tag, and the changelog sections newer than the installed
version. `DATMAN_CHECK_UPDATES` set to `0`, `false`, `no` or `off` switches the look off and any
other value on, whatever the configuration says. Nothing here raises, a cache file that cannot be
read counts as no look at all, and nothing is installed except by `datman update`.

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
    # entry ids; errors and conflicts are "id: explanation" (a project that cannot be listed: "project: explanation").
    # `ok` is True without errors or conflicts; `__str__` summarises.
```

`on_event(action, entry_id)` is called per entry with `"push"`, `"pull"`, `"merge"`, `"conflict"` or
`"error"`. Listings must use `os.scandir` so that names and times come from one request per
directory (a file operation on the network drive costs about 50 ms).

### query.py

```python
def matches(entry, *, text=None, tags=None, since=None, until=None, author=None, host=None, name=None,
            where=None, hidden=False, min_priority=None, fuzzy=False) -> bool: ...
def select(entries: Iterable[Entry], *, limit: int | None = None, **filters) -> Entries: ...
class Entries(list): ...   # list of Entry with rows(), frame(), gallery(), __repr__, _repr_html_,
                           # and tag(), untag(), set_priority(), star(), hide(), note() for all of them
```

- `text`: case-insensitive substring looked for in id, name, project, author, tags, notes and the
  flattened metadata, one `dotted.key=value` line per value (so `points=41` matches); for a renamed
  entry also in the name it was sealed with. `host` and `source` are not searched. Several words
  must all match. An entry keeps this text until its name, tags or notes change, which a program
  that holds its entries (the GUI) searches about three times faster for.
- `tags`: a tag or list of tags the entry must all carry; a tag written `!x` or `-x` must be absent.
  Tags are compared without regard to case.
- `since`, `until`: date, datetime or ISO text compared with `created` (a bare date for `until`
  includes that whole day).
- `author`, `host`, `name`: case-insensitive; `name` is a substring match, the others exact.
- `where`: a callable `Entry -> bool`, or a mapping of dotted metadata path to either a value
  (equality) or a callable predicate; a missing path does not match.
- `hidden=False` drops priority below 0; `min_priority=n` keeps priority `>= n`.
- `fuzzy=True` loosens `text`. A word that is not found literally still counts, with distance 1, when
  it is found once only letters and digits are compared on both sides (`r3c2` in `R3-C2`): from 3
  such characters on, within one line of the searched text, starting where a word of the entry
  starts, and with decimal numbers kept whole. It counts with distance 2 or 3 when a word of the entry begins with it apart
  from one or two typing errors (a letter missing, added or wrong, two neighbours swapped): one error
  is allowed from 4 letters, two from 8, none in a word with a digit; an error in the first letter
  counts twice; the id is not compared. A query word without a letter (a number) is always literal.
  The distance of an entry is the sum over the words of the query; a literal match is 0.
- Order: priority descending, then (fuzzy only) distance ascending, then `created` descending, then
  the id descending. `limit=None` keeps all, `limit=n` the first `n` in that order.
- `Entries.rows()` gives one flat dict per entry (`id, name, project, created, author, host, tags,
  priority, notes, size, files` plus `meta.<dotted>` columns); `frame()` wraps it in a pandas
  DataFrame; `gallery(path=None, open_browser=True)` writes `display.gallery_page` and returns the path.
- `Entries.tag`, `untag`, `set_priority`, `star`, `hide` and `note` make the change to every entry
  of the list and return the list. An entry that cannot be changed does not keep the others from
  it: all are tried, then one `DatmanError` names those that failed and why.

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

Priority shows as `★` per level above 0, three at most, and as `hidden` below 0. HTML escapes every
value. Notebook HTML embeds previews as data URIs, downscaled with Pillow when it is installed;
without it an original is embedded only if it is a known image type of at most 400 kB. The
standalone page links previews by file URI. `meta_items(meta)` flattens metadata to dotted keys and
is also what `query` searches.

### _store.py and the module-level API

```python
class Store:
    def __init__(self, local=None, remote=None, *, author=None, host=None, project=None, mirror=True): ...
    @classmethod
    def from_config(cls, config: Config | None = None) -> "Store": ...
    def project(self, explicit: str | None = None) -> str: ...     # explicit > store default > detected; ConfigError
    def remote_ready(self) -> bool: ...
    def init(self) -> "Store": ...                                 # local root: create and mark; remote: if the folder above it exists
    def new(self, name, *, meta=None, tags=(), notes="", priority=0, project=None, created=None) -> Draft: ...
    def save(self, name, data=None, *, files=None, meta=None, tags=(), notes="", priority=0,
             preview=None, project=None, created=None) -> Entry: ...
    def get(self, ident, *, project=None) -> Entry: ...            # EntryNotFound, AmbiguousId
    def last(self, *, project=None) -> Entry | None: ...
    def find(self, text=None, *, project=None, tags=None, since=None, until=None, author=None, host=None,
             name=None, where=None, hidden=False, min_priority=None, limit=None, root="local",
             fuzzy=False) -> Entries: ...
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

`get` looks in the local root and then on the remote, in the current project first and then in
every project, so `project=` orders the search without limiting it; an id needs its first four
characters at least. `find(root=)` takes `"local"`, `"remote"` (`RemoteUnavailable` if it cannot be
reached) or `"all"` (the local copy of an entry wins; a remote that cannot be reached is left out).
`last` reads the local root only. `fetch` returns an entry that is complete locally as it is.
`remote_ready` remembers its answer for 30 seconds. With `mirror=False` sealing neither copies nor
warns.

Roots are never created implicitly: writing needs a root initialised by `datman setup` (which wants
the remote folder itself to exist) or `Store.init()`. Paths are kept below the Windows limit of 260
characters: the store gives each draft a `path_budget` of `228 - len(longest root path)`.

`datman/__init__.py` exposes the same operations as functions on a default store built from the
configuration: `new, save, get, last, find, drafts, sync, fetch, verify, status` (`status` adds
`version`), plus `store() -> Store`, the classes, the errors and `__version__`.
`configure(*, local=..., remote=..., author=..., project=..., mirror=...) -> Store` sets the default
store in code: what is not given comes from the configuration, and an explicit `None` is a value
(`remote=None` works without a remote).

### errors.py and cli.py

`DatmanError` is the base of `ConfigError`, `NotARootError`, `RemoteUnavailable`, `EntryNotFound` and
`AmbiguousId` (both also `LookupError`), `SealedError`, `IntegrityError` and `ConflictError`.
`DatmanWarning` (a `UserWarning`) is what datman warns with. Warnings go through `_util.warn`, which
attributes them to the nearest caller outside the package, so that Python shows the user's own line.

`cli.py` is the `datman` command; the README lists its sub-commands. Exit status: 0; 1 for a
`DatmanError`, a sync with conflicts or errors, a `verify` that found problems, a discard that was
declined and an update that could not be done; 2 for wrong arguments; 130 when interrupted.

`batch` changes every entry its filters find. It lists them (ten at most) and asks first; without
a terminal to ask in it changes nothing unless `-y` is given. Close matches of its words count only
with `-z`: a command that changes what it finds does not guess.

The command has to work in the shells people type into on Windows, and Git Bash is the strict one:
it removes the backslashes of an unquoted path and expands `!`. So:

- every path that datman shows a person goes through `_util.shown(path)`, which writes it with
  forward slashes on Windows (a `\\?\` path is left as it is). PowerShell, the Explorer and Python
  take that form, and it can be pasted back into Git Bash. This covers the output of the command,
  the text and HTML of `display.py`, the notice of a kept draft and the messages about the remote;
- `-T TAG` says what `-t '!TAG'` says;
- `setup` reads folders with `typed_folder` (see `config.py`);
- a console is written to as it is, while a pipe or a file gets UTF-8 (unless `PYTHONIOENCODING`
  names another encoding) and each line as soon as it is written;
- `python -m datman` is the same command, for a shell in which the environment is not active.

### gui/

`datman gui` serves one page to the browser of this computer. Three parts:

| Part | Does |
| --- | --- |
| `gui/index.py` | `Index`: every entry of the local root in memory, kept in step with the data folder |
| `gui/server.py` | `App`: what the page can ask and do, in plain values, without HTTP. `Server` and its handler: the HTTP around it |
| `gui/static/` | the page: `index.html`, `app.css`, `app.js`. Plain DOM, no library, no build step |
| `gui/__init__.py` | `run`: start a server or open the page of the one that runs |

**Nothing is stored.** The GUI holds no database and writes no file of its own into a root. What it
shows is read from the entry folders; what it changes goes through `Entry` (`tag`, `rename`,
`edit_note`, ...), so a change made in the page is the same journal event as one made from Python.
The only file it writes is `gui.json` next to the settings file: its port, its key and its process.

**The index.** Reading every record and journal takes seconds in a grown store, so it is done once,
by sixteen threads, a thousand entries at a time; the page shows what has been read so far. After
that a *look* is one directory listing per month folder: an entry whose folder name or folder time
differs from the last look is read again, one that is gone is dropped; a listing that fails drops
nothing. A folder whose record cannot be used, or names another entry, is left out and counted.
This rests on the folder
stamp (above): every change datman makes to an entry sets the time of its folder. A look that took
t seconds is trusted for 20 t and for 1.5 s at least, so looking costs a twentieth of one processor
at most (about 0.1 s per look for 17,500 entries here). Folders that could not be read, 50 at most,
are tried again at every look: the listing of an NTFS folder does not reliably tell that a file was
added inside a subfolder. The page is told their number.

**The interface** (`App`, and the same over HTTP as JSON):

| Request | Gives |
| --- | --- |
| `GET /api/state` | `state()`: projects with counts, every tag, the roots, the version of the index, a problem if there is nothing to show, and `reading`: how far the first read is (set until the first look is done, so that "nothing yet" is not taken for "nothing") |
| `GET /api/entries?q=&fuzzy=&project=&tag=&since=&until=&show=&sort=&offset=&limit=&ids=` | `entries(...)`: one page of the entries that pass the filters, their number, the tags they carry with counts, and on request the ids of all of them. Filtering is `query.select`: the page finds what `dm.find` finds. When no entry holds the words exactly, the close ones are given and `loose` says so. `show`: normal, starred, all, hidden. `sort`: priority, newest, oldest, name, largest |
| `GET /api/entry?id=` | `entry(id)`: everything about one entry: metadata as it is, the notes one by one, the removed notes, files, origin, both folder paths, the journal in words |
| `GET /api/entry/environment?id=` | the line of the environment log |
| `GET /preview/ID`, `/thumb/ID` | the preview, whole or downscaled (Pillow, else whole); served to be cached for good, since a preview never changes |
| `POST /api/act {ids, do, value}` | `act(...)`: one change to every named entry. `do`: tag, untag, priority, rename, note, edit_note, remove_note, restore_note. Eight entries are written at a time. Entries that could not be changed are named and the others changed. The answer carries a token for `undo` |
| `POST /api/undo {token}` | `undo(token)`: the reverse of what that `act` changed, entry by entry (a tag is only taken from the entries that did not carry it before). The last 30 changes can be undone until the server stops |
| `POST /api/reveal {id}` | open the entry folder in the file manager |
| `GET /api/events` | a stream that tells the version of the index whenever it changes; the page then asks again |

Listing and showing entries never touches the remote: the remote path of an entry is put together,
not looked up, and the preview is taken from the local folder only. The one exception is the
environment of an entry, asked for on a click, which `Entry.environment` may read from beside the
remote copy. Changing reaches every copy, as `Entry` does it.

**Who is answered.** The server binds 127.0.0.1. Beyond that:

- every request must carry the key: in the header `X-Datman-Key`, or in the query (`?key=`), which
  is how pictures and the event stream are asked for. `datman gui` opens the page with the key in
  the address, and it stays there. The key is random, 32 characters, made once and kept in
  `gui.json`, so the address is the same from one start to the next. It is not kept in a cookie: a
  browser sends cookies to every server of the computer, whatever its port;
- the `Host` header must name 127.0.0.1 or localhost with the port (a foreign name that resolves to
  this computer is turned away), and an `Origin` header, if there is one, must be the page's own;
- an answer that refuses closes the connection, so that what the refused request carried is never
  read as a request of its own;
- everything of an entry is put into the page as text, never as HTML, and the page allows scripts
  from its own address only (`Content-Security-Policy`). A preview is served with a policy that
  lets it run nothing, and an SVG as a file to download: it is shown inside the page, but never
  opened as a page of its own. No answer lets a browser pass the address on (`Referrer-Policy`);
- `/static/` serves three files by name from a fixed list (`app.js`, `app.css`, `icon.svg`). They
  hold nothing private and need no key;
- `/api/ping?nonce=N` needs no key either. It answers with HMAC-SHA256 of `port:N` under the key:
  proof of holding the key that does not show it.

**Two changes at once.** Changes to one entry are made one at a time (a lock per entry, taken from
a fixed set of 64): what an entry was before a change, which is what undo goes back to, is then
certain. A batch still writes eight entries at a time.

**One per computer.** `run` first tries to bind the port of last time (8642 the first time). If
that works, it serves. If the port is taken, it sends a random nonce to `/api/ping` there and
opens that page only if the answer proves the key for that port; otherwise it takes another port.
The key is therefore never sent to whoever holds the port, which may be another program or another
user of the computer. Binding first means that a start never waits for an answer from a GUI that
is not running.

**Tabs.** A browser keeps six connections to one address open, and the event stream of a tab is
one of them. A tab that is not looked at closes its stream and catches up when it is looked at
again.

**Limits.** The GUI shows the local root; entries that exist only on the remote appear after
`datman sync` pulled their stubs. Undo is kept in memory. A change that could not reach the remote
is passed on by the next sync, and the page does not say so. `datman gui` runs in the foreground of
its terminal. On Linux and macOS the address with the key is an argument of the command that opens
the browser, which other users of the computer can see in the process list for that moment. A
script and the GUI that append to the journal of one entry in the same instant are not kept apart
(two changes made in the GUI are): on Windows such a line can be torn, which readers skip and
`verify` reports.
