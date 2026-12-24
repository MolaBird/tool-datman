# datman tutorial

A walk through datman, from the first saved measurement to a second computer. Every example runs as
it is. [README.md](../README.md) is the compact reference; [DESIGN.md](DESIGN.md) describes the files
on disk.

**What you need.** Python 3.11 or newer. datman itself needs nothing else. The examples also use
numpy and matplotlib, and pandas for tables.

**How to read the examples.** A line that starts with `$` is typed into a terminal, and what follows
it is what datman prints. Every such line can be typed as it stands into Git Bash and into
PowerShell. The Python examples build on each other: run them in order, in one script or notebook
per project. The instrument and the solver in them are stand-ins that make their numbers up, so no
lab is needed. Your ids, dates and folders will differ from the ones shown.

## Contents

- [datman tutorial](#datman-tutorial)
  - [Contents](#contents)
  - [1. Set up a computer](#1-set-up-a-computer)
  - [2. Set up a project](#2-set-up-a-project)
  - [3. Save an entry](#3-save-an-entry)
  - [4. Read it back](#4-read-it-back)
  - [5. Add what you learn later](#5-add-what-you-learn-later)
  - [6. A measurement that takes all night](#6-a-measurement-that-takes-all-night)
  - [7. A parameter sweep](#7-a-parameter-sweep)
  - [8. Bring in data you already have](#8-bring-in-data-you-already-have)
  - [9. Find entries](#9-find-entries)
  - [10. Browse, compare and annotate in the browser](#10-browse-compare-and-annotate-in-the-browser)
  - [11. A second computer](#11-a-second-computer)
  - [12. Check that nothing has changed](#12-check-that-nothing-has-changed)
  - [13. Which code, which versions](#13-which-code-which-versions)
  - [14. Analysis in a project of its own](#14-analysis-in-a-project-of-its-own)
  - [15. Keep datman up to date](#15-keep-datman-up-to-date)
  - [16. Habits that pay off](#16-habits-that-pay-off)
  - [17. When something goes wrong](#17-when-something-goes-wrong)
  - [18. Cheat sheet](#18-cheat-sheet)

## 1. Set up a computer

Once per computer. Open a terminal in the project that will save data: in VS Code, *Terminal → New
Terminal*, with Git Bash or PowerShell. The Python environment of the project has to be active in
it, which shows as `(.venv)` at the prompt (section 17 says what to do when it is not). Install
datman into that environment:

```text
$ pip install git+https://github.com/MolaBird/tool-datman.git
```

datman keeps every entry twice: in a folder on this computer (the *local* root) and in a folder on a
backed-up network drive (the *remote* root). Create the folder on the network drive yourself, since
datman never creates one there, then name both:

```console
$ datman setup --local D:/Data-Storage --remote S:/Data-Storage --author "Henry Yin"
datman is set up on this computer
  config  C:/Users/henry/.datman/config.toml
  local   D:/Data-Storage
  remote  S:/Data-Storage
  author  Henry Yin
```

Write the folders with forward slashes, as here. Windows takes them everywhere, and Git Bash takes
nothing else: it removes the backslashes of `D:\Data-Storage` unless the path stands in single
quotes. datman refuses what is left of such a path and changes nothing. `/d/Data-Storage`, the way
Git Bash itself shows that folder, works as well. For the same reason datman prints every path with
forward slashes: it can be pasted back into either terminal.

`datman setup` without arguments asks for the three values instead. `datman status` shows at any
time what is set and what is stored:

```console
$ datman status
config    C:/Users/henry/.datman/config.toml
author    Henry Yin
host      OFFICE-PC
local     D:/Data-Storage  (ready)
remote    S:/Data-Storage  (ready)
mirror    on: an entry is copied to the remote when it is saved
project   none found for this folder
entries   0 on this computer
drafts    none
unsynced  none: everything is on the remote
version   0.3.0
```

No network drive? `datman setup --local D:/Data-Storage --no-remote` keeps everything on this
computer. A remote can be added later by running `datman setup` again; `datman sync` then copies
over what is already there.

## 2. Set up a project

Once per project. A *project* is one piece of research, normally one git repository:
`exp-cavity_scan`, `sim-coupler`. Its entries go into a folder of that name in each root.
Fix the name, in the project folder:

```console
$ cd ~/CodeSpace/exp-cavity_scan
$ datman init
this project is 'exp-cavity_scan' from now on, whatever its folder is called
  wrote C:/Users/henry/CodeSpace/exp-cavity_scan/datman.toml: commit it, so that every computer uses the same name
```

Commit `datman.toml`. Without it datman takes the name of the folder that holds `.git`, which works
until that folder is renamed or cloned under another name: from then on the data of one project
would pile up under two names. Until the name is fixed, saving reminds you once per session.

## 3. Save an entry

An entry is one dataset: a scan, a simulation run, a set of images. One call saves it. Put this into
`measure.py` in the project folder and run it:

```python
import numpy as np
import matplotlib.pyplot as plt
import datman as dm

# A stand-in for the instrument: the transmission dip of a ring resonator.
rng = np.random.default_rng(1)
wavelength = np.linspace(1549.9, 1550.3, 401)                         # nm
dip = 0.8 / (1 + ((wavelength - 1550.12) / 0.006) ** 2)
transmission = 1 - dip + rng.normal(0, 0.01, wavelength.size)

figure, axis = plt.subplots(figsize=(5, 3))
axis.plot(wavelength, transmission)
axis.set(xlabel="wavelength (nm)", ylabel="transmission")

entry = dm.save(
    "ring R3-C2, TE sweep",
    {"scan.csv": {"wavelength_nm": wavelength, "transmission": transmission}},
    meta={"device": "R3-C2", "polarization": "TE", "laser": {"power_mW": 1.5, "step_pm": 1}},
    tags="cavity, TE",
    notes="fiber re-aligned before this run",
    preview=figure,
)
print(entry)
```

```text
Entry(20261214-104217-07rj exp-cavity_scan 'ring R3-C2, TE sweep' [TE, cavity])
```

What you hand over:

| Argument | What it is |
| --- | --- |
| the name | What you would write into the lab book. It can be searched, and it becomes part of the folder name. It need not be unique |
| the data | A dict of file name to content. The extension of the name decides the format (below) |
| `meta` | Parameters and results you will want to search and compare by: any nested dict |
| `tags` | Short labels for grouping: `"cavity, TE"` or `["cavity", "TE"]` |
| `notes` | Free text |
| `preview` | A picture of what the data looks like: a matplotlib figure, a PIL image or an image file |

Only the name is required. What the data dict takes:

| File name ends in | Content |
| --- | --- |
| `.csv` | a dict of equal-length columns (as above), a pandas DataFrame, a 2-D numpy array, or text |
| `.npy`, `.npz` | a numpy array; a dict of numpy arrays |
| `.json` | dicts, lists, numbers and text, numpy values included |
| `.txt`, `.md`, `.log` | text |
| `.png`, `.jpg`, `.pdf`, `.svg` | a matplotlib figure |
| anything | `bytes`, or a `Path` to an existing file, which is copied |

For any other format, write the file yourself: section 6 shows how.

The entry is now a folder on disk, in both roots:

```text
D:/Data-Storage/
├── datman.json                                         marks the folder as a datman root
├── .datman/                                            datman's own working folder (unfinished drafts)
└── exp-cavity_scan/                                    the project
    ├── environment.jsonl                               package versions (section 12)
    └── 2026-12/                                        the month
        └── 20261214-104217-07rj_ring-R3-C2-TE-sweep/   the entry: its id and its name
            ├── entry.json                              the sealed record: name, metadata, checksums
            ├── preview.png                             the picture
            └── data/                                   your files, as written
                └── scan.csv
```

Everything in it is a plain file that any program can open. `datman open ID` opens the folder in the
file manager, and `datman show` prints all that is known about an entry:

```console
$ datman show 20261214-1042
ring R3-C2, TE sweep
  id        20261214-104217-07rj
  project   exp-cavity_scan
  created   2026-12-14 10:42:17-07:00
  author    Henry Yin@OFFICE-PC
  priority  0
  tags      TE, cavity
  size      33.3 kB in 1 data file
  data      complete
  folder    D:/Data-Storage/exp-cavity_scan/2026-12/20261214-104217-07rj_ring-R3-C2-TE-sweep

files
  scan.csv  11.5 kB

notes
  1  fiber re-aligned before this run

metadata
  device = R3-C2
  polarization = TE
  laser.power_mW = 1.5
  laser.step_pm = 1

source
  commit  601bc4214e068610db8908f11c9d07151410e236
  dirty   false
  script  measure.py
```

An id may be shortened to its first characters, four at least, as long as only one entry starts with
them. Besides what you handed over, datman recorded by itself:

- **who and where:** your name and the computer;
- **which code:** the repository, the commit, whether the code that ran differed from the commit
  (`dirty`), and the script or notebook that ran;
- **which versions:** Python, datman and every installed package (section 13);
- **a checksum of every file**, which is what later proves that nothing has changed (section 12).

From this moment the entry is *sealed*: its files are read-only, and neither they nor the record
ever change again.

## 4. Read it back

Later, in another script or a notebook of the same project:

```python
entry = dm.last()                        # the newest entry of this project
entry = dm.get(entry.id)                 # or by id; its first characters are enough

print(entry.name, "|", entry.author, "|", entry.created)
print(entry.meta["laser"]["power_mW"], entry.tags, entry.files)

table = entry.read("scan.csv")           # a pandas DataFrame
print(table.head(3))
path = entry.path("scan.csv")            # the file itself, for any other library
```

```text
ring R3-C2, TE sweep | Henry Yin | 2026-12-14 10:42:17-07:00
1.5 ('TE', 'cavity') ('scan.csv',)
   wavelength_nm  transmission
0       1549.900      1.002861
1       1549.901      1.007616
2       1549.902      1.002699
```

`entry.read` loads by extension: `.csv` gives a DataFrame (text if pandas is not installed), `.npy`
an array, `.npz` a dict of arrays, `.json` the object, `.txt` `.md` `.log` text, and everything
else bytes. `entry.path(name)` is for any format datman does not know, and `entry.folder` is the
folder of the entry.

In a Jupyter notebook, an entry at the end of a cell shows as a card with its preview, metadata and
notes, and a search result shows as a gallery of such cards.

## 5. Add what you learn later

The data and the metadata of a sealed entry cannot be changed. What you make of it can: its notes,
its tags, its priority and its name. Analyse the scan, then write down what came out of it:

```python
x, y = table["wavelength_nm"].to_numpy(), table["transmission"].to_numpy()
center = x[y.argmin()]
inside = x[y < (1 + y.min()) / 2]                    # the points below half depth
fwhm = inside.max() - inside.min()

entry.note(f"clean lorentzian dip at {center:.2f} nm, FWHM {fwhm * 1e3:.0f} pm, Q = {center / fwhm:.2g}")
entry.tag("good", "paper")
entry.star()
print(entry.notes)
```

```text
fiber re-aligned before this run

[2026-12-14 14:20 Henry Yin] clean lorentzian dip at 1550.12 nm, FWHM 11 pm, Q = 1.4e+05
```

The same from a terminal; each command answers with the entry as it is now:

```console
$ datman note 20261214-1042 "checked against the OSA: same linewidth"
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE sweep  [TE, cavity, good, paper]  33.3 kB

$ datman untag 20261214-1042 paper
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE sweep  [TE, cavity, good]  33.3 kB
```

Notes, tags and the name stay yours to change. A note can be reworded or taken away, and an entry
can get a better name:

```console
$ datman note 20261214-1042 --edit 3 "checked against the OSA: same linewidth, within 2 pm"
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE sweep  [TE, cavity, good]  33.3 kB

$ datman rename 20261214-1042 "ring R3-C2, TE, 2 nm span"
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  [TE, cavity, good]  33.3 kB
```

`--edit 3` rewords the third note, as `datman show` numbers them, and `--remove 3` takes it away.
The same in Python:

```python
entry.refresh()                                # the terminal changed the entry: read it again
hasty = entry.note("Q = 3e6").note_list[-1]    # a note written in a hurry ...
entry.edit_note(hasty, "Q = 3e5")              # ... is put right,
entry.remove_note(hasty)                       # or taken away (entry.restore_note(hasty) brings it back)

print(entry.name)
for number, note in enumerate(entry.note_list, 1):
    print(number, f"{note.at:%Y-%m-%d %H:%M}", note.by, "|", note.text)
```

```text
ring R3-C2, TE, 2 nm span
1 2026-12-14 10:42 Henry Yin | fiber re-aligned before this run
2 2026-12-14 14:20 Henry Yin | clean lorentzian dip at 1550.12 nm, FWHM 11 pm, Q = 1.4e+05
3 2026-12-14 16:02 Henry Yin | checked against the OSA: same linewidth, within 2 pm
```

`entry.rename(name)` is the Python form of `datman rename`.

How this behaves:

- **Every change is one more line.** It goes into `journal.jsonl` inside the entry, with your name,
  the computer and the time, on both copies. Lines are only ever added: the first wording of a
  reworded note stays in the history, a note that was taken away can be brought back, and what two
  computers changed is merged by `datman sync`.
- **The folder keeps its name.** Renaming changes the name that is shown and searched. The folder
  and the id stay as they are, and a search still finds the entry by its first name.
- **A star puts an entry first.** `entry.star()` sets priority 1, and listings and searches show
  higher priorities before everything else. `entry.set_priority(3)` goes further, `0` is normal.
- **Nothing is ever deleted.** A run that went wrong is hidden instead: `entry.hide()` or
  `datman hide ID` sets priority -1. A hidden entry stays on disk but is left out of listings and
  searches until you ask for it with `--hidden` or `hidden=True`.
- **The sealed part stays sealed.** The data files and `meta` are what was measured, and nothing
  changes them: a wrong value in `meta` is put right in a note. Opening a data file for writing
  through `entry.open` raises `SealedError`, and changing `entry.meta` in a script changes what
  that script sees, never the entry on disk. Assigning to `entry.name`, `entry.tags` or
  `entry.notes` raises it too, and names the method to use instead.

## 6. A measurement that takes all night

`dm.save` wants the data complete. When it arrives over hours, open a *draft*, write into it as you
go, and let it seal itself at the end:

```python
import csv

def read_instrument(minute):
    """A stand-in: where the resonance is and how warm the stage is, at this minute."""
    temperature = 22.0 + 0.4 * np.sin(minute / 90)
    return 1550.12 + 0.011 * (temperature - 22.0) + rng.normal(0, 2e-4), temperature

with dm.new("overnight drift R3-C2", meta={"device": "R3-C2", "interval_s": 60}, tags="drift") as draft:
    with open(draft.path("drift.csv"), "w", newline="") as file:     # draft.path(): a place below data/
        writer = csv.writer(file)
        writer.writerow(["minute", "resonance_nm", "temperature_C"])
        for minute in range(480):
            writer.writerow([minute, *read_instrument(minute)])
            file.flush()                                             # on disk after every point

    drift = np.loadtxt(draft.path("drift.csv"), delimiter=",", skiprows=1)
    draft.meta["drift_pm"] = round(float(np.ptp(drift[:, 1])) * 1e3, 1)   # metadata can still change

    figure, axis = plt.subplots(figsize=(5, 3))
    axis.plot(drift[:, 0] / 60, drift[:, 1])
    axis.set(xlabel="time (h)", ylabel="resonance (nm)")
    draft.preview(figure)

entry = draft.entry                      # sealed when the block ended
print(entry)
print(entry.meta)
```

```text
Entry(20261214-220531-0ahh exp-cavity_scan 'overnight drift R3-C2' [drift])
{'device': 'R3-C2', 'interval_s': 60, 'drift_pm': 9.5}
```

Inside the block:

| Call | Does |
| --- | --- |
| `draft.path("traces.h5")` | gives a path below `data/` to write to with any library: h5py, tifffile, the export of an instrument |
| `draft.put("summary.json", obj)` | writes an object, by the same rules as the data dict of `dm.save` |
| `draft.add("C:/instrument/export")` | copies an existing file or folder in |
| `draft.meta`, `draft.tags`, `draft.notes` | can be changed until the block ends |
| `draft.preview(figure)` | sets the preview |

**When the night goes wrong**, nothing is lost. Here the laser loses its lock half-way:

```python
try:
    with dm.new("power sweep R3-C2", meta={"device": "R3-C2"}, tags="power") as draft:
        with open(draft.path("sweep.csv"), "w") as file:
            for power_mW in (0.5, 1.0, 1.5, 2.0):
                if power_mW == 1.5:
                    raise RuntimeError("laser lost lock")
                file.write(f"{power_mW},{read_instrument(0)[0]}\n")
except RuntimeError as error:
    print("stopped:", error)
```

```text
datman: draft 20261215-112008-0923 kept at D:/Data-Storage/.datman/drafts/exp-cavity_scan/20261215-112008-0923_power-sweep-R3-C2 ('datman drafts' lists unfinished drafts)
stopped: laser lost lock
```

The draft stays where it was, with everything written up to that point. `datman status` mentions
it, and `datman drafts` lists it:

```console
$ datman drafts
20261215-112008-0923  2026-12-15 11:20  exp-cavity_scan  power sweep R3-C2  (1 file, 47 B)
    D:/Data-Storage/.datman/drafts/exp-cavity_scan/20261215-112008-0923_power-sweep-R3-C2
`datman drafts --seal ID` keeps one as an entry, `--discard ID` deletes it
```

Keep it as an entry, or throw it away with `--discard` (which asks first):

```console
$ datman drafts --seal 20261215-1120
20261215-112008-0923  2026-12-15 11:20  exp-cavity_scan  power sweep R3-C2  [power]  47 B
sealed in D:/Data-Storage/exp-cavity_scan/2026-12/20261215-112008-0923_power-sweep-R3-C2

$ datman note 20261215-1120 "stopped after 2 of 4 powers: laser lost lock"
20261215-112008-0923  2026-12-15 11:20  exp-cavity_scan  power sweep R3-C2  [power]  47 B

$ datman hide 20261215-1120
hidden  20261215-112008-0923  2026-12-15 11:20  exp-cavity_scan  power sweep R3-C2  [power]  47 B
```

`dm.drafts()` gives the same list in Python, and each draft in it has `seal()` and `discard()`:

```python
for draft in dm.drafts():
    draft.seal()
```

A `dm.save` that fails half-way behaves the same: what it had written is kept as a draft.

## 7. A parameter sweep

Simulations follow the same pattern: one entry per run, with the parameters and the headline results
in `meta`. In another project:

```console
$ cd ~/CodeSpace/sim-coupler
$ datman init
this project is 'sim-coupler' from now on, whatever its folder is called
  wrote C:/Users/henry/CodeSpace/sim-coupler/datman.toml: commit it, so that every computer uses the same name
```

```python
import numpy as np
import matplotlib.pyplot as plt
import datman as dm

def simulate(period_um, fill=0.5):
    """A stand-in for the solver: coupling efficiency of a grating coupler against wavelength."""
    wavelength_um = np.linspace(1.50, 1.60, 101)
    peak = 1.55 + 0.9 * (period_um - 0.635)
    efficiency = (0.52 - 60 * (period_um - 0.635) ** 2) * np.exp(-((wavelength_um - peak) / 0.02) ** 2)
    return wavelength_um, efficiency

for period_um in (0.60, 0.62, 0.64, 0.66):
    wavelength_um, efficiency = simulate(period_um)
    figure, axis = plt.subplots(figsize=(5, 3))
    axis.plot(wavelength_um, efficiency)
    axis.set(xlabel="wavelength (um)", ylabel="coupling efficiency")
    dm.save(
        f"coupler period {period_um:.2f} um",
        {"spectrum.npz": {"wavelength_um": wavelength_um, "efficiency": efficiency}},
        meta={
            "period_um": period_um,
            "fill": 0.5,
            "peak_efficiency": round(float(efficiency.max()), 4),
            "peak_um": round(float(wavelength_um[efficiency.argmax()]), 4),
        },
        tags="period-sweep-1",
        preview=figure,
    )
    plt.close(figure)
```

Because the results are in `meta`, the runs can be compared without opening a single file:

```python
runs = dm.find(tags="period-sweep-1")
table = runs.frame().sort_values("meta.period_um")       # one row per entry, one column per value
print(table[["id", "meta.period_um", "meta.peak_efficiency", "meta.peak_um"]].to_string(index=False))
```

```text
                  id  meta.period_um  meta.peak_efficiency  meta.peak_um
20261216-151028-0yr9            0.60                0.4462         1.518
20261216-151342-0a3t            0.62                0.5062         1.536
20261216-151714-cynk            0.64                0.5182         1.554
20261216-152009-6hek            0.66                0.4822         1.572
```

Mark the best one, and pick runs by their numbers:

```python
best = max(runs, key=lambda entry: entry.meta["peak_efficiency"])
best.star().note("best of the first period sweep")
spectrum = best.read("spectrum.npz")                 # {"wavelength_um": array, "efficiency": array}

dm.find(where={"period_um": 0.64})                              # exactly this value
dm.find(where={"peak_efficiency": lambda value: value > 0.5})   # a test on one value
dm.find(where=lambda entry: entry.meta["peak_um"] > 1.55)       # a test on the whole entry
print(dm.find(where={"peak_efficiency": lambda value: value > 0.5}))
```

```text
   ID                    CREATED           PROJECT      NAME                    TAGS               SIZE
★  20261216-151714-cynk  2026-12-16 15:17  sim-coupler  coupler period 0.64 um  period-sweep-1  21.9 kB
   20261216-151342-0a3t  2026-12-16 15:13  sim-coupler  coupler period 0.62 um  period-sweep-1  21.7 kB
2 entries
```

What a search finds can be changed in one go:

```python
dm.find(where={"peak_efficiency": lambda value: value > 0.5}).tag("candidate")   # also untag, star, hide, note
print(dm.find(tags="candidate"))
```

```text
   ID                    CREATED           PROJECT      NAME                    TAGS                          SIZE
★  20261216-151714-cynk  2026-12-16 15:17  sim-coupler  coupler period 0.64 um  candidate, period-sweep-1  21.9 kB
   20261216-151342-0a3t  2026-12-16 15:13  sim-coupler  coupler period 0.62 um  candidate, period-sweep-1  21.7 kB
2 entries
```

`datman batch` does the same from a terminal, with the filters of `datman ls`. It lists what it
found and asks before it changes anything:

```text
$ datman batch -t candidate --note "re-run with a finer mesh"
$ datman batch --since 2026-12-16 --add-tag december --remove-tag todo
```

## 8. Bring in data you already have

Back in the first project:

```console
$ cd ~/CodeSpace/exp-cavity_scan
```

Files that exist already are copied in with `files=`, and `created=` says when the data was really
taken. Say the folder `old-data/2025-03-14_R1-C4` holds `scan_te.csv`, `notes.txt` and a folder
`raw` of instrument files:

```python
from pathlib import Path

old = Path("old-data/2025-03-14_R1-C4")

entry = dm.save(
    "ring R1-C4, TE sweep",
    files=[old / "scan_te.csv", old / "raw"],        # files and whole folders
    meta={"device": "R1-C4", "polarization": "TE"},
    tags="cavity, TE, imported",
    notes=(old / "notes.txt").read_text(),
    created="2025-03-14T10:30",
)
print(entry.id, entry.files)
```

```text
20250314-103000-0vz4 ('raw/osa_trace_001.dat', 'raw/osa_trace_002.dat', 'scan_te.csv')
```

- `files=` takes one path, a list of paths, or `{"new_name.csv": path}` to rename on the way in. The
  originals stay where they are.
- `created=` backdates the entry: it gets an id of that day, sorts by it, and lies in the folder of
  that month.
- `files=` and the data dict can be given together.

## 9. Find entries

Both projects now hold a few entries. In a terminal, `datman ls` lists those of the project you are
in, starred ones first, then the newest:

```console
$ datman ls
   ID                    CREATED           PROJECT          NAME                       TAGS                     SIZE
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  TE, cavity, good      33.3 kB
   20261214-220531-0ahh  2026-12-14 22:05  exp-cavity_scan  overnight drift R3-C2      drift                 42.8 kB
   20250314-103000-0vz4  2025-03-14 10:30  exp-cavity_scan  ring R1-C4, TE sweep       TE, cavity, imported   4.7 kB
```

The filters, which can be combined:

```text
$ datman ls R3-C2 drift               # words: every one must occur in the entry
$ datman ls -t cavity -T imported     # carrying the tag cavity, not carrying imported
$ datman ls --since 2026-12-01 --until 2026-12-16
$ datman ls --starred                 # only starred entries
$ datman ls --hidden                  # hidden entries as well
$ datman ls -A                        # every project
$ datman ls -n 0                      # all of them, not only the first 30
```

Words are looked for in the name, tags, notes, metadata, id, project and author of an entry, in any
case and also inside longer words. A word that is mistyped or punctuated differently still finds its
entry when nothing matches exactly:

```console
$ datman ls lorentizan r3c2
no entry holds 'lorentizan r3c2' exactly: these come close
   ID                    CREATED           PROJECT          NAME                       TAGS                 SIZE
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  TE, cavity, good  33.3 kB
```

`-z` lists such close matches along with the exact ones. Numbers are always taken as typed: `1550`
never finds 1551.

In Python, `dm.find` takes the same filters, and a few more:

```python
dm.find()                                               # this project
dm.find("R3-C2 lorentzian")                             # words
dm.find(tags=["cavity", "!imported"])
dm.find(since="2026-01-01", author="Henry Yin")
dm.find(where={"laser.power_mW": 1.5})                  # a metadata value, by its dotted path
dm.find(project="*")                                    # every project
dm.find(hidden=True)                                    # hidden entries as well
dm.find("lorentizan r3c2", fuzzy=True)                  # forgive typing errors and punctuation

found = dm.find(tags="cavity", project="*")
print(found)
```

```text
   ID                    CREATED           PROJECT          NAME                       TAGS                     SIZE
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  TE, cavity, good      33.3 kB
   20250314-103000-0vz4  2025-03-14 10:30  exp-cavity_scan  ring R1-C4, TE sweep       TE, cavity, imported   4.7 kB
2 entries
```

What comes back is a list of entries, so it can be looped over, indexed and counted. It also turns
into a table and into a page of previews:

```python
for entry in found:
    print(entry.id, entry.meta["device"], entry.files)

table = found.frame()                    # a pandas DataFrame, as in section 7
page = found.gallery()                   # writes a page with every preview and opens it in the browser
```

```text
20261214-104217-07rj R3-C2 ('scan.csv',)
20250314-103000-0vz4 R1-C4 ('raw/osa_trace_001.dat', 'raw/osa_trace_002.dat', 'scan_te.csv')
```

`datman gallery`, with the filters of `datman ls`, does the same from a terminal. The page is a
snapshot of one search, to keep. For looking through the data day by day there is the GUI of the
next section. Either way, what a measurement looked like is the fastest way to find it again, which
is the reason to give every entry a preview.

## 10. Browse, compare and annotate in the browser

Everything so far can also be done by eye. In a terminal, from any folder:

```text
$ datman gui
datman GUI: http://127.0.0.1:8642/?key=...
It runs for as long as this terminal stays open. Ctrl+C stops it.
```

A page opens in the browser with every entry on this computer, of all projects. It follows what
happens: an entry that a script saves while the page is open appears in it, and so does a tag that
was set in another terminal. (The pictures here show a store with more entries than this tutorial
has made.)

![An entry opened in the datman GUI](gui-browse.png)

**Find.** Type into the search box. The words work as in `datman ls`, and a mistyped word still
finds its entry. The left side narrows the list down:

- a project, or several with Ctrl+click;
- normal, starred, all or hidden entries;
- a time range;
- tags: one click asks for a tag, a second leaves out the entries that carry it, a third lets go.

The order is chosen at the top: important first, newest, oldest, by name, largest. The filters are
part of the page's address, so a view you come back to can be bookmarked.

**Look.** A click on an entry opens it where it stands: the preview, the notes, the tags, the
metadata as a tree whose branches fold, the files, where the data came from, and the history of
changes. A click on the preview shows it large, and the arrow keys walk through the previews of the
list. "Grid" at the top shows the list as pictures.

**Compare.** Take the period sweep of section 7. Pick the project `sim-coupler` and the tag
`period-sweep-1`, then drag each of the four runs to the right edge of the window. They stand side
by side there: four spectra, and under them one line per metadata value, the differing ones marked. With
"differences only", `period_um`, `peak_efficiency` and `peak_um` stay, and `fill`, the same in all
four, goes. The comparison stays while you go on browsing, so runs of different searches can be put
next to each other.

![Three entries compared](gui-compare.png)

**Copy.** "Copy" on an entry gives its ID, the line `dm.get("...")` for a script, its folder on
this computer, its folder on the remote, or the preview as an image for a slide or a message.

**Change.** In an open entry, a star, a tag, a note or a new name is one click or one line, and a
right click on an entry opens its menu. To change many entries, select them: hold the mouse on one
and move on over the others, or tick them (Shift+click takes everything in between, "select all"
every entry that passes the filters). The bar that appears stars or hides them, adds or removes a
tag, or writes one note on all of them. That is also how entries are grouped: select them and give
them a tag. Dragging a selected entry to the right compares the whole selection. Every change
offers "Undo" for a few seconds, and Ctrl+Z takes the last one back. What the page changes is what
`entry.tag` and `entry.note` change: one line in the journal, on both copies.

Press `?` in the page for the keys.

The page is yours alone: it is served to this computer only, and only with the key in its address.
Ctrl+C in its terminal stops it, and `datman gui` brings it back at the same address.

## 11. A second computer

On the other computer, say the one in the lab: install datman, set it up with the *same* folder on
the network drive, and synchronise:

```console
LAB-PC$ datman setup --local D:/Data-Storage --remote S:/Data-Storage --author "Henry Yin"
datman is set up on this computer
  config  C:/Users/henry/.datman/config.toml
  local   D:/Data-Storage
  remote  S:/Data-Storage
  author  Henry Yin

LAB-PC$ datman sync
pull     20261215-112008-0923
pull     20261214-220531-0ahh
pull     20261214-104217-07rj
pull     20250314-103000-0vz4
pull     20261216-152009-6hek
pull     20261216-151714-cynk
pull     20261216-151342-0a3t
pull     20261216-151028-0yr9
sync: pulled 8
```

What arrives of each entry made elsewhere is a *stub*: the record, the preview and the notes, but
not the data files. So every entry can be listed and searched on every computer, and takes almost no
space there:

```console
LAB-PC$ datman ls -A
   ID                    CREATED           PROJECT          NAME                   TAGS                      SIZE
★  20261216-151714-cynk  2026-12-16 15:17  sim-coupler      coupler period 0.64 …  candidate, period-sw…  21.9 kB  stub
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm…  TE, cavity, good       33.3 kB  stub
   20261216-152009-6hek  2026-12-16 15:20  sim-coupler      coupler period 0.66 …  period-sweep-1         21.1 kB  stub
   20261216-151342-0a3t  2026-12-16 15:13  sim-coupler      coupler period 0.62 …  candidate, period-sw…  21.7 kB  stub
   20261216-151028-0yr9  2026-12-16 15:10  sim-coupler      coupler period 0.60 …  period-sweep-1         19.8 kB  stub
   20261214-220531-0ahh  2026-12-14 22:05  exp-cavity_scan  overnight drift R3-C2  drift                  42.8 kB  stub
   20250314-103000-0vz4  2025-03-14 10:30  exp-cavity_scan  ring R1-C4, TE sweep   TE, cavity, imported    4.7 kB  stub
```

Reading works all the same, since `entry.read` and `entry.path` reach for the file on the network
drive when it is not on this computer:

```python
import datman as dm

entry = dm.find("R3-C2", tags="good", project="exp-cavity_scan")[0]
table = entry.read("scan.csv")
print(entry.complete, table.shape)       # complete: are the data files on this computer?
```

```text
False (401, 2)
```

`datman fetch` brings the data files of one entry over, for work away from the network:

```console
LAB-PC$ datman fetch 20261214-1042
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  [TE, cavity, good]  33.3 kB
the data is in D:/Data-Storage/exp-cavity_scan/2026-12/20261214-104217-07rj_ring-R3-C2-TE-sweep
```

Annotations travel as well. A note written in the lab goes to the copy on the network drive at once,
and reaches the office with the next `datman sync` there:

```console
LAB-PC$ datman note 20261214-1042 "seen from the lab: same dip after re-cleaving the fiber"
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  [TE, cavity, good]  33.3 kB

$ datman sync
merge    20261214-104217-07rj
sync: merged 1
```

`datman sync` does everything in one go: it pushes entries the network drive lacks, merges notes,
tags and stars made on either side, and pulls stubs of what is new. Saving and annotating already
write to the network drive when it can be reached, so a sync matters after working without it, and
on a computer that has been away.

**Away from the network**, saving still works. The entry stays on this computer and datman says so:

```python
entry = dm.save(
    "ring R3-C2, TM sweep",
    {"scan.csv": {"wavelength_nm": wavelength, "transmission": transmission}},
    meta={"device": "R3-C2", "polarization": "TM"},
    tags="cavity, TM",
)
```

```text
C:\Users\henry\CodeSpace\exp-cavity_scan\measure.py:126: DatmanWarning: saved on this computer only; the remote copy is pending (S:/Data-Storage cannot be reached or is not set up). `datman sync` will catch up.
  entry = dm.save(
```

Until the drive is back, `datman status` reports the remote as not reachable. After that it counts
what is waiting, and `datman sync` delivers it:

```console
$ datman status
config    C:/Users/henry/.datman/config.toml
author    Henry Yin
host      OFFICE-PC
local     D:/Data-Storage  (ready)
remote    S:/Data-Storage  (ready)
mirror    on: an entry is copied to the remote when it is saved
project   exp-cavity_scan
entries   9 on this computer
          5  exp-cavity_scan
          4  sim-coupler
drafts    none
unsynced  1 not on the remote yet: `datman sync`
version   0.3.0

$ datman sync
push     20261218-194136-0ts4
sync: pushed 1
```

## 12. Check that nothing has changed

Every entry carries the size and SHA-256 checksum of each of its files. `datman verify` reads the
files of every entry of the project again and compares:

```console
$ datman verify
no problems found
```

`-A` checks every project, `--remote` the copies on the network drive, and `--quick` compares sizes
only, without reading the files. Now suppose a file did change. Here one digit of `scan.csv` was
altered by hand, in the entry of section 3:

```console
$ datman verify
20261214-104217-07rj
  data/scan.csv: content does not match its checksum
problems in 1 entry
```

datman never overwrites a sealed file, so repairing is yours to decide. Make sure the other copy is
sound, delete the damaged file in the file manager, and fetch it again:

```console
$ datman verify --remote
no problems found

$ datman fetch 20261214-1042
★  20261214-104217-07rj  2026-12-14 10:42  exp-cavity_scan  ring R3-C2, TE, 2 nm span  [TE, cavity, good]  33.3 kB
the data is in D:/Data-Storage/exp-cavity_scan/2026-12/20261214-104217-07rj_ring-R3-C2-TE-sweep

$ datman verify
no problems found
```

## 13. Which code, which versions

Every entry knows which code made it:

```python
entry = dm.last()
print(entry.source["commit"], entry.source["dirty"], entry.source["script"])

environment = entry.environment          # Python and package versions at the time
print(environment["python"], environment["packages"]["numpy"], len(environment["packages"]), "packages")
```

```text
601bc4214e068610db8908f11c9d07151410e236 False measure.py
3.12.10 2.5.5 19 packages
```

`dirty` says that the commit is not the code that ran: tracked files had changes, or the script or
notebook itself was not committed yet. datman does not store the difference: a parameter that only
exists as an uncommitted edit is lost, so pass the parameters of a run to `meta`.

The package versions are kept once per project, in `environment.jsonl` next to the month folders,
and not in every entry. The file gets one line when you first save, and another only when a version
has changed since, for example after `pip install -U numpy`, with what changed:

```json
{"at": "2027-01-08T09:12:44-07:00", "host": "OFFICE-PC", "id": "0c41d2a97be3", "python": "3.12.10",
 "packages": {"numpy": "2.6.0", "...": "..."}, "changed": {"numpy": ["2.5.5", "2.6.0"]}}
```

Each entry points at its line, which is how `entry.environment` finds the versions it was made with.

## 14. Analysis in a project of its own

Keep the analysis out of the project that takes the data. The measurement code then stays small and
stable, and half-finished analysis code does not make every new measurement `dirty`. One analysis
repository per line of experiments is enough, with one folder per question:

```text
ana-cavity_scan/
├── studies/
│   ├── 2026-12-19_R3-C2_linewidth/     one question, one folder: a script or a notebook
│   └── ...
├── lib/                                 functions that a second study needed as well
└── datman.toml
```

A study may be messy, but once it has saved a result it is not rewritten: to try another method,
copy it into a new folder. The raw data stays where it is, since an analysis reads the entries of any
project.

```console
$ cd ~/CodeSpace/ana-cavity_scan
$ datman init
this project is 'ana-cavity_scan' from now on, whatever its folder is called
  wrote C:/Users/henry/CodeSpace/ana-cavity_scan/datman.toml: commit it, so that every computer uses the same name
```

Put this into `studies/2026-12-19_R3-C2_linewidth/fit.py`:

```python
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt
import datman as dm

raw = dm.find(project="exp-cavity_scan", tags="good")[0]    # the scan to analyse
scan = raw.read("scan.csv")
x, depth = scan["wavelength_nm"].to_numpy(), 1 - scan["transmission"].to_numpy()

# A Lorentzian dip is a parabola in 1/depth: fit it on the points below half depth.
x0 = x[depth.argmax()]
window = depth > depth.max() / 2
a, b, c = np.polyfit(x[window] - x0, 1 / depth[window], 2)
center = x0 - b / (2 * a)
width_pm = 2e3 * np.sqrt(c / a - (b / (2 * a)) ** 2)        # full width at half depth

figure, axis = plt.subplots(figsize=(5, 3))
axis.plot(x, 1 - depth, ".", markersize=3)
axis.plot(x, 1 - 1 / np.polyval([a, b, c], x - x0))
axis.set(xlabel="wavelength (nm)", ylabel="transmission")

result = dm.save(
    "R3-C2 TE linewidth, Lorentz fit",
    {"fit.json": {"center_nm": center, "width_pm": width_pm, "points": int(window.sum())}},
    files={"code/fit.py": Path(__file__)},                    # this script, as it is now
    meta={"source": [raw.id], "method": "lorentz, parabola in 1/depth", "width_pm": round(width_pm, 1)},
    tags="linewidth",
    preview=figure,
)
raw.note(f"Lorentz fit: {width_pm:.1f} pm, entry {result.id} of ana-cavity_scan")

print(result)
print(result.files)
print(result.source["script"], "| dirty:", result.source["dirty"])
```

```text
Entry(20261219-104828-046j ana-cavity_scan 'R3-C2 TE linewidth, Lorentz fit' [linewidth])
('code/fit.py', 'fit.json')
studies/2026-12-19_R3-C2_linewidth/fit.py | dirty: True
```

Three habits are at work here, none of which datman insists on:

- **`meta={"source": [...]}` names the entries the result came from.** Any key would do, but one key
  used in every study makes the question below a one-liner. An id finds an entry in any project, so
  `dm.get("20261214-1042")` works here as well as `find`.
- **`files={"code/fit.py": Path(__file__)}` keeps a copy of the script in the entry.** This is
  recommended for analysis results. The method lives in the code (the window, the model, which points
  were dropped), and a study is often saved before it is committed. That is why `dirty` is true
  above: `fit.py` is in no commit yet, so only the copy can tell what ran. In a notebook there is no
  `__file__`: give the path of the notebook, and save the notebook first, since datman copies the
  file as it is on disk. Copy only the study, not `lib/`: the commit covers shared code. Raw
  measurements need no copy, because their code is committed and the commit names it.
- **`raw.note(...)` leaves a pointer on the raw entry,** so the result can be found from either
  side.

Which results came from a scan:

```python
for found in dm.find(project="ana-cavity_scan", where=lambda e: raw.id in e.meta.get("source", [])):
    print(found.id, found.name, found.meta["width_pm"], "pm")
```

```text
20261219-104828-046j R3-C2 TE linewidth, Lorentz fit 12.4 pm
```

When a better method replaces this one, save its results as new entries and hide the old ones
(section 5); star the one that goes into a paper.

## 15. Keep datman up to date

At most once a day, and in the background, datman looks whether a newer release exists. When there
is one, scripts, notebooks and `datman` commands say so in one line:

```text
datman 0.4.0 is available (this is 0.3.0). Update: `datman update`. What changed: `datman changelog`.
```

`datman update` shows what changed and installs that release; nothing is ever installed on its own.
`datman changelog` shows the log of all releases. To switch the look off, put
`check_updates = false` into `config.toml`.

## 16. Habits that pay off

- **One run, one entry.** Save when the data exists, not at the end of the day. Entries cost nothing,
  and a failed one can be hidden.
- **Parameters and headline numbers go into `meta`.** They are what `find(where=...)` and `frame()`
  work with. Large arrays go into data files: an array of more than 10 000 elements is not stored in
  `meta`.
- **Always give a preview.** In a year you will look for "the one with the split resonance", not
  for an id.
- **Name entries like lines in a lab book,** and use tags for what belongs together: a sample, a
  campaign (`period-sweep-1`), a figure of a paper.
- **Star what matters, hide what failed.** Nothing has to be deleted for the listings to stay clean.
- **Commit before a run that counts.** The entry then names the exact code, with `dirty` false.
- **Keep raw data raw.** Save what the instrument gave. What the analysis adds goes into a note, or
  into an entry of its own that names the first one in `meta`, saved from an analysis project
  together with its script (section 14).

## 17. When something goes wrong

| What you see | What it means, and what to do |
| --- | --- |
| `datman: command not found` | The Python environment that holds datman is not active in this terminal. Activate it: `source .venv/Scripts/activate` in Git Bash, `.venv/Scripts/Activate.ps1` in PowerShell. `python -m datman` is the same command, for any Python that has datman |
| `'D:Data-Storage' is not a full path` | The path was typed with backslashes into Git Bash, which removed them. Type it with forward slashes: `D:/Data-Storage` |
| `event not found` | Git Bash took a `!` for the recall of an earlier command. Leave a tag out with `-T TAG`, or write `-t '!TAG'` in single quotes |
| `cannot tell which project this is` | The script runs outside a project. Run `datman init` in the project folder, or pass `project="name"` |
| `the project name ... is taken from the folder name` | A reminder to run `datman init` (section 2) |
| `saved on this computer only; the remote copy is pending` | The network drive could not be reached. Nothing is lost: run `datman sync` later |
| `... cannot be used as a datman root` | The data folder was never set up, or the drive is not connected. Run `datman setup` |
| `draft ... kept at ...` | A save or a `with dm.new(...)` block failed after it had written files. `datman drafts` lists them (section 6) |
| `matches 2 entries ...: give more characters` | The shortened id fits more than one entry |
| `does not know how to write a ... as ...` | The data dict has no writer for this object and extension. Write the file yourself to `draft.path(name)` |
| `this cannot be stored as a .json file` | The object holds something without a JSON form. Convert it, or choose another format |
| `would be stored under a path of ... characters` | The path is too long for Windows. Shorten the file name, its folders or the name of the entry |
| `... is not a portable file name` | The name holds a character that Windows or the network drive refuses, such as `:` or `?` |
| `(a stub holds no data files) and no other copy can be reached` | The data of this entry is on the network drive only, and the drive is away. Connect it, or `datman fetch ID` beforehand |
| `some entries were written by a newer datman` | Another computer runs a newer version. Run `datman update` |
| An entry shows its old name, or a note that was removed | This computer runs a datman from before 0.3, which does not know renaming and note editing. Run `datman update` |
| `the GUI cannot start: ...` | The port cannot be used. Choose another: `datman gui --port 8700` |
| The dot at the top of the GUI page is grey, and nothing can be changed | `datman gui` was stopped or its terminal closed. Start it again; the page finds it by itself |
| `this page opens through ...` in the browser | The address was opened without its key. Run `datman gui`: it opens the page with the key, also while the GUI is running |

`datman status` is the first thing to look at: it shows the folders, whether they can be reached, the
project of the current folder, unfinished drafts and what is waiting for the network drive.

## 18. Cheat sheet

| To | Python | Terminal |
| --- | --- | --- |
| save in one call | `dm.save(name, {file: content}, meta=, tags=, notes=, preview=)` | |
| save step by step | `with dm.new(name, ...) as draft:` | |
| copy existing files in | `dm.save(name, files=[...], created=...)` | |
| get an entry | `dm.get(id)`, `dm.last()` | `datman show ID` |
| read its data | `entry.read(file)`, `entry.path(file)` | `datman open ID` |
| list and search | `dm.find(words, tags=, since=, where=, ...)` | `datman ls [WORDS] [-t TAG] [-T TAG] [--since D]` |
| in every project | `dm.find(project="*")` | `datman ls -A` |
| compare runs | `dm.find(...).frame()` | |
| browse, compare, annotate by eye | | `datman gui` |
| keep a page of previews | `dm.find(...).gallery()` | `datman gallery` |
| add a note | `entry.note(text)` | `datman note ID TEXT` |
| reword or remove a note | `entry.edit_note(n, text)`, `entry.remove_note(n)` | `datman note ID --edit N TEXT`, `datman note ID --remove N` |
| rename | `entry.rename(name)` | `datman rename ID NAME` |
| tag, untag | `entry.tag(*tags)`, `entry.untag(*tags)` | `datman tag ID TAG`, `datman untag ID TAG` |
| mark as important | `entry.star()` | `datman star ID` |
| put out of sight | `entry.hide()` | `datman hide ID` |
| change many at once | `dm.find(...).tag(...)`, `.untag`, `.star`, `.hide`, `.note` | `datman batch [filters] --add-tag TAG` |
| unfinished entries | `dm.drafts()` | `datman drafts` |
| synchronise | `dm.sync()` | `datman sync` |
| bring data here | `dm.fetch(id)` | `datman fetch ID` |
| check the data | `dm.verify()` | `datman verify` |
| what is set up | `dm.status()` | `datman status` |

`datman COMMAND -h` explains every option of a command.
