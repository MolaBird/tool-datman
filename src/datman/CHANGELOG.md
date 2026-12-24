# Changelog

What changed in each release of datman, newest first. A release is the git tag `v<version>`.

## 0.3.0 (2026-12-23)

- New command `datman gui`: a page in the browser for browsing, comparing and annotating every entry
  on this computer. Search as you type, filter by project, tag, time and priority, open entries in
  place, put several side by side, copy an ID, a path or the preview, and change one entry or many
  at once, with undo. It follows what is saved and changed while it is open. It needs nothing
  installed and is not loaded by `import datman`. README, "The GUI".
  Drag an entry to the right edge to compare it, hold the mouse on one and move on to select
  several, right click for the menu of an entry.
- The name and the notes of an entry can now be changed, like its tags and priority: `entry.rename`,
  `entry.edit_note`, `entry.remove_note`, `entry.restore_note`; `entry.note_list` gives the notes
  one by one. The data, the metadata and the origin stay sealed. Every change is a line in the
  journal, so the history stays, two computers merge, and nothing is lost: a removed note can be
  brought back. The folder of a renamed entry keeps its name, and a search finds both names.
- The same change to many entries: `dm.find(...).tag("x")`, `.untag`, `.star`, `.hide`,
  `.set_priority`, `.note`; on the command line `datman batch`, which lists what it found and asks
  before it changes anything.
- New commands `datman rename ID NAME`, `datman note ID --edit N TEXT` and `datman note ID --remove N`.
  `datman show` numbers the notes and tells the name an entry was sealed with.
- `datman gallery` stays as the page to keep: a single file with a search box, a snapshot of a
  search. Its previews are read from the entry folders, so it shows them on this computer only.
- An older datman reads entries changed by this one. It shows the name they were sealed with and
  the notes as first written: update every computer to see the same.

## 0.2.1 (2026-12-21)

- `dirty` is now also true when the script or notebook that saved an entry is not in the commit:
  new, or ignored by git. The commit alone could not reproduce such an entry. Before, only changes
  to tracked files counted.
- Tutorial: new section "Analysis in a project of its own": an analysis repository beside the one
  that takes the data, results that name the raw entries they came from, and a copy of the script
  kept in the entry.
- The repository is also a Claude Code plugin: its `datman` skill teaches Claude sessions in every
  project to use datman. README, "Claude Code", says how to install it.

## 0.2.0 (2026-12-19)

- datman looks for a newer release at most once a day, in the background, and says so in one line
  when there is one. Turn it off with `check_updates = false` in `~/.datman/config.toml` or
  `DATMAN_CHECK_UPDATES=0`.
- `datman update` installs the newest release, shows what changed first, and does nothing when the
  installed version is the newest (`--force` reinstalls it).
- New command `datman changelog`.
- New command `datman init` writes the project name into `datman.toml`, so that renaming the project
  folder cannot split its data. Saving without it reminds once per session.
- Package versions are recorded per project in `environment.jsonl`: one line whenever they change.
  `entry.environment` gives the versions an entry was made with.
- Fuzzy search: `dm.find(..., fuzzy=True)` forgives typing errors and different punctuation.
  `datman ls WORDS` lists close matches when nothing matches exactly; `-z` always includes them.
- Entries written by a newer format than this version knows are read with a warning to update. They
  are not annotated, and a sync reports them and leaves every copy untouched.
- Entries saved within the same second sort in the order they were saved: the first character after
  the time in an id now counts 32nds of the second.
- A `.json` data file holds everything it is given: arrays of any size are written whole, and a value
  without a JSON form is refused instead of being stored as text. Metadata is shortened as before,
  with a warning.
- A file whose path would be too long for Windows is refused when it is added to a draft, with a
  message that says what to shorten. Before, this showed only at sealing.
- Sealing refuses a draft that still holds a temporary file left by an interrupted write of
  datman's own files, not only of data files.
- `.npy` and `.npz` data files keep the name they are given, whatever its letter case.
- Warnings name the line of your script that called datman, not a line inside datman.
- Git Bash: `datman setup` refuses a path that lost its backslashes on the way through the shell
  (`D:Data-Storage`) instead of storing some other folder, and reads `/d/Data-Storage` as
  `D:/Data-Storage`. A data folder in the configuration must be a full path.
- datman prints paths with forward slashes, which Git Bash, PowerShell and the Explorer all take.
- `datman ls -T TAG` leaves out the entries that carry a tag, like `-t '!TAG'` but without the `!`
  that Git Bash would expand. The same goes for `datman gallery`.
- `python -m datman` runs the `datman` command.
- Output of the command to a pipe or a file is written line by line.
- New: `docs/TUTORIAL.md`, a walk through datman with examples that run.

## 0.1.0 (2026-12-19)

- First version: sealed entries with checksums, mirrored to a remote root; notes, tags and priority
  in an append-only journal; search, notebook cards and gallery; sync, fetch and verify; the
  `datman` command.
