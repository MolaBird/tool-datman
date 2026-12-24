---
name: datman
description: >-
  Save, find, read and annotate research data with datman, the data manager of this user's projects
  (`import datman as dm`, the `datman` command). Use when a project imports datman or has a
  datman.toml, when code saves or loads measurement or simulation data, when the user talks about
  data entries, tags, notes, stars, previews, renaming or grouping entries, the datman GUI, syncing
  to the network drive, or analysing saved data.
---

# datman

datman keeps research data as sealed entries. An entry is one folder holding the data files, a
preview image, the metadata and a checksum of every file. Each entry is kept twice: in a data folder
on the computer (local) and on a network drive (remote). Entries are found by project, tags,
metadata and text.

## First: which version, and where the docs are

The docs of the newest datman come with this skill:

- `${CLAUDE_SKILL_DIR}/../../README.md`: the reference for every function, argument, command and
  file format. Read the part you need before writing datman code; do not guess signatures.
- `${CLAUDE_SKILL_DIR}/../../docs/TUTORIAL.md`: worked examples, from setup to analysis projects.
- `${CLAUDE_SKILL_DIR}/../../src/datman/CHANGELOG.md`: what changed in each version.
- `${CLAUDE_SKILL_DIR}/../../docs/DESIGN.md`: the files on disk, for questions about the format only.

A project may have an older datman. Check it with `.venv/Scripts/python -m datman --version`
(`.venv/bin/python` outside Windows) and compare with `__version__` in
`${CLAUDE_SKILL_DIR}/../../src/datman/__init__.py`. If the project's version is older, the changelog
says what it lacks: do not use those features, or suggest `datman update` to the user. If datman is
not installed, ask before installing it with `pip install git+https://github.com/MolaBird/tool-datman.git`.

## Rules that protect the data

1. Never change anything in the data folders by hand or with shell commands: no writing, renaming,
   moving or deleting below the local or remote data folder (`datman status` names both).
2. Whatever comes later goes through datman. The name, tags, notes and priority of an entry can be
   changed: `entry.rename(name)`, `entry.tag(...)`, `entry.untag(...)`, `entry.note(text)`,
   `entry.edit_note(n, text)`, `entry.remove_note(n)`, `entry.star()`, `entry.set_priority(n)`, and
   `entry.hide()` for a failed run. The data and the metadata cannot: a wrong value in `meta` is put
   right in a note. datman has no delete, on purpose.
3. Do not run code that saves into the user's real data folders unless the user asked for that run.
   To try or test code, use a throw-away data folder (below).
4. Do not run `datman setup` or edit `~/.datman/config.toml` unless asked: it is the configuration of
   the computer.
5. Before changing many entries at once (`dm.find(...).tag(...)`, `.hide()`, ..., or `datman batch`),
   show the user which entries the filter finds and how many, and change them when they agree.
   `datman batch` lists them and asks by itself; do not pass `-y` on your own.

A throw-away data folder, in a test or a trial script:

```python
import datman as dm

dm.Store(tmp / "data", None).init()                        # an empty data folder, no network drive
dm.configure(local=tmp / "data", remote=None, project="demo")
```

In pytest, also set `DATMAN_CONFIG` to a file in `tmp_path` and `DATMAN_CHECK_UPDATES` to `0` with
`monkeypatch.setenv`. For the `datman` command in a shell, point `DATMAN_CONFIG` at a scratch file and
run `datman setup --local SCRATCH/data --no-remote --author test` in that shell first.

## Saving well

- One run, one entry, saved when the data exists:
  `dm.save(name, {"scan.csv": table}, meta={...}, tags="...", notes="...", preview=figure)`.
  The extension of a file name chooses the format (the README lists them); `files=` copies existing
  files in.
- A long run writes into a draft: `with dm.new(name, meta=...) as draft:` and files go to
  `draft.path("name")`. The entry is sealed when the block ends; if it fails, the files stay as a
  draft that `datman drafts` lists.
- Name an entry like a line in a lab book. Parameters and headline numbers go into `meta`, where
  `find(where=...)` and `.frame()` use them; arrays go into data files. Always give a preview. Tags
  group what belongs together: a sample, a campaign, a figure of a paper.
- datman records the author, the computer, the time, the repository, the commit, `dirty` and the
  script, and the package versions, by itself. Do not put these into `meta`.
- A project pins its name once with `datman init`, which writes `datman.toml` to be committed.

## Reading and finding

- `dm.get("20261214-1042")` finds an entry by id in any project (a unique start of the id is enough),
  `dm.last()` gives the newest of the project.
- `dm.find(words, project=..., tags=..., since=..., until=..., where=..., fuzzy=True)`: starred
  entries first, then the newest; hidden ones only with `hidden=True`; `project="*"` searches all.
- `entry.read("scan.csv")` loads a file by its extension, `entry.path(name)` gives the file to any
  other library, and `entry.meta`, `entry.notes`, `entry.files`, `entry.source` and
  `entry.environment` hold the rest.
- In a terminal: `datman ls`, `datman ls -A` for every project, `datman show ID`.
- `datman gui` is the user's page for browsing, comparing and annotating entries in the browser.
  Suggest it when they want to look through data, compare runs or tag many entries by eye. Do not
  start it yourself unless asked: it runs until it is stopped and opens a browser window.

## Analysis

Analysis lives in a repository of its own, not in the project that takes the data:
`ana-<experiment>/studies/<date>_<question>/` holds one script or notebook per question, and `lib/`
holds the functions that several studies use. A study that has saved a result is copied, not
rewritten, to try another method. A result entry:

- names the entries it came from: `meta={"source": [raw.id, ...], "method": ...}`;
- keeps a copy of its script: `files={"code/fit.py": Path(__file__)}` (for a notebook, its path,
  after saving it);
- leaves a pointer on the raw entry: `raw.note(...)`.

Section 14 of the tutorial shows all of it.

## Command lines for the user

The user types into Git Bash in VS Code. Write every command so that it works there: paths with
forward slashes (`D:/Data-Storage`), never a `!` (leave a tag out with `datman ls -T TAG`). When
`datman` is not found, the project's environment is not active: `source .venv/Scripts/activate`, or
use `python -m datman`.
