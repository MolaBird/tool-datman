"""Text and HTML rendering, exercised on stand-in entries."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unicodedata import east_asian_width

import pytest

from datman import display
from datman._util import shown
from datman.display import entries_html, entries_table, entry_html, entry_line, entry_text, gallery_page, meta_items
from datman.journal import SEALED_NOTE, Note

CREATED = datetime(2026, 12, 16, 21, 58, 6, tzinfo=timezone(timedelta(hours=-7)))
FOLDER = Path("/data/exp-cavity_scan/2026-12/20261216-215806-k3f9_test-device").absolute()  # never touched


@dataclass
class FakeEntry:
    """Stands in for `datman.entry.Entry`: the documented members that display reads."""

    id: str = "20261216-215806-k3f9"
    created: datetime = CREATED
    name: str = "test-device"
    project: str = "exp-cavity_scan"
    author: str = "Ada Lovelace"
    host: str = "LAB-PC"
    tags: tuple[str, ...] = ()
    priority: int = 0
    notes: str = ""
    note_list: tuple[Note, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    files: tuple[str, ...] = ()
    size: int = 0
    complete: bool = True
    preview: Path | None = None
    folder: Path = FOLDER
    record: dict[str, Any] = field(default_factory=dict)


def numbered(number: int, **fields: Any) -> FakeEntry:
    """Distinct entries, one minute apart."""
    created = CREATED - timedelta(minutes=number)
    return FakeEntry(id=f"{created:%Y%m%d-%H%M%S}-n{number:03d}", created=created, name=f"run {number}", **fields)


def later(day: int, hour: int, minute: int) -> datetime:
    """A moment of that December, in the time zone of the entries."""
    return datetime(2026, 12, day, hour, minute, tzinfo=CREATED.tzinfo)


def noted(day: int, hour: int, minute: int, text: str, by: str = "Ada Lovelace", edited: datetime | None = None) -> Note:
    """A note as the journal gives it: named by the time it was added."""
    at = later(day, hour, minute)
    return Note(at, by, text, at.isoformat(timespec="milliseconds"), edited)


RICH = FakeEntry(
    tags=("good", "manual"),
    priority=2,
    notes="current tuned by hand\n\n[2026-12-18 10:12 Ada Lovelace] looks good",
    note_list=(Note(CREATED, "Ada Lovelace", "current tuned by hand", SEALED_NOTE), noted(18, 10, 12, "looks good")),
    meta={"lockin": {"time_constant_s": 0.3}, "points": 41, "ok": True, "fit": None, "sweep_nm": [1550.0, 1551.0]},
    source={
        "repo": "https://github.com/user/exp-cavity_scan",
        "commit": "3f2a9c1",
        "dirty": True,
        "script": "cavity_scan.ipynb",
        "python": "3.12.10",
        "datman": "0.1.0",
        "platform": None,
    },
    files=("raw/trace-001.npy", "scan.csv"),
    size=1_351_445,
    record={
        "files": {
            "data/raw/trace-001.npy": {"size": 1_250_000, "sha256": "0" * 64},
            "data/scan.csv": {"size": 18_234, "sha256": "1" * 64},
            "preview.png": {"size": 83_211, "sha256": "2" * 64},
        }
    },
)
PLAIN = FakeEntry(
    id="20261215-101500-ab12", created=CREATED.replace(day=15, hour=10, minute=15, second=0), name="sweep"
)
HIDDEN = replace(PLAIN, id="20261214-215806-cd34", created=CREATED - timedelta(days=2), name="dark count", priority=-1)
STUB = replace(PLAIN, id="20261213-215806-ef56", created=CREATED - timedelta(days=3), name="far away", complete=False)
HOSTILE = FakeEntry(
    name='<script>alert("name")</script>',
    project="<p>roject",
    author="<em>Ada</em>",
    host="<host>",
    tags=("<u>tag</u>",),
    notes="</script><img src=x onerror=alert('notes')> <!-- <script>",
    meta={"<b>key</b>": "<i>value</i> & more", "nested": {"list": ["</script>", "<!--"]}},
    source={"repo": "<a href=//evil.example>repo</a>"},
    files=("<s>.csv",),
    record={"files": {"data/<s>.csv": {"size": 10}}},
    folder=FOLDER / "<wbr>",
)
RAW_MARKUP = ("<script>alert", "<img", "<u>", "<b>", "<i>", "<a ", "<s>", "<em>", "<host>", "<p>", "<wbr>", "<!--")


class Counting:
    """Passes every member on to an entry and counts how often each one is read."""

    def __init__(self, entry: FakeEntry) -> None:
        self.entry, self.reads = entry, Counter[str]()

    def __getattr__(self, name: str) -> Any:
        self.reads[name] += 1
        return getattr(self.entry, name)


def columns(text: str) -> int:
    """Terminal columns of a text, East Asian wide characters counted twice."""
    return sum(2 if east_asian_width(character) in "WF" else 1 for character in text)


def body(html: str) -> str:
    """A notebook snippet without its style block."""
    return html.split("</style>")[1]


def embedded_image(html: str) -> tuple[str, bytes]:
    """(MIME type, bytes) of the one image embedded in a notebook snippet."""
    (found,) = re.findall(r'<img src="data:([a-z/+]+);base64,([A-Za-z0-9+/=]+)"', html)
    return found[0], base64.b64decode(found[1])


def page_parts(page: str) -> tuple[str, str, str]:
    """A gallery page as (markup and styles, embedded JSON text, script and closing markup)."""
    head, rest = page.split('<script id="entries" type="application/json">')
    payload, tail = rest.split("</script>", 1)
    return head, payload, tail


def page_data(page: str) -> list[dict[str, Any]]:
    """The entries embedded in a gallery page."""
    return json.loads(page_parts(page)[1])


@pytest.fixture(autouse=True)
def wide_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tables are laid out for 200 columns unless a test asks for another width."""
    monkeypatch.setenv("COLUMNS", "200")


@pytest.fixture
def png(tmp_path: Path) -> Path:
    """A real 800 x 400 picture."""
    image_module = pytest.importorskip("PIL.Image")
    path = tmp_path / "preview.png"
    image_module.new("RGB", (800, 400), (30, 120, 200)).save(path)
    return path


@pytest.fixture
def no_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "PIL", None)  # makes `from PIL import Image` fail


# --- plain text ---------------------------------------------------------------------------


def test_entry_line() -> None:
    assert entry_line(RICH) == (
        "★★  20261216-215806-k3f9  2026-12-16 21:58  exp-cavity_scan  test-device  [good, manual]  1.3 MB"
    )
    assert entry_line(PLAIN) == "20261215-101500-ab12  2026-12-15 10:15  exp-cavity_scan  sweep  0 B"
    assert entry_line(STUB).endswith("  0 B  stub")
    assert "  two lines  " in entry_line(replace(PLAIN, name="two\nlines"))


@pytest.mark.parametrize(
    ("priority", "start"),
    [
        (1, "★  2026"),
        (2, "★★  2026"),
        (3, "★★★  2026"),
        (9, "★★★  2026"),  # three stars at most
        (0, "2026"),
        (-1, "hidden  2026"),
        (-5, "hidden  2026"),
    ],
)
def test_priority_shows_as_stars_or_hidden(priority: int, start: str) -> None:
    entry = replace(PLAIN, priority=priority)
    assert entry_line(entry).startswith(start)
    stars = min(max(priority, 0), 3)
    for shown in (entry_text(entry), entries_table([entry]), entry_html(entry), entries_html([entry])):
        assert ("★" * stars in shown) and ("★" * (stars + 1) not in shown)
        assert ("hidden" in shown) == (priority < 0)
    assert page_data(gallery_page([entry]))[0]["mark"] == ("★" * stars if priority >= 0 else "hidden")


def test_entry_text_says_everything() -> None:
    assert entry_text(RICH) == "\n".join(
        [
            "★★ test-device",
            "  id        20261216-215806-k3f9",
            "  project   exp-cavity_scan",
            "  created   2026-12-16 21:58:06-07:00",
            "  author    Ada Lovelace@LAB-PC",
            "  priority  2 ★★",
            "  tags      good, manual",
            "  size      1.3 MB in 2 data files",
            "  data      complete",
            f"  folder    {shown(FOLDER)}",
            "",
            "files",
            "  raw/trace-001.npy  1.2 MB",
            "  scan.csv           17.8 kB",
            "",
            "notes",
            "  1  current tuned by hand",
            "",
            "  2  [2026-12-18 10:12 Ada Lovelace] looks good",
            "",
            "metadata",
            "  lockin.time_constant_s = 0.3",
            "  points = 41",
            "  ok = true",
            "  fit = null",
            "  sweep_nm = [1550.0, 1551.0]",
            "",
            "source",
            "  repo    https://github.com/user/exp-cavity_scan",
            "  commit  3f2a9c1",
            "  dirty   true",
            "  script  cavity_scan.ipynb",
        ]
    )


def test_entry_text_of_a_bare_entry_has_no_empty_sections() -> None:
    assert entry_text(PLAIN) == "\n".join(
        [
            "sweep",
            "  id        20261215-101500-ab12",
            "  project   exp-cavity_scan",
            "  created   2026-12-15 10:15:00-07:00",
            "  author    Ada Lovelace@LAB-PC",
            "  priority  0",
            "  tags      -",
            "  size      0 B in 0 data files",
            "  data      complete",
            f"  folder    {shown(FOLDER)}",
        ]
    )


def test_entry_text_marks_hidden_entries_and_stubs() -> None:
    hidden, stub = entry_text(HIDDEN).splitlines(), entry_text(STUB)
    assert hidden[0] == "dark count (hidden)" and "  priority  -1 hidden" in hidden
    assert "  data      stub (the data files are not in this folder)" in stub.splitlines()
    assert "stub" not in entry_text(PLAIN) and "hidden" not in entry_text(PLAIN)


def test_entry_text_numbers_the_notes_and_says_which_were_edited() -> None:
    """The number in front of a note is the N of `datman note ID --edit N` and `--remove N`."""
    notes = (
        Note(CREATED, "Ada Lovelace", "sealed with this note", SEALED_NOTE, later(19, 8, 0)),
        noted(18, 10, 12, "first line\nsecond line\n\nafter a gap", by="Grace Hopper"),
        noted(18, 10, 15, "remeasured", edited=later(20, 9, 30)),
        noted(18, 10, 20, "one line\u2028and another"),
    )
    lines = entry_text(replace(PLAIN, note_list=notes, meta={"points": 41})).splitlines()
    assert lines[lines.index("notes") : lines.index("metadata")] == [
        "notes",
        "  1  [edited 2026-12-19 08:00] sealed with this note",
        "",
        "  2  [2026-12-18 10:12 Grace Hopper] first line",
        "     second line",
        "",
        "     after a gap",
        "",
        "  3  [2026-12-18 10:15 Ada Lovelace, edited 2026-12-20 09:30] remeasured",
        "",
        "  4  [2026-12-18 10:20 Ada Lovelace] one line",
        "     and another",
        "",
    ]
    assert "notes" not in entry_text(replace(PLAIN, notes="text that no note of the list holds")).splitlines()


def test_entry_text_keeps_the_numbers_of_many_notes_in_one_column() -> None:
    notes = tuple(noted(18, 10, minute, f"note {minute}\nits second line", by="Ada") for minute in range(1, 12))
    lines = entry_text(replace(PLAIN, note_list=notes)).splitlines()
    body = lines[lines.index("notes") + 1 :]
    assert body[:3] == ["   1  [2026-12-18 10:01 Ada] note 1", "      its second line", ""]
    assert body[-2:] == ["  11  [2026-12-18 10:11 Ada] note 11", "      its second line"]
    assert [line.split()[0] for line in body if line[:4].strip()] == [str(number) for number in range(1, 12)]


def test_entry_text_says_what_a_renamed_entry_was_sealed_as() -> None:
    renamed = replace(RICH, name="ring R3-C2, the good one", record={**RICH.record, "name": "test-device"})
    lines = entry_text(renamed).splitlines()
    assert lines[:4] == [
        "★★ ring R3-C2, the good one",
        "  id         20261216-215806-k3f9",
        "  sealed as  test-device",
        "  project    exp-cavity_scan",
    ]
    assert len(lines) == len(entry_text(RICH).splitlines()) + 1
    never_renamed = replace(RICH, record={**RICH.record, "name": "test-device"})
    assert entry_text(never_renamed) == entry_text(RICH) and "sealed as" not in entry_text(RICH)
    assert "sealed as" not in entry_text(replace(PLAIN, name="two lines", record={"name": "two\nlines"}))  # the same on one line
    assert "sealed as" not in entry_text(replace(PLAIN, record={"name": ""})) + entry_text(replace(PLAIN, record={"name": None}))


def test_every_listing_shows_the_name_an_entry_has_now() -> None:
    renamed = replace(RICH, name="ring R3-C2, the good one", record={**RICH.record, "name": "sealed-name"})
    assert "  ring R3-C2, the good one  " in entry_line(renamed)
    assert '<span class="datman-star">★★</span> ring R3-C2, the good one</div>' in entry_html(renamed)
    assert page_data(gallery_page([renamed]))[0]["name"] == "ring R3-C2, the good one"
    for shown_as in (entry_line(renamed), entries_table([renamed]), entry_html(renamed), entries_html([renamed]), gallery_page([renamed])):
        assert "ring R3-C2, the good one" in shown_as and "sealed-name" not in shown_as


def test_entry_text_keeps_long_and_odd_values_on_one_line() -> None:
    entry = replace(PLAIN, meta={"trace": list(range(5000)), "text": "two\nlines", "none": {}}, files=("one.bin",))
    lines = entry_text(entry).splitlines()
    trace = next(line for line in lines if line.startswith("  trace = "))
    assert len(trace) < 220 and trace.endswith("…")
    assert "  text = two lines" in lines and "  none = {}" in lines
    assert "  one.bin  ?" in lines  # a file the manifest does not list has no known size
    assert "  size      0 B in 1 data file" in lines


def test_entries_table() -> None:
    assert entries_table([PLAIN, HIDDEN, RICH, STUB]) == "\n".join(
        [
            "        ID                    CREATED           PROJECT          NAME         TAGS            SIZE",
            "★★      20261216-215806-k3f9  2026-12-16 21:58  exp-cavity_scan  test-device  good, manual  1.3 MB",
            "        20261215-101500-ab12  2026-12-15 10:15  exp-cavity_scan  sweep                         0 B",
            "        20261213-215806-ef56  2026-12-13 21:58  exp-cavity_scan  far away                      0 B  stub",
            "hidden  20261214-215806-cd34  2026-12-14 21:58  exp-cavity_scan  dark count                    0 B",
        ]
    )


def test_entries_table_has_no_marker_or_stub_column_without_need() -> None:
    assert entries_table([PLAIN]) == "\n".join(
        [
            "ID                    CREATED           PROJECT          NAME   TAGS  SIZE",
            "20261215-101500-ab12  2026-12-15 10:15  exp-cavity_scan  sweep         0 B",
        ]
    )


def test_entries_table_puts_important_entries_first_and_keeps_the_given_order_otherwise() -> None:
    entries = [numbered(1), numbered(2, priority=-1), numbered(3, priority=1), numbered(4), numbered(5, priority=3)]
    names = [line.split("exp-cavity_scan")[1].split()[1] for line in entries_table(entries).splitlines()[1:]]
    assert names == ["5", "3", "1", "4", "2"]


def test_entries_table_fits_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    long = replace(
        RICH,
        name="a rather long name that describes the measurement in every detail",
        project="sim-dipole_induced_transparency",
        tags=("calibration", "good", "manual", "room-temperature", "weekly"),
    )
    for width in (80, 100, 120):
        monkeypatch.setenv("COLUMNS", str(width))
        lines = entries_table([long, PLAIN, STUB, HIDDEN]).splitlines()
        assert all(len(line) < width for line in lines)
        assert "…" in lines[1] and long.id in lines[1] and "2026-12-16 21:58" in lines[1] and "1.3 MB" in lines[1]
        assert lines[3].endswith("stub")
    monkeypatch.setenv("COLUMNS", "400")
    assert "…" not in entries_table([long]) and long.name in entries_table([long])


def test_entries_table_falls_back_to_120_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setattr(display.shutil, "get_terminal_size", lambda fallback: os.terminal_size(fallback))
    wide = replace(RICH, name="n" * 300, tags=("t" * 100,))
    assert max(map(len, entries_table([wide]).splitlines())) == 119


def test_entries_table_aligns_wide_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "100")
    wide = replace(PLAIN, name="腔扫描 第三次 温度稳定后重新测量的结果", tags=("好",))
    entries = [wide, replace(RICH, name="n" * 60), PLAIN]
    lines = entries_table(entries).splitlines()
    assert len({columns(line) for line in lines}) == 1  # the size column ends every line at the same place
    assert all(columns(line) < 100 for line in lines)
    assert "腔扫描" in lines[2] and "…" in lines[2]


def test_entries_table_limit() -> None:
    entries = [numbered(number) for number in range(5)]
    lines = entries_table(entries, limit=2).splitlines()
    assert len(lines) == 4 and "run 0" in lines[1] and "run 1" in lines[2] and lines[3] == "… and 3 more"
    assert len(entries_table(entries, limit=5).splitlines()) == 6 == len(entries_table(entries).splitlines())
    assert "more" not in entries_table(entries, limit=9)


def test_entries_table_limit_keeps_the_important_entries() -> None:
    entries = [numbered(1), numbered(2), numbered(3, priority=1)]
    assert "run 3" in entries_table(entries, limit=1) and "… and 2 more" in entries_table(entries, limit=1)


def test_nothing_to_show() -> None:
    assert entries_table([]) == "no entries"
    assert entries_table(iter([])) == "no entries"
    assert "no entries" in entries_html([])
    assert "datman-card" not in body(entries_html([]))


def test_meta_items_flattens_and_renders_values() -> None:
    meta = {"a": {"b": 1, "c": {"d": "text"}}, "list": [1, "x", None], "flag": False, "empty": {}, "nothing": None}
    assert meta_items(meta) == [
        ("a.b", "1"),
        ("a.c.d", "text"),
        ("list", '[1, "x", null]'),
        ("flag", "false"),
        ("empty", "{}"),
        ("nothing", "null"),
    ]
    assert meta_items({}) == []
    assert meta_items({"when": CREATED, "name": "腔"}) == [("when", f'"{CREATED}"'), ("name", "腔")]


# --- notebook HTML ------------------------------------------------------------------------


def test_entry_html_shows_the_whole_entry() -> None:
    html = entry_html(RICH)
    for expected in (
        '<span class="datman-star">★★</span> test-device',
        "20261216-215806-k3f9",
        "2026-12-16 21:58 · 1.3 MB",
        "exp-cavity_scan",
        "Ada Lovelace@LAB-PC",
        '<span class="datman-tag">good</span><span class="datman-tag">manual</span>',
        "current tuned by hand\n\n[2026-12-18 10:12 Ada Lovelace] looks good",
        '<span class="datman-key">raw/trace-001.npy</span><span>1.2 MB</span>',
        '<span class="datman-key">scan.csv</span><span>17.8 kB</span>',
        "<details><summary>metadata (5)</summary>",
        '<span class="datman-key">lockin.time_constant_s</span><span>0.3</span>',
        '<span class="datman-key">sweep_nm</span><span>[1550.0, 1551.0]</span>',
        "<details><summary>source</summary>",
        '<span class="datman-key">commit</span><span>3f2a9c1</span>',
        '<span class="datman-key">python</span><span>3.12.10</span>',
        f"{shown(FOLDER)}</div>",
        "no preview",
    ):
        assert expected in html
    assert "platform" not in html  # an unknown source value is left out
    assert '<div class="datman-entry datman-starred">' in html and "stub" not in html


def test_entry_html_of_a_bare_entry() -> None:
    html = entry_html(PLAIN)
    assert "<details><summary>metadata (0)</summary>" in html
    assert "<summary>source</summary>" not in html and "datman-notes" not in body(html)
    assert '<div class="datman-entry">' in html and "★" not in html and "datman-badge" not in body(html)


def test_entry_html_marks_hidden_entries_and_stubs() -> None:
    hidden, stub = entry_html(HIDDEN), entry_html(STUB)
    assert 'class="datman-entry datman-dim"' in hidden and '<span class="datman-badge">hidden</span>' in hidden
    assert '<span class="datman-badge">stub</span>' in stub and '<div class="datman-entry">' in stub


def test_entry_html_lists_a_dozen_files_and_counts_the_rest() -> None:
    names = tuple(f"part-{number:02d}.npy" for number in range(15))
    html = entry_html(replace(PLAIN, files=names, record={"files": {f"data/{name}": {"size": 2048} for name in names}}))
    assert html.count("<span>2.0 kB</span>") == 12 and "part-11.npy" in html and "part-12.npy" not in html
    assert "… and 3 more files" in html


@pytest.mark.parametrize("render", [entry_html, lambda entry: entries_html([entry])])
def test_notebook_html_escapes_every_value(render: Any) -> None:
    html = render(HOSTILE)
    for raw in RAW_MARKUP:
        assert raw not in html
    assert "&lt;script&gt;alert(&quot;name&quot;)&lt;/script&gt;" in html
    assert "&lt;/script&gt;&lt;img src=x onerror=alert(&#x27;notes&#x27;)&gt;" in html
    assert "&lt;u&gt;tag&lt;/u&gt;" in html and "&lt;p&gt;roject" in html
    assert "<script" not in html


def test_entry_html_escapes_metadata_files_and_identity() -> None:
    html = entry_html(HOSTILE)
    for expected in (
        '<span class="datman-key">&lt;b&gt;key&lt;/b&gt;</span><span>&lt;i&gt;value&lt;/i&gt; &amp; more</span>',
        "[&quot;&lt;/script&gt;&quot;, &quot;&lt;!--&quot;]",
        "&lt;a href=//evil.example&gt;repo&lt;/a&gt;",
        "&lt;s&gt;.csv",
        "&lt;em&gt;Ada&lt;/em&gt;@&lt;host&gt;",
        "&lt;wbr&gt;",
    ):
        assert expected in html


def test_notebook_html_is_self_contained_and_scoped() -> None:
    for html in (entry_html(RICH), entries_html([RICH, PLAIN, HIDDEN]), entries_html([])):
        style, markup = html.removeprefix("<style>").split("</style>")
        assert html.startswith("<style>") and html.count("<style>") == 1
        selectors = [selector for group in re.findall(r"([^{}]+)\{", style) for selector in group.split(",")]
        assert selectors and all(selector.strip().startswith(".datman-") for selector in selectors)
        classes = [name for names in re.findall(r'class="([^"]*)"', markup) for name in names.split()]
        assert classes and all(name.startswith("datman-") for name in classes)
        assert not re.search(r"<(script|link|iframe)|@import|url\(|https?:", style)
        assert not re.search(r"<(script|link|iframe)|\s(src|href)=", markup)  # no preview here, so no image either


def test_preview_is_embedded_downscaled(png: Path) -> None:
    image_module = pytest.importorskip("PIL.Image")
    for html in (entry_html(replace(RICH, preview=png)), entries_html([replace(RICH, preview=png)])):
        kind, data = embedded_image(html)
        with image_module.open(io.BytesIO(data)) as image:
            assert kind == "image/png" and image.format == "PNG" and image.size == (360, 180)
        assert "no preview" not in html and not re.search(r'src="(?!data:)', html)


@pytest.mark.parametrize(
    ("size", "name", "kind", "expected"),
    [
        ((300, 1200), "tall.png", "image/png", (90, 360)),  # the long side is the one that is limited
        ((120, 60), "small.png", "image/png", (120, 60)),  # never enlarged
        ((1000, 500), "photo.jpg", "image/jpeg", (360, 180)),  # a photograph stays a JPEG
        ((720, 720), "scan.tif", "image/png", (360, 360)),  # a format browsers do not show becomes a PNG
    ],
)
def test_preview_sizes_and_formats(
    tmp_path: Path, size: tuple[int, int], name: str, kind: str, expected: tuple[int, int]
) -> None:
    image_module = pytest.importorskip("PIL.Image")
    image_module.new("RGB", size, (200, 80, 40)).save(tmp_path / name)
    found_kind, data = embedded_image(entry_html(replace(PLAIN, preview=tmp_path / name)))
    with image_module.open(io.BytesIO(data)) as image:
        assert (found_kind, image.size) == (kind, expected)


def test_preview_modes_that_need_conversion(tmp_path: Path) -> None:
    image_module = pytest.importorskip("PIL.Image")
    image_module.new("P", (500, 250)).save(tmp_path / "palette.png")
    image_module.new("RGBA", (500, 250), (0, 0, 0, 0)).save(tmp_path / "transparent.png")
    image_module.new("CMYK", (500, 250)).save(tmp_path / "print.jpg")
    for name, mode in (("palette.png", "RGBA"), ("transparent.png", "RGBA"), ("print.jpg", "RGB")):
        _, data = embedded_image(entry_html(replace(PLAIN, preview=tmp_path / name)))
        with image_module.open(io.BytesIO(data)) as image:
            assert (image.mode, image.size) == (mode, (360, 180))


def test_without_pillow_a_small_original_is_embedded_as_it_is(png: Path, no_pillow: None) -> None:
    assert png.stat().st_size <= display.EMBED_LIMIT
    for html in (entry_html(replace(PLAIN, preview=png)), entries_html([replace(PLAIN, preview=png)])):
        assert embedded_image(html) == ("image/png", png.read_bytes())


def test_without_pillow_a_large_original_becomes_a_text_placeholder(tmp_path: Path, no_pillow: None) -> None:
    exact, large = tmp_path / "exact.png", tmp_path / "large.png"
    exact.write_bytes(b"\x89PNG" + bytes(display.EMBED_LIMIT - 4))
    large.write_bytes(b"\x89PNG" + bytes(display.EMBED_LIMIT - 3))
    assert embedded_image(entry_html(replace(PLAIN, preview=exact)))[1] == exact.read_bytes()
    html = entry_html(replace(PLAIN, preview=large))
    assert "<img" not in html and "large.png cannot be shown here" in html and "base64" not in html
    assert display.EMBED_LIMIT in (400_000, 400 * 1024)


def test_a_preview_that_is_no_picture(tmp_path: Path) -> None:
    pdf, svg, script = tmp_path / "preview.pdf", tmp_path / "preview.svg", tmp_path / "<b>.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>', encoding="utf-8")
    html = entry_html(replace(PLAIN, preview=pdf))
    assert "<img" not in html and "preview.pdf cannot be shown here" in html
    assert embedded_image(entry_html(replace(PLAIN, preview=svg))) == ("image/svg+xml", svg.read_bytes())
    html = entry_html(replace(PLAIN, preview=tmp_path / "gone.png"))  # vanished: a placeholder, not an error
    assert "<img" not in html and "gone.png cannot be shown here" in html
    if sys.platform != "win32":  # Windows has no such file names
        script.write_bytes(b"%PDF-1.7\n")
        assert "&lt;b&gt;.pdf cannot be shown here" in entry_html(replace(PLAIN, preview=script))


def test_entries_html_shows_at_most_limit_cards_and_counts_the_rest() -> None:
    entries = [numbered(number) for number in range(30)]
    cards = '<div class="datman-card'
    html = entries_html(entries)
    assert html.count(cards) == 24 and "… and 6 more (30 entries in total)" in html
    assert "run 23<" in html and "run 24<" not in html
    assert entries_html(entries, limit=5).count(cards) == 5 and "… and 25 more" in entries_html(entries, limit=5)
    assert entries_html(entries[:24]).count(cards) == 24 and "more" not in body(entries_html(entries[:24]))
    assert entries_html(entries, limit=None).count(cards) == 30
    assert entries_html(iter(entries), limit=40).count(cards) == 30


def test_entries_html_puts_important_entries_first_and_dims_hidden_ones() -> None:
    entries = [numbered(1), numbered(2, priority=-1), numbered(3, priority=1), numbered(4), numbered(5, priority=2)]
    html = entries_html(entries)
    assert re.findall(r"run (\d)", html) == ["5", "3", "1", "4", "2"]
    assert re.findall(r'<div class="(datman-card[^"]*)"', html) == [
        "datman-card datman-starred",
        "datman-card datman-starred",
        "datman-card",
        "datman-card",
        "datman-card datman-dim",
    ]
    assert html.count("★") == 3 and html.count('<span class="datman-badge">hidden</span>') == 1
    assert "run 3" in entries_html(entries, limit=2) and "run 1" not in entries_html(entries, limit=2)


def test_entries_html_cards_carry_the_essentials() -> None:
    html = entries_html([RICH, STUB])
    for expected in (
        "test-device",
        "20261216-215806-k3f9",
        "2026-12-16 21:58 · 1.3 MB",
        "exp-cavity_scan",
        '<span class="datman-tag">good</span>',
        "current tuned by hand [2026-12-18 10:12 Ada Lovelace] looks good",
        '<span class="datman-badge">stub</span>',
        "no preview",
    ):
        assert expected in html


@pytest.mark.parametrize(
    "render",
    [
        entry_line,
        entry_text,
        entry_html,
        lambda entry: entries_table([entry]),
        lambda entry: entries_html([entry]),
        lambda entry: gallery_page([entry]),
    ],
)
def test_members_that_look_at_the_file_system_are_read_once(render: Any, png: Path) -> None:
    watched = Counting(replace(RICH, preview=png))
    render(watched)
    assert watched.reads["complete"] == 1 and watched.reads["preview"] <= 1


# --- standalone gallery page --------------------------------------------------------------


def test_gallery_page_is_one_standalone_document() -> None:
    page = gallery_page([RICH, PLAIN], title="cavity scans")
    assert page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>")
    assert "<title>cavity scans</title>" in page and "<h1>cavity scans</h1>" in page
    assert '<meta charset="utf-8">' in page
    assert '<input id="search" type="search"' in page and '<input id="hidden" type="checkbox">' in page
    assert "prefers-color-scheme:dark" in page
    assert page.count("<script") == 2 and page.count("</script>") == 2
    head, _, tail = page_parts(page)
    assert not re.search(r"<link|<iframe|@import|url\(|https?:|\s(src|href)=", head + tail)  # nothing is fetched
    assert "<title>datman</title>" in gallery_page([])


def test_gallery_page_embeds_the_entries_as_data(png: Path) -> None:
    data = page_data(gallery_page([PLAIN, HIDDEN, replace(RICH, preview=png), STUB]))
    assert [item["id"] for item in data] == [RICH.id, PLAIN.id, STUB.id, HIDDEN.id]  # starred first, hidden last
    assert data[0] == {
        "id": "20261216-215806-k3f9",
        "name": "test-device",
        "project": "exp-cavity_scan",
        "author": "Ada Lovelace",
        "host": "LAB-PC",
        "when": "2026-12-16 21:58",
        "size": "1.3 MB",
        "priority": 2,
        "mark": "★★",
        "stub": False,
        "tags": ["good", "manual"],
        "notes": "current tuned by hand\n\n[2026-12-18 10:12 Ada Lovelace] looks good",
        "files": "raw/trace-001.npy, scan.csv",
        "meta": [
            ["lockin.time_constant_s", "0.3"],
            ["points", "41"],
            ["ok", "true"],
            ["fit", "null"],
            ["sweep_nm", "[1550.0, 1551.0]"],
        ],
        "folder": shown(FOLDER),
        "link": FOLDER.as_uri(),
        "preview": png.as_uri(),
    }
    assert data[1]["preview"] is None and data[1]["mark"] == "" and data[1]["files"] == ""
    assert data[2]["stub"] is True
    assert data[3]["priority"] == -1 and data[3]["mark"] == "hidden"


def test_gallery_page_links_previews_by_file_uri(png: Path) -> None:
    page = gallery_page([replace(RICH, preview=png)])
    assert png.as_uri() in page and png.as_uri().startswith("file:///")
    assert "base64" not in page


def test_gallery_page_embeds_hostile_text_safely() -> None:
    page = gallery_page([HOSTILE], title="<script>alert('title')</script>")
    assert page.count("<script") == 2 and page.count("</script>") == 2
    assert not set("<>&") & set(page_parts(page)[1])  # nothing in the data can end or open an element
    for raw in RAW_MARKUP:
        assert raw not in page
    assert "<title>&lt;script&gt;alert(&#x27;title&#x27;)&lt;/script&gt;</title>" in page
    (item,) = page_data(page)
    assert item["name"] == HOSTILE.name and item["notes"] == HOSTILE.notes and item["tags"] == ["<u>tag</u>"]
    assert item["meta"] == [["<b>key</b>", "<i>value</i> & more"], ["nested.list", '["</script>", "<!--"]']]
    assert item["project"] == "<p>roject" and item["author"] == "<em>Ada</em>" and item["files"] == "<s>.csv"
    assert item["folder"].endswith("<wbr>") and "%3Cwbr%3E" in item["link"]


def test_gallery_page_never_builds_markup_from_values() -> None:
    script = gallery_page([]).split("</script>")[1]
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "document.write" not in script
    assert "textContent" in script and "JSON.parse" in script


def test_gallery_page_shortens_what_is_long() -> None:
    names = tuple(f"part-{number:02d}.npy" for number in range(15))
    (item,) = page_data(gallery_page([replace(PLAIN, files=names, meta={"trace": list(range(5000))})]))
    assert item["files"].endswith("part-11.npy … and 3 more") and item["files"].count(".npy") == 12
    assert len(item["meta"][0][1]) <= display.LONG_VALUE and item["meta"][0][1].endswith("…")


def test_gallery_page_of_nothing() -> None:
    page = gallery_page([])
    assert page_data(page) == [] and page.startswith("<!DOCTYPE html>")
