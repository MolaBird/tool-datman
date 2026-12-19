# datman

Sealed, searchable storage for research data.

One call saves a dataset (raw files, metadata, notes and a preview image) as one folder outside the
project repository: on this computer, and on the backed-up network drive. A saved entry can no
longer be changed. Notes, tags and a priority can still be added, and every entry of every project
can be searched by any of them.

```python
import datman as dm

entry = dm.save(
    "ring R3-C2, TE sweep",
    {"scan.csv": table, "scan.npz": {"x": x, "y": y}},   # file name -> object
    meta={"device": "R3-C2", "laser": {"power_mW": 1.5}},
    tags="cavity, TE",
    notes="fiber re-aligned before this run",
    preview=figure,                                       # a matplotlib figure
)

dm.find("R3-C2", tags="good")          # search later, from any project
```

datman needs Python 3.11 or newer and has no dependencies. numpy, pandas, matplotlib and Pillow are
used when the project has them.

## Install

In the environment of each project that saves data:

```
pip install git+https://github.com/<your-user>/datman.git
```

`datman update` later reinstalls the newest version from the same place. On the computer that holds
this repository, `pip install -e C:\path\to\tool-data_management` follows the working copy directly.

## Set up a computer (once)

```
datman setup
```

It asks for the data folder on this computer (the *local* root), the data folder on the network
drive (the *remote* root) and your name, and writes them to `~/.datman/config.toml`. Without
questions:

```
datman setup --local D:\Data-Storage --remote S:\sun\heyi9618\Data-Storage --author "Ruiheng Yin"
```

`datman status` shows the result. Both roots have the same layout; the remote may be missing, in
which case everything stays local until it is added.

## Saving

**In one call**, as above. `data` maps file names to objects, and the extension decides the format:

| Extension | Accepts |
| --- | --- |
| any | `bytes` (written as they are), a `Path` (the file is copied), an object with `to_file(path)` such as tidy3d's |
| `.json` | anything made of dicts, lists, numbers and text (numpy values included) |
| `.csv` | a pandas DataFrame, a dict of equal-length columns, a 2-D or structured numpy array, text |
| `.npy`, `.npz` | a numpy array; a dict of arrays |
| `.txt` `.md` `.log` | text |
| `.png` `.jpg` `.pdf` `.svg` | a matplotlib figure or a PIL image |

Existing files and folders are copied in with `files=`: one path, a list of paths, or
`{"new_name.h5": path}`.

**While the data comes in**, keep a draft open and write into it with any library:

```python
with dm.new("overnight drift", meta={"sample": "W12"}, tags="drift") as draft:
    with h5py.File(draft.path("traces.h5"), "w") as file:    # draft.path() -> a path below data/
        ...
    draft.put("summary.json", summary)
    draft.add("C:/instrument/export", "raw")                 # copy a file or a folder in
    draft.meta["duration_s"] = elapsed                       # metadata can still change
    draft.preview(figure)
# sealed here, when the block ends
entry = draft.entry
```

If the block fails, nothing is lost: the draft stays on disk with everything written so far and
datman prints where. `datman drafts` lists such drafts, `datman drafts --seal ID` turns one into an
entry, `--discard ID` deletes it. A `dm.save()` that fails half-way behaves the same.

**What is recorded without asking**: an id, the creation time, the author and computer, the project,
and where the data came from (git repository, commit, whether there were uncommitted changes, the
running script or notebook, the Python and datman versions).

**The project** is the name of the folder that holds `.git` (`exp-cavity_scan`). To choose another,
put a `datman.toml` with `project = "name"` into the project folder, or pass `project="name"`.

**Metadata** is any nested dict. Numbers, text, lists, numpy values, dates, paths and dataclasses are
stored as JSON. Arrays above 10 000 elements belong in data files, not in metadata.

`dm.save(..., created="2025-03-14T10:30")` backdates an entry when older data is imported.

## What an entry is on disk

```
D:\Data-Storage\
  exp-cavity_scan\
    2026-12\
      20261219-094831-1hmz_ring-R3-C2-TE-sweep\
        entry.json        the sealed record: all metadata and a SHA-256 checksum of every file
        preview.png
        data\             your files, exactly as written
          scan.csv
          scan.npz
        journal.jsonl     notes, tags and priority changes added later, one line each
```

Everything is plain files, so an entry can be opened in Explorer or read by any program without
datman. There is no database: the folders are the only source of truth. `docs/DESIGN.md` describes
the format in full.

## Finding and reading

```python
dm.find()                                   # this project, most important first, then newest
dm.find("lorentzian R3-C2")                 # every word must occur in the name, tags, notes or metadata
dm.find(tags=["good", "!draft"])            # carrying "good", not carrying "draft"
dm.find(since="2026-12-01", until="2026-12-16", author="Ruiheng Yin")
dm.find(where={"laser.power_mW": 1.5})      # a metadata value; a function also works:
dm.find(where={"Q_loaded": lambda q: q > 3e5})
dm.find(project="*")                        # every project
dm.find(hidden=True)                        # include hidden entries

entry = dm.get("20261219-0948")             # the id, or enough of its first characters
entry = dm.last()                           # the newest entry of this project

entry.meta["device"]; entry.notes; entry.tags; entry.created; entry.source["commit"]
entry.files                                 # ('scan.csv', 'scan.npz')
entry.read("scan.csv")                      # DataFrame, array, dict or text, by extension
entry.path("scan.npz")                      # the file itself, for any library
entry.folder                                # the entry folder
```

In a notebook, an entry shows as a card with its preview and a search result as a gallery of cards.
`dm.find(...).frame()` gives a pandas DataFrame with one column per metadata value, and
`dm.find(...).gallery()` writes a standalone page with all previews and a search box.

## Notes, tags and priority

A sealed entry never changes, but it can be annotated. Annotations are appended to `journal.jsonl`
with your name, the computer and the time. Nothing is ever overwritten, so the history stays.

```python
entry.note("resonance at 1550.12 nm, clean lorentzian")
entry.tag("good", "paper").untag("todo")
entry.star()             # priority 1: listed before everything else
entry.hide()             # priority -1: left out of searches unless hidden=True
entry.set_priority(2)    # any whole number; higher comes first, 0 is normal
```

There is no delete: an entry that went wrong is hidden, not removed.

## Two copies, several computers

- **Saving mirrors.** A sealed entry is copied to the remote at once and checked against its
  checksums. If the network drive is away, datman warns and keeps the entry local.
- **`datman sync`** catches up in both directions: it pushes entries the remote lacks, merges notes
  and tags made on either side, and pulls a *stub* (record, preview and notes, without the data) of
  every entry made on another computer, so that all entries can be searched everywhere.
- **`datman fetch ID`** brings the data of a stub to this computer. Without it, `entry.read()` and
  `entry.path()` reach for the file on the remote directly.

On a second computer: install, `datman setup`, `datman sync`.

Copying to the network drive takes about 0.3 s per file plus the transfer (measured here: 2.3 s for
an entry of five small files, 4.7 s with a 16 MB file). For entries of hundreds of files, set
`mirror = false` in the configuration and run `datman sync` when it suits.

## Safety

- After sealing, every file is read-only, and `entry.json` holds the size and SHA-256 of each one
  plus a seal over the record itself.
- `datman verify` reads every file and compares (`--quick`: sizes only, `--remote`: the copies on
  the network drive). It names each file that is missing, altered or does not belong.
- Copies are made beside their destination and renamed into place once their checksums are right.
  An existing file is never overwritten, on either root.
- A draft is sealed in one step (a folder rename), so a half-written entry never appears among the
  entries.

The read-only flag is a seat belt against accidents, not a lock; the checksums are what proves that
data is unchanged.

## Command line

`datman COMMAND -h` explains each command. An ID may be shortened to its first characters.

| Command | Does |
| --- | --- |
| `datman setup` | set the data folders and your name on this computer |
| `datman status` | configuration, number of entries per project, drafts, what is not on the remote yet |
| `datman ls [WORDS] [-t TAG] [--since D] [--until D] [--starred] [--hidden] [-A]` | list entries (`-A`: every project, `--remote`: also look on the remote) |
| `datman show ID` | everything about one entry |
| `datman open ID` | open the entry folder in the file manager |
| `datman note ID TEXT`, `tag ID TAG...`, `untag ID TAG...` | annotate |
| `datman star ID...`, `hide ID...`, `priority ID LEVEL` | set the priority |
| `datman gallery [filters as for ls]` | write the preview page and open it |
| `datman sync [-p PROJECT] [--pull stubs\|full\|none] [--deep]` | bring this computer and the remote in step |
| `datman fetch ID` | bring the data files of an entry here |
| `datman verify [-A] [--remote] [--quick]` | check entries against their checksums |
| `datman drafts [--seal ID \| --discard ID]` | unfinished entries |
| `datman update` | install the newest datman |

```
$ datman ls -A
   ID                    CREATED           PROJECT                      NAME                  TAGS                 SIZE
★  20261219-094831-1hmz  2026-12-19 09:48  exp-cavity_scan              ring R3-C2, TE sweep  TE, cavity, good  22.6 kB
   20261219-094832-6n53  2026-12-19 09:48  sim-tantala_grating_coupler  grating coupler v7                         25 B
```

## Configuration

`~/.datman/config.toml`, written by `datman setup`:

```toml
local = "D:/Data-Storage"
remote = "S:/sun/heyi9618/Data-Storage"
author = "Ruiheng Yin"
mirror = true
```

The environment variables `DATMAN_LOCAL`, `DATMAN_REMOTE`, `DATMAN_AUTHOR` and `DATMAN_PROJECT`
override the file, and `DATMAN_CONFIG` names another file. In code,
`dm.configure(local=..., remote=...)` sets the store for the running session.

## Worth knowing

- Windows refuses paths beyond 260 characters. datman checks this when sealing and says which
  names to shorten; the entry name contributes at most 40 characters to the folder name.
- File names must work on Windows and on a network drive: none of `< > : " | ? *`, no trailing dot
  or space. This is checked when a file is added and again when sealing.
- Links are not sealed: an entry holds its own copy of every file.

## Development

```
pip install -r requirements.txt
pytest
```

The package is in `src/datman`, the tests in `tests`, the format and module contracts in
`docs/DESIGN.md`.
