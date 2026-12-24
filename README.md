# datman

Sealed, searchable storage for research data.

One call saves a dataset (raw files, metadata, notes and a preview image) as one folder outside the
project repository: on this computer, and on the backed-up network drive. The data and metadata of
a saved entry can no longer be changed. Its name, tags, notes and priority stay yours to change, and
every entry of every project can be searched by any of them, from Python, the command line, or a
page in the browser (`datman gui`).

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

dm.find("R3-C2", tags="good")          # search later (project="*": in every project)
```

datman needs Python 3.11 or newer and has no dependencies. numpy, pandas, matplotlib and Pillow are
used when the project has them.

New here? [docs/TUTORIAL.md](docs/TUTORIAL.md) walks through all of it, from the first saved
measurement to a second computer, with examples that run as they are. This page is the reference.

## Install

In the environment of each project that saves data:

```
pip install git+https://github.com/MolaBird/tool-datman.git
```

On the computer that holds this repository, `pip install -e C:/path/to/tool-datman` follows the
working copy directly.

### The terminal

The `datman` command belongs to the Python environment it was installed into, so that environment
has to be active in the terminal: `(.venv)` at the prompt. VS Code activates it in a new terminal
once it is the selected interpreter. By hand it is `source .venv/Scripts/activate` in Git Bash and
`.venv/Scripts/Activate.ps1` in PowerShell. `python -m datman` is the same command, for any Python
that has datman.

Every command line on this page can be typed as it stands into Git Bash and into PowerShell. Two
rules keep your own that way:

- **Paths take forward slashes:** `D:/Data-Storage`. Git Bash removes the backslashes of
  `D:\Data-Storage` unless the path stands in single quotes, and `datman setup` refuses what is left
  of such a path. `/d/Data-Storage`, the way Git Bash itself shows the folder, is understood as
  well. datman prints paths with forward slashes, so that they can be pasted back.
- **No `!`:** Git Bash takes it for the recall of an earlier command. To leave a tag out of a
  listing, write `-T TAG`, or `-t '!TAG'` in single quotes.

### Updates

datman looks for a newer release at most once a day. The look happens in a background process the
first time datman is used that day, so it never slows a script and fails silently when offline (it
needs `git`). From then on, each script or notebook that uses datman, and each `datman` command that
reads the store, says once that a newer version exists:

```
datman 0.4.0 is available (this is 0.3.0). Update: `datman update`. What changed: `datman changelog`.
```

`datman update` shows what changed and installs that release from the repository this installation
came from; nothing is ever installed on its own. An editable installation is left as it is: there,
`git pull` in the working copy is the update. `datman changelog` shows the update log: the releases
not installed yet, then those that are. To turn the look off, put `check_updates = false` in the
configuration or set `DATMAN_CHECK_UPDATES=0`.

A release is a git tag `v<version>` on the repository. To publish one: raise `__version__` in
`src/datman/__init__.py`, add a section to `src/datman/CHANGELOG.md`, commit, then
`git tag v<version>` and `git push origin main --tags`.

### Claude Code

This repository is also a Claude Code plugin. Its `datman` skill teaches Claude sessions in every
project how to use datman and which rules protect the data, without the docs being pasted in.
Install it once per computer, in Claude Code:

```
/plugin install datman --marketplace MolaBird/tool-datman
```

Then let it follow this repository: in `/plugin`, tab *Marketplaces*, select `tool-datman` and turn
on auto-update. Each new session then picks up what was pushed here. The skill reads this README,
the tutorial and the changelog from its own copy of the repository, so it never needs updating on
its own. The skill is `skills/datman/SKILL.md`; `claude plugin validate .` checks the plugin.

## Set up a computer (once)

```
datman setup
```

It asks for the data folder on this computer (the *local* root), the data folder on the network
drive (the *remote* root) and your name, and writes them to `~/.datman/config.toml`. Without
questions:

```
datman setup --local D:/Data-Storage --remote S:/sun/heyi9618/Data-Storage --author "Henry Yin"
```

`datman status` shows the result. Both roots have the same layout. datman creates the local folder,
but never a folder on the network drive: create that one first. While the remote is missing or
cannot be reached, everything stays local, and `datman sync` copies it over later.
`datman setup --no-remote` does without a remote altogether.

## Saving

**In one call**, as above. `data` maps file names to objects, and the extension decides the format:

| Extension | Accepts |
| --- | --- |
| any | `bytes` (written as they are), a `Path` (the file is copied), an object with `to_file(path)` such as tidy3d's |
| `.json` | dicts, lists, numbers and text; numpy numbers and arrays of any size, dates and paths. NaN and infinity become `null`. What has no JSON form is refused, never shortened |
| `.csv` | a pandas DataFrame, a dict of equal-length columns, a 2-D or structured numpy array, text |
| `.npy`, `.npz` | a numpy array; a dict of arrays (compressed) |
| `.txt` `.md` `.log` | text |
| `.png` `.jpg` `.jpeg` `.pdf` `.svg` | a matplotlib figure; a PIL image (not as `.svg`) |

A name may hold folders (`"sweep/scan.csv"`, with forward slashes). Text is content, never a path:
give a file as `Path(...)` or with `files=`. Anything else raises a `TypeError` that says how to
write the file yourself.

Existing files and folders are copied in with `files=`: one path, a list of paths, or
`{"new_name.h5": path}`. The originals stay where they are.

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
datman prints where (a draft that holds no file yet is dropped). `datman drafts` lists such drafts,
`datman drafts --seal ID` turns one into an entry, `--discard ID` deletes it. A `dm.save()` that
fails half-way behaves the same. Besides `meta`, a draft's `tags`, `notes` and `priority` can change
until it is sealed.

**What is recorded without asking**: an id, the creation time, the author and computer, the project,
and where the data came from (git repository, commit, whether there were uncommitted changes, the
running script or notebook, the Python and datman versions).

**Package versions** are kept once per project, not per entry: `environment.jsonl` in the project's
data folder gets a line with every installed package and its version the first time you save, and
another line only when a version has changed since (with what changed and when). Each entry points
at its line, and `entry.environment["packages"]["tidy3d"]` answers which version made it (names as
pip lists them, in lower case; `entry.environment` is `None` when no log within reach holds that line).

**The project** is the name of the folder that holds `.git` (`exp-cavity_scan`), looked for from the
folder the script is started in upwards. Run `datman init` once in each project: it writes that name
into a `datman.toml` there, so that renaming the folder or cloning it under another name cannot split
the project's data. Commit the file. `datman init NAME` chooses another name, and `project="name"`
overrides it for one call. Until a project is pinned, saving reminds you once per session. Outside
any project, saving needs `project=`, and searches cover every project.

**Metadata** is any nested dict. Numbers, text, lists, numpy values, dates, paths and dataclasses are
stored as JSON. Metadata is never refused, so what does not fit is shortened: an array above 10 000
elements is replaced by a note that says so (with a warning: it belongs in a data file), and an
object datman does not know by the first 1000 characters of its text.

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
        journal.jsonl     changes of name, tags, notes and priority made later, one line each
    environment.jsonl     the package versions of this project over time
```

Everything is plain files, so an entry can be opened in Explorer or read by any program without
datman. There is no database: the folders are the only source of truth. `docs/DESIGN.md` describes
the format in full.

## Finding and reading

```python
dm.find()                                   # this project, most important first, then newest
dm.find("lorentzian R3-C2")                 # every word must occur in the entry (see below)
dm.find(tags=["good", "!draft"])            # carrying "good", not carrying "draft"
dm.find(since="2026-12-01", until="2026-12-16", author="Henry Yin")
dm.find(name="sweep", host="LAB-PC")        # part of the name; the computer that saved it
dm.find(where={"laser.power_mW": 1.5})      # a metadata value; a function also works:
dm.find(where={"Q_loaded": lambda q: q > 3e5})
dm.find(where=lambda entry: "scan.csv" in entry.files)   # or a function of the whole entry
dm.find(project="*")                        # every project
dm.find(hidden=True)                        # include hidden entries
dm.find(min_priority=1, limit=10)           # starred entries only, ten at most
dm.find(root="all")                         # also entries that exist only on the remote
dm.find("lorentizan r3c2", fuzzy=True)      # forgive typing errors and other punctuation ("R3-C2")

entry = dm.get("20261219-0948")             # the id, or its first characters (four at least)
entry = dm.last()                           # the newest entry of this project that is not hidden

entry.meta["device"]; entry.notes; entry.tags; entry.created; entry.source["commit"]
entry.files                                 # ('scan.csv', 'scan.npz')
entry.read("scan.csv")                      # DataFrame, array, dict or text, by extension
entry.path("scan.npz")                      # the file itself, for any library
entry.folder                                # the entry folder
```

**Words** are looked for in the id, name, project, author, tags, notes and metadata (keys and
values), in any case and also inside longer words: `rating` finds "grating". A search covers the
project of the current folder and the entries on this computer, which includes the stubs that
`datman sync` pulls of entries made elsewhere.

**Fuzzy search.** A search takes every word literally. With `fuzzy=True` a word also counts when the
entry punctuates it differently (`r3c2` finds "R3-C2", `timeconstant` finds "time_constant") or when
it is mistyped: one typing error in a word of 4 to 7 letters, two in a longer one, an error in the
first letter counting twice. A number is always taken as written, so `1550` does not find 1551, and a
word with a digit in it (`r3c2`) gets no typing errors. Among entries of the same priority, the more
literal matches come first.
`datman ls WORDS` does this by itself when nothing matches exactly, and says so; `-z` lists the close
matches along with the exact ones. A fuzzy search takes up to a tenth longer.

In a notebook, an entry shows as a card with its preview and a search result as a gallery of cards.
`dm.find(...).frame()` gives a pandas DataFrame with one row per entry and one column per metadata
value (`rows()` gives the same as plain dicts). `dm.find(...).gallery()` writes a single page with
all previews and a search box and opens it in the browser. It is a snapshot to keep; the previews
are read from the entry folders, so it shows them on this computer only. For everyday browsing there
is the GUI.

`entry.read` loads `.json`, `.txt` `.md` `.log`, `.npy`, `.npz` and `.csv` (a DataFrame; text without
pandas) and gives bytes for anything else. A plain array saved as `.csv` has no header line, which
`read` would take its first row for: read it with `numpy.loadtxt(entry.path(name), delimiter=",")`,
or save arrays as `.npy`.

## The GUI

```bash
datman gui
```

opens a page in the browser for browsing, comparing and annotating every entry on this computer. It
starts from any folder, shows all projects, and follows what is saved or changed while it is open,
whether by the page, a script, the command line or a sync.

![An entry opened in the datman GUI](docs/gui-browse.png)

- **Find.** The search box takes the words of `dm.find` and searches as you type; when no entry
  holds them exactly the close ones are listed, and "fuzzy" lists those always. On the left:
  projects (Ctrl+click picks several), what to show (normal, starred, all, hidden), a time range,
  and the tags of the listed entries with their counts. A click on a tag asks for it, a second click
  excludes it, a third lets go. The order is chosen at the top. The filters are kept in the address
  of the page, so a view can be bookmarked.
- **Look.** A click opens an entry where it stands: preview, notes, tags, the metadata as a tree
  whose branches fold, files, origin and history. There is a list and a grid layout. A click on a
  preview shows it large; the arrow keys step through the previews.
- **Compare.** Drag an entry sideways to the right edge of the window and it joins the comparison there:
  the previews side by side and one line per metadata value, the differing ones marked.
  "differences only" leaves out the rest, "Wide" gives it the window. It stays while you browse
  on, and after a reload.
- **Copy.** "Copy" gives the ID, the line `dm.get("...")`, the local path, the remote path, the
  preview as an image, or the name. A click on a metadata value copies it.
- **Change.** Star, hide, rename, tag, and add, edit or remove notes. A right click on an entry
  opens its menu. Every change offers "Undo" (also Ctrl+Z) and goes to the journal like any other.
- **Many at once.** Drag up or down over entries, or start in the empty space beside them, and
  what the drag passes is selected; or tick entries (Shift+click takes a range, "select all" every
  entry that matches). The bar that appears stars, hides, tags, untags or annotates all of them;
  tagging a selection is how entries are grouped. Dragging a selected entry sideways takes the
  selection along to the comparison.
- **Keys.** `/` search, `j` `k` next and previous, Enter open, `x` select, `s` star, `p` compare,
  `c` copy the ID, Esc.

![Three entries compared](docs/gui-compare.png)

`datman gui` runs until Ctrl+C in its terminal. Started again while it runs, it opens the same page.
`--no-browser` prints the address without opening it, `--port N` chooses the port (8642 otherwise).

- **For this computer only.** The page is served to 127.0.0.1 and to nobody without the key in the
  address that `datman gui` opens. The key stays in that address, so a bookmark of the page works;
  it is kept in `gui.json` next to the settings file.
- **What it shows.** The entries in the local folder, with the stubs of entries from other
  computers. The first start of a large store reads every record: about 10 s for 17,500 entries
  here, longer from a cold disk, and the page fills while it reads.
- **Where a change goes.** To both copies, as everywhere in datman. When the remote cannot be
  reached, to this computer, and the next `datman sync` passes it on.
- **Weight.** No dependencies and no build step. With Pillow the small previews of the list are
  downscaled. `import datman` does not load the GUI.

## Name, tags, notes and priority

The data, the metadata and the origin of an entry are sealed. Its name, tags, notes and priority are
your judgement of it and can be changed at any time. Each change is one line in `journal.jsonl` with
your name, the computer and the time; lines are only ever added. The history therefore stays, two
computers that both changed an entry merge on `datman sync`, and nothing is lost: a note that was
removed can be brought back.

```python
entry.note("resonance at 1550.12 nm, clean lorentzian")
entry.tag("good", "paper").untag("todo")
entry.star()             # priority 1: listed before everything else
entry.hide()             # priority -1: left out of searches unless hidden=True
entry.set_priority(2)    # any whole number; higher comes first, 0 is normal

entry.rename("ring R3-C2, TE sweep, 2 nm span")
entry.note_list          # the notes one by one: each has at, by, text, id, edited
entry.edit_note(-1, "resonance at 1550.12 nm")   # 1 is the first note, -1 the last
removed = entry.note_list[0]
entry.remove_note(removed)
entry.restore_note(removed)

dm.find(tags="todo", since="2026-12-01").tag("batch-3")   # the same change to all that is found
dm.find("misaligned").hide()                              # also untag, star, set_priority, note
```

- **Renaming** changes the name that is shown and searched. The folder keeps the name it was sealed
  with, since the id is what identifies an entry; `entry.record["name"]` still holds that name and a
  search finds the entry by either.
- **Metadata cannot be edited.** A wrong value is put right in a note.
- **There is no delete.** An entry that went wrong is hidden, not removed.
- **Mixed versions.** datman before 0.3 reads such entries but shows the sealed name and the notes
  as first written. Update every computer to see the same.

## Two copies, several computers

- **Saving mirrors.** A sealed entry is copied to the remote at once and checked against its
  checksums. If the network drive is away, datman warns and keeps the entry local.
- **`datman sync`** catches up in both directions: it pushes entries the remote lacks, merges notes
  and tags made on either side, and pulls a *stub* (record, preview and notes, without the data) of
  every entry made on another computer, so that all entries can be searched everywhere.
- **`datman fetch ID`** brings the data of a stub to this computer. Without it, `entry.read()` and
  `entry.path()` reach for the file on the remote directly.

On a second computer: install, `datman setup`, `datman sync`. Every command is also a function:
`dm.sync()`, `dm.fetch(id)`, `dm.verify()`, `dm.drafts()`, `dm.status()`.

Copying to the network drive takes about 0.3 s per file plus the transfer (measured here: 2.3 s for
an entry of five small files, 4.7 s with a 16 MB file). For entries of hundreds of files, set
`mirror = false` in the configuration and run `datman sync` when it suits.

## Safety

- After sealing, every file is read-only, and `entry.json` holds the size and SHA-256 of each one
  plus a seal over the record itself.
- `datman verify` reads every file and compares (`--quick`: sizes only, `--remote`: the copies on
  the network drive). It names each file that is missing, altered or does not belong.
- A copy is written under a temporary name on the destination drive and renamed into place once the
  bytes that were read match the recorded size and SHA-256. A sealed file is never overwritten, on
  either root; `journal.jsonl` and `environment.jsonl` only grow, by merging both sides.
- A draft is sealed in one step (a folder rename), so a half-written entry never appears among the
  entries.

The read-only flag is a seat belt against accidents, not a lock; the checksums are what proves that
data is unchanged.

## Command line

`datman COMMAND -h` explains each command. An ID may be shortened to its first characters (four at
least). A command that fails, `verify` that finds problems and `sync` that meets a conflict or an
error end with exit status 1.

| Command | Does |
| --- | --- |
| `datman setup` | set the data folders and your name on this computer |
| `datman init [NAME]` | fix the project name of this folder in `datman.toml` |
| `datman status` | configuration, number of entries per project, drafts, what is not on the remote yet |
| `datman ls [WORDS] [-z] [-t TAG] [-T TAG] [--since D] [--until D] [--author A] [--starred] [--hidden] [-p PROJECT \| -A] [-n N] [--remote]` | list entries: 30 unless `-n` says otherwise (`-n 0`: all). `-t`: carrying this tag, `-T`: not carrying it, `-A`: every project, `--remote`: also look on the remote, `-z`: also close matches of WORDS, which are listed anyway when nothing matches exactly |
| `datman show ID` | everything about one entry |
| `datman open ID` | open the entry folder in the file manager |
| `datman note ID TEXT`, `note ID --edit N TEXT`, `note ID --remove N` | add a note; replace the text of note N; take note N away. N is the number of the note in `datman show`: 1 for the first, -1 for the last |
| `datman tag ID TAG...`, `untag ID TAG...` | add and remove tags |
| `datman rename ID NAME` | give the entry another name; its id and its folder stay as they are |
| `datman star ID...`, `hide ID...`, `priority ID LEVEL` | set the priority |
| `datman batch [filters as for ls] [--add-tag TAG] [--remove-tag TAG] [--star \| --hide \| --priority LEVEL] [--note TEXT] [-y]` | make the same change to every entry that matches: it lists them and asks first (`-y`: without asking). Close matches of WORDS count with `-z` only |
| `datman gui [--port N] [--no-browser]` | browse, compare and annotate the entries of this computer in the browser |
| `datman gallery [filters as for ls] [-o FILE]` | write a single page with the previews, to keep, and open it |
| `datman sync [-p PROJECT] [--pull stubs\|full\|none] [--deep]` | bring this computer and the remote in step |
| `datman fetch ID` | bring the data files of an entry here |
| `datman verify [-p PROJECT \| -A] [--remote] [--quick]` | check entries against their checksums |
| `datman drafts [--seal ID \| --discard ID [-y]]` | unfinished entries (`--discard` asks first) |
| `datman update [--force]` | install the newest release of datman |
| `datman changelog` | what changed in each version |
| `datman --version` | the installed version |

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
author = "Henry Yin"
mirror = true
```

Three more keys can be added by hand: `host` (the name of this computer in the entries; default: its
network name), `project` (one project for everything saved from this computer) and `check_updates`.

`local` and `remote` are full paths. A relative one is refused when the configuration is read, and
so is one that lost its backslashes on the way through Git Bash (`D:Data-Storage`).

The environment variables `DATMAN_LOCAL`, `DATMAN_REMOTE`, `DATMAN_AUTHOR` and `DATMAN_PROJECT`
override the file, `DATMAN_CHECK_UPDATES` switches the look for updates, and `DATMAN_CONFIG` names
another file. In code, `dm.configure(local=..., remote=..., author=..., project=..., mirror=...)`
sets the store for the running session; `remote=None` turns the remote off.

## Worth knowing

- An id is `YYYYMMDD-HHMMSS-xxxx`: the local time of creation and four more characters, the first
  of which counts 32nds of the second. Ids therefore sort by age, also when several entries are saved
  within one second.
- Windows refuses paths beyond 260 characters. datman keeps every path within about 228, root
  folder included (the rest is room for its own temporary names), and says which name to shorten: when a
  file is added, and again when sealing. The entry name contributes at most 40 characters to the
  folder name.
- File names must work on Windows and on a network drive: none of `< > : " | ? * \`, no trailing
  dot or space, no name that Windows reserves (`CON`, `NUL`, `COM1` ...), no two names that differ
  only in upper and lower case. This is checked when a file is added and again when sealing.
- A draft with a symbolic link in it is refused at sealing: an entry holds its own copy of every
  file.
- `Thumbs.db`, `desktop.ini` and `.DS_Store` never count as part of an entry.

## Development

```
pip install -r requirements.txt
pytest
```

The package is in `src/datman`, the tests in `tests`, the format and module contracts in
`docs/DESIGN.md`.
