"""Rendering of entries: plain text for the terminal, HTML cards for notebooks, a standalone gallery page.

Everything here is a pure function over entry-like objects: only the documented `Entry` members
are used. Important entries (priority above 0) come first in every listing and carry one star per
level; abandoned ones (priority below 0) are marked `hidden`.
"""

from __future__ import annotations

import base64
import html
import io
import json
import shutil
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unicodedata import east_asian_width

from ._util import flatten, human_size, shown
from .journal import SEALED_NOTE

if TYPE_CHECKING:  # for annotations only: nothing here needs more than the documented Entry members
    from .entry import Entry

STAR = "★"
MAX_STARS = 3
THUMBNAIL = 360  # pixels on the long side of a preview embedded in a notebook
EMBED_LIMIT = 400 * 1024  # bytes: the largest original that is embedded when Pillow cannot downscale it
LONG_VALUE = 200  # characters of one metadata value that are shown
TEASER = 90  # characters of the notes shown on a small card
FILES_SHOWN = 12  # data files listed on a card

_SOURCE_KEYS = ("repo", "commit", "dirty", "script")
_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}


# --- shared pieces ------------------------------------------------------------------------


def meta_items(meta: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Flattened metadata as (dotted key, value text) pairs: text as it is, any other value as JSON."""
    return [
        (key, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str))
        for key, value in flatten(meta).items()
    ]


def _marker(priority: int) -> str:
    """One star per level above 0 (three at most), 'hidden' below 0, nothing for a normal entry."""
    if priority > 0:
        return STAR * min(priority, MAX_STARS)
    return "hidden" if priority < 0 else ""


def _by_priority(entries: Iterable[Entry]) -> list[Entry]:
    """Important entries first; the given order is kept within one priority level."""
    return sorted(entries, key=lambda entry: -entry.priority)


def _when(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M}"


def _one_line(text: str) -> str:
    """Line breaks and runs of spaces reduced to single spaces."""
    return " ".join(text.split())


def _width(text: str) -> int:
    """Terminal columns a text occupies: East Asian wide characters take two."""
    if text.isascii():
        return len(text)
    return len(text) + sum(east_asian_width(character) in "WF" for character in text)


def _clip(text: str, width: int) -> str:
    """Cut a text to `width` terminal columns; an ellipsis marks the cut."""
    if _width(text) <= width:
        return text
    text = text[:width]  # no character is narrower than one column
    while text and _width(text) >= width:
        text = text[:-1]
    return text + "…"


def _pad(text: str, width: int, right: bool = False) -> str:
    gap = " " * max(width - _width(text), 0)
    return gap + text if right else text + gap


def _short(value: str) -> str:
    """A long or multi-line value on one line of bounded length."""
    return _clip(_one_line(value), LONG_VALUE)


def _file_sizes(entry: Entry) -> list[tuple[str, str]]:
    """(name, readable size) of every data file; the sizes come from the manifest of the sealed record."""
    manifest = entry.record.get("files") or {}
    sizes = {name: (manifest.get(f"data/{name}") or {}).get("size") for name in entry.files}
    return [(name, "?" if size is None else human_size(size)) for name, size in sizes.items()]


def _source_items(entry: Entry, keys: Iterable[str] | None = None) -> list[tuple[str, str]]:
    """Known provenance values as (key, text) pairs, optionally only the given keys."""
    wanted = entry.source if keys is None else {key: entry.source.get(key) for key in keys}
    return meta_items({key: value for key, value in wanted.items() if value is not None})


# --- plain text ---------------------------------------------------------------------------

_HEADERS = ("", "ID", "CREATED", "PROJECT", "NAME", "TAGS", "SIZE", "")
_FLEXIBLE = (3, 4, 5)  # project, name, tags: the columns that give way in a narrow terminal
_NARROWEST = 4
_SIZE_COLUMN = 6


def _cells(entry: Entry) -> tuple[str, ...]:
    """The table cells of an entry, in the order of `_HEADERS`."""
    return (
        _marker(entry.priority),
        entry.id,
        _when(entry.created),
        entry.project,
        _one_line(entry.name),
        ", ".join(entry.tags),
        human_size(entry.size),
        "" if entry.complete else "stub",
    )


def _aligned(rows: Sequence[tuple[str, str]]) -> list[str]:
    """Indented 'label  value' lines with the values in one column."""
    width = max((_width(label) for label, _ in rows), default=0)
    return [f"  {_pad(label, width)}  {value}" for label, value in rows]


def entry_line(entry: Entry) -> str:
    """One line for lists: priority marker, id, time, project, name, tags, size, and 'stub' if the data is elsewhere."""
    marker, ident, when, project, name, tags, size, stub = _cells(entry)
    parts = (marker, ident, when, project, name, f"[{tags}]" if tags else "", size, stub)
    return "  ".join(part for part in parts if part)


def _numbered_notes(entry: Entry) -> list[str]:
    """One block per note, numbered as `datman note ID --edit N` and `--remove N` count them.

    A note reads as in `Entry.notes`: the sealed one bare, a later one after `[when author]`; a note
    whose text was replaced also says when.
    """
    notes = entry.note_list
    width = len(str(len(notes)))
    lines: list[str] = []
    for number, note in enumerate(notes, start=1):
        about = [] if note.id == SEALED_NOTE else [f"{_when(note.at)} {note.by}"]
        if note.edited:
            about.append(f"edited {_when(note.edited)}")
        text = (f"[{', '.join(about)}] " if about else "") + note.text
        for index, line in enumerate(text.splitlines() or [""]):
            margin = "" if index else str(number)
            lines.append(f"  {margin:>{width}}  {line}".rstrip())
        lines.append("")
    return lines[:-1]


def entry_text(entry: Entry) -> str:
    """Full plain-text description of one entry: what `datman show` prints."""
    marker, name, files = _marker(entry.priority), _one_line(entry.name), _file_sizes(entry)
    title = f"{marker} {name}" if entry.priority > 0 else f"{name} (hidden)" if entry.priority < 0 else name
    sealed_as = entry.record.get("name")  # the name of the folder: worth a line once the entry goes by another
    renamed = isinstance(sealed_as, str) and _one_line(sealed_as) not in ("", name)
    facts = [
        ("id", entry.id),
        *([("sealed as", _one_line(sealed_as))] if renamed else []),
        ("project", entry.project),
        ("created", entry.created.isoformat(sep=" ", timespec="seconds")),
        ("author", f"{entry.author}@{entry.host}"),
        ("priority", f"{entry.priority} {marker}".rstrip()),
        ("tags", ", ".join(entry.tags) or "-"),
        ("size", f"{human_size(entry.size)} in {len(files)} data file{'' if len(files) == 1 else 's'}"),
        ("data", "complete" if entry.complete else "stub (the data files are not in this folder)"),
        ("folder", shown(entry.folder)),
    ]
    sections = {
        "files": _aligned(files),
        "notes": _numbered_notes(entry),
        "metadata": [f"  {key} = {_short(value)}" for key, value in meta_items(entry.meta)],
        "source": _aligned(_source_items(entry, _SOURCE_KEYS)),
    }
    lines = [title, *_aligned(facts)]
    for heading, body in sections.items():
        if body:
            lines += ["", heading, *body]
    return "\n".join(lines)


def entries_table(entries: Iterable[Entry], limit: int | None = None) -> str:
    """Aligned plain-text table, important entries first, fitted to the width of the terminal."""
    ordered = _by_priority(entries)
    if not ordered:
        return "no entries"
    shown = ordered if limit is None else ordered[:limit]
    rows = [_HEADERS, *(_cells(entry) for entry in shown)]
    widths = [max(_width(row[column]) for row in rows) for column in range(len(_HEADERS))]
    used = [column for column, width in enumerate(widths) if width]  # no stars or no stubs: no such column
    room = shutil.get_terminal_size(fallback=(120, 24)).columns - 1 - 2 * (len(used) - 1)
    while sum(widths) > room:
        widest = max(_FLEXIBLE, key=lambda column: widths[column])
        if widths[widest] <= _NARROWEST:
            break
        widths[widest] -= 1
    lines = [
        "  ".join(_pad(_clip(row[column], widths[column]), widths[column], column == _SIZE_COLUMN) for column in used)
        for row in rows
    ]
    if len(shown) < len(ordered):
        lines.append(f"… and {len(ordered) - len(shown)} more")
    return "\n".join(line.rstrip() for line in lines)


# --- notebook HTML ------------------------------------------------------------------------

# One style block per snippet, every rule scoped by the "datman-" class prefix. Colours are inherited
# and borders translucent, so the cards read on light and on dark notebook themes alike.
_STYLE = """<style>
.datman-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px;align-items:start}
.datman-card,.datman-entry{box-sizing:border-box;min-width:0;padding:8px 10px;border:1px solid rgba(128,128,128,.4);
border-radius:6px;background:transparent;color:inherit;font-size:13px;line-height:1.45;text-align:left;
overflow-wrap:anywhere}
.datman-entry{display:flex;flex-wrap:wrap;gap:8px 16px;max-width:960px}
.datman-entry>.datman-pic{flex:0 1 360px}
.datman-entry>.datman-body{flex:1 1 280px;min-width:0}
.datman-starred{border-color:rgba(200,138,4,.8)}
.datman-dim{opacity:.55}
.datman-pic{display:flex;align-items:center;justify-content:center;min-width:0}
.datman-card>.datman-pic{height:140px;margin-bottom:6px}
.datman-pic img{display:block;max-width:100%;max-height:100%;height:auto;margin:0;object-fit:contain;
background:#fff;border-radius:3px}
.datman-none{box-sizing:border-box;display:flex;align-items:center;justify-content:center;width:100%;height:100%;
min-height:90px;padding:4px;border:1px dashed rgba(128,128,128,.5);border-radius:3px;font-size:12px;opacity:.7;
text-align:center}
.datman-name{font-size:14px;font-weight:600}
.datman-star{color:#c88a04}
.datman-badge{padding:0 5px;border:1px solid rgba(128,128,128,.55);border-radius:3px;font-size:11px;font-weight:400}
.datman-id,.datman-key{font-family:ui-monospace,SFMono-Regular,Consolas,Menlo,monospace;font-size:12px;opacity:.75}
.datman-sub,.datman-more{font-size:12px;opacity:.75}
.datman-sub>span{display:inline-block;max-width:100%}
.datman-sub>span:first-child{white-space:nowrap}
.datman-more{margin:8px 2px}
.datman-tag{display:inline-block;margin:3px 4px 0 0;padding:0 7px;border:1px solid rgba(128,128,128,.5);
border-radius:9px;font-size:11px}
.datman-teaser{margin-top:4px;font-size:12px}
.datman-notes{margin:8px 0;white-space:pre-wrap}
.datman-kv{display:grid;grid-template-columns:minmax(0,max-content) minmax(0,1fr);gap:1px 14px;margin:4px 0;
font-size:12px}
.datman-entry details{margin:6px 0}
.datman-entry summary{cursor:pointer;font-size:12px}
</style>"""


def _esc(value: object) -> str:
    """Any value as text that is safe inside HTML content and attribute values."""
    return html.escape(str(value), quote=True)


def _thumbnail(path: Path) -> tuple[bytes, str] | None:
    """A preview downscaled with Pillow as (image bytes, MIME type); None if Pillow is missing or cannot read it."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as image:
            jpeg = image.format == "JPEG"
            if image.mode not in (("RGB", "L") if jpeg else ("RGB", "RGBA", "L", "LA")):
                image = image.convert("RGB" if jpeg else "RGBA")
            image.thumbnail((THUMBNAIL, THUMBNAIL))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG" if jpeg else "PNG", optimize=True)
    except Exception:  # not a picture Pillow reads (SVG, PDF, ...), or a damaged or unreachable file
        return None
    return buffer.getvalue(), "image/jpeg" if jpeg else "image/png"


def _data_uri(path: Path) -> str | None:
    """A preview as data URI: downscaled by Pillow, else the original if it is a small image; None otherwise."""
    picture = _thumbnail(path)
    if picture is None:
        kind = _IMAGE_TYPES.get(path.suffix.lower())
        try:
            if kind is None or path.stat().st_size > EMBED_LIMIT:
                return None
            picture = path.read_bytes(), kind
        except OSError:
            return None
    data, kind = picture
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"


def _picture(entry: Entry) -> str:
    """The preview of an entry as an image with embedded data, or a text placeholder."""
    preview = entry.preview  # asked for once: finding it may touch another root
    if preview is None:
        return '<div class="datman-none">no preview</div>'
    uri = _data_uri(Path(preview))
    if uri is None:
        return f'<div class="datman-none">{_esc(Path(preview).name)} cannot be shown here</div>'
    return f'<img src="{uri}" alt="preview">'


def _classes(base: str, entry: Entry) -> str:
    return base + (" datman-starred" if entry.priority > 0 else " datman-dim" if entry.priority < 0 else "")


def _title(entry: Entry) -> str:
    """The name of an entry with its stars and its 'hidden' and 'stub' badges."""
    stars = f'<span class="datman-star">{_marker(entry.priority)}</span> ' if entry.priority > 0 else ""
    labels = (["hidden"] if entry.priority < 0 else []) + ([] if entry.complete else ["stub"])
    badges = "".join(f' <span class="datman-badge">{label}</span>' for label in labels)
    return f'<div class="datman-name">{stars}{_esc(entry.name)}{badges}</div>'


def _summary(entry: Entry, *more: str) -> str:
    """What every card says first: name, id, one line of facts (each wraps as a whole), tags."""
    facts = [f"{_when(entry.created)} · {human_size(entry.size)}", entry.project, *more]
    line = " · ".join(f"<span>{_esc(fact)}</span>" for fact in facts)
    tags = "".join(f'<span class="datman-tag">{_esc(tag)}</span>' for tag in entry.tags)
    return (
        f"{_title(entry)}"
        f'<div class="datman-id">{_esc(entry.id)}</div>'
        f'<div class="datman-sub">{line}</div>'
        f"<div>{tags}</div>"
    )


def _pairs(pairs: Iterable[tuple[str, str]]) -> str:
    """A two-column grid of keys and values; nothing at all without pairs."""
    cells = "".join(f'<span class="datman-key">{_esc(key)}</span><span>{_esc(value)}</span>' for key, value in pairs)
    return f'<div class="datman-kv">{cells}</div>' if cells else ""


def _card(entry: Entry) -> str:
    """One small card of the notebook gallery."""
    teaser = f'<div class="datman-teaser">{_esc(_clip(_one_line(entry.notes), TEASER))}</div>' if entry.notes else ""
    return (
        f'<div class="{_classes("datman-card", entry)}">'
        f'<div class="datman-pic">{_picture(entry)}</div>'
        f"{_summary(entry)}{teaser}</div>"
    )


def entry_html(entry: Entry) -> str:
    """Notebook card of one entry: preview, facts, tags, notes, files and collapsible metadata."""
    files, metadata, source = _file_sizes(entry), meta_items(entry.meta), _source_items(entry)
    more = len(files) - FILES_SHOWN
    body = [
        _summary(entry, f"{entry.author}@{entry.host}"),
        f'<div class="datman-notes">{_esc(entry.notes)}</div>' if entry.notes else "",
        _pairs(files[:FILES_SHOWN]),
        f'<div class="datman-sub">… and {more} more files</div>' if more > 0 else "",
        f"<details><summary>metadata ({len(metadata)})</summary>"
        f"{_pairs((key, _short(value)) for key, value in metadata)}</details>",
        f"<details><summary>source</summary>{_pairs(source)}</details>" if source else "",
        f'<div class="datman-sub">{_esc(shown(entry.folder))}</div>',
    ]
    return (
        f'{_STYLE}<div class="{_classes("datman-entry", entry)}">'
        f'<div class="datman-pic">{_picture(entry)}</div>'
        f'<div class="datman-body">{"".join(body)}</div></div>'
    )


def entries_html(entries: Iterable[Entry], limit: int | None = 24) -> str:
    """Notebook gallery: one small card per entry, important ones first, at most `limit` cards."""
    ordered = _by_priority(entries)
    if not ordered:
        return f'{_STYLE}<div class="datman-more">no entries</div>'
    shown = ordered if limit is None else ordered[:limit]
    more = len(ordered) - len(shown)
    tail = f'<div class="datman-more">… and {more} more ({len(ordered)} entries in total)</div>' if more else ""
    return f'{_STYLE}<div class="datman-grid">{"".join(map(_card, shown))}</div>{tail}'


# --- standalone gallery page --------------------------------------------------------------

_PAGE_HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>@TITLE@</title>
<style>
:root{color-scheme:light dark;--page:#f4f5f7;--card:#fff;--text:#1d2025;--dim:#5f6b7a;--line:#d5d9e0;
--star:#c88a04;--link:#1d5fd1}
@media (prefers-color-scheme:dark){:root{--page:#15171b;--card:#1e2126;--text:#e4e7ec;--dim:#9aa4b2;
--line:#363b45;--star:#f0b232;--link:#8ab4f8}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif}
header{position:sticky;top:0;z-index:1;display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;
padding:10px 16px;background:var(--page);border-bottom:1px solid var(--line)}
h1{margin:0;font-size:17px}
#search{flex:1 1 260px;max-width:560px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;
background:var(--card);color:inherit;font:inherit}
label,#count{color:var(--dim);white-space:nowrap}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));grid-auto-flow:dense;gap:12px;
align-items:start;padding:16px}
.card{min-width:0;padding:10px;border:1px solid var(--line);border-radius:8px;background:var(--card);
overflow-wrap:anywhere;scroll-margin:72px 0 12px}
.starred{border-color:var(--star)}
.dim{opacity:.55}
.thumb{display:flex;align-items:center;justify-content:center;height:160px;margin-bottom:8px;border-radius:4px;
color:var(--dim);font-size:12px;text-decoration:none}
.thumb:not([href]){border:1px dashed var(--line)}
.thumb img{max-width:100%;max-height:100%;object-fit:contain;border-radius:4px;background:#fff}
.open{grid-column:1/-1;display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:0 18px}
.open .thumb{height:auto;min-height:160px;margin:0;align-items:flex-start}
.open .thumb img{max-height:80vh}
@media (max-width:700px){.open{display:block}}
[hidden]{display:none!important}
.name{font-size:15px;font-weight:600}
.star{color:var(--star)}
.badge{margin-left:6px;padding:0 5px;border:1px solid var(--line);border-radius:3px;color:var(--dim);
font-size:11px;font-weight:400}
.id,.key{color:var(--dim);font:12px ui-monospace,SFMono-Regular,Consolas,Menlo,monospace}
.sub,summary{color:var(--dim);font-size:12px}
.sub>span{display:inline-block;max-width:100%}
.sub>span:first-child{white-space:nowrap}
.tag{display:inline-block;margin:4px 4px 0 0;padding:0 8px;border:1px solid var(--line);border-radius:10px;
font-size:12px}
details{margin-top:8px}
summary{cursor:pointer}
.notes{margin:8px 0;white-space:pre-wrap}
.kv{display:grid;grid-template-columns:minmax(0,max-content) minmax(0,1fr);gap:2px 14px;margin:8px 0;font-size:12px}
.path{display:block;color:var(--link);font-size:12px}
</style>
</head>
<body>
<header>
<h1>@TITLE@</h1>
<input id="search" type="search" placeholder="search id, name, project, tags, notes, metadata" autofocus>
<label><input id="hidden" type="checkbox"> show hidden <span id="concealed"></span></label>
<span id="count"></span>
</header>
<main id="cards"></main>
<script id="entries" type="application/json">"""

# The script builds every node with textContent, so no value of an entry is ever parsed as markup.
_PAGE_TAIL = r"""</script>
<script>
{
  const entries = JSON.parse(document.getElementById("entries").textContent);
  const search = document.getElementById("search"), hidden = document.getElementById("hidden");
  const add = (parent, tag, name, text) => {
    const node = parent.appendChild(document.createElement(tag));
    if (name) node.className = name;
    if (text != null) node.textContent = text;
    return node;
  };
  const cards = entries.map(entry => {
    const level = entry.priority > 0 ? " starred" : entry.priority < 0 ? " dim" : "";
    const card = add(document.getElementById("cards"), "article", "card" + level);
    const thumb = add(card, "a", "thumb", entry.preview ? null : "no preview");
    if (entry.preview) {
      thumb.href = entry.preview;
      thumb.target = "_blank";
      const image = add(thumb, "img");
      image.loading = "lazy";
      image.alt = "preview";
      image.onerror = () => { thumb.textContent = "open the preview"; };
      image.src = entry.preview;
    }
    const body = add(card, "div");
    const name = add(body, "div", "name");
    if (entry.priority > 0) add(name, "span", "star", entry.mark + " ");
    name.append(entry.name);
    if (entry.priority < 0) add(name, "span", "badge", entry.mark);
    if (entry.stub) add(name, "span", "badge", "stub");
    add(body, "div", "id", entry.id);
    const facts = add(body, "div", "sub");
    add(facts, "span", "", entry.when + " \u00b7 " + entry.size);
    facts.append(" \u00b7 ");
    add(facts, "span", "", entry.project);
    const tags = add(body, "div");
    for (const tag of entry.tags) add(tags, "span", "tag", tag);
    const details = add(body, "details");
    add(details, "summary", "", "details");
    details.addEventListener("toggle", () => {
      card.classList.toggle("open", details.open);
      if (details.open) card.scrollIntoView({block: "nearest"});
      if (details.childElementCount > 1) return;
      if (entry.notes) add(details, "div", "notes", entry.notes);
      add(details, "div", "sub", entry.author + "@" + entry.host);
      if (entry.files) add(details, "div", "sub", entry.files);
      const table = add(details, "div", "kv");
      for (const [key, value] of entry.meta) {
        add(table, "span", "key", key);
        add(table, "span", "", value);
      }
      add(details, "a", "path", entry.folder).href = entry.link;
    });
    const fields = [entry.id, entry.name, entry.project, entry.author, ...entry.tags, entry.notes];
    const text = fields.concat(entry.meta.map(pair => pair.join("="))).join("\n").toLowerCase();
    return {card, text, concealed: entry.priority < 0};
  });
  const concealed = cards.filter(item => item.concealed).length;
  hidden.disabled = !concealed;
  document.getElementById("concealed").textContent = "(" + concealed + ")";
  const update = () => {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    let shown = 0;
    for (const item of cards) {
      item.card.hidden = item.concealed && !hidden.checked || !words.every(word => item.text.includes(word));
      shown += !item.card.hidden;
    }
    const total = cards.length === 1 ? "1 entry" : cards.length + " entries";
    document.getElementById("count").textContent = cards.length ? shown + " of " + total : "no entries";
  };
  search.addEventListener("input", update);
  hidden.addEventListener("change", update);
  update();
}
</script>
</body>
</html>
"""


def _file_uri(path: Path) -> str:
    return Path(path).absolute().as_uri()


def _page_record(entry: Entry) -> dict[str, Any]:
    """What the gallery page needs to know about one entry, as plain JSON values."""
    files, preview = entry.files, entry.preview
    more = len(files) - FILES_SHOWN
    return {
        "id": entry.id,
        "name": entry.name,
        "project": entry.project,
        "author": entry.author,
        "host": entry.host,
        "when": _when(entry.created),
        "size": human_size(entry.size),
        "priority": entry.priority,
        "mark": _marker(entry.priority),
        "stub": not entry.complete,
        "tags": list(entry.tags),
        "notes": entry.notes,
        "files": ", ".join(files[:FILES_SHOWN]) + (f" … and {more} more" if more > 0 else ""),
        "meta": [[key, _short(value)] for key, value in meta_items(entry.meta)],
        "folder": shown(entry.folder),
        "link": _file_uri(entry.folder),
        "preview": None if preview is None else _file_uri(preview),
    }


def gallery_page(entries: Iterable[Entry], title: str = "datman") -> str:
    """Standalone HTML page for a web browser: searchable cards, important ones first, previews linked by file URI."""
    records = [_page_record(entry) for entry in _by_priority(entries)]
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
    for character in "<>&":  # so that no value can close the script element or open a comment inside it
        payload = payload.replace(character, f"\\u{ord(character):04x}")
    return _PAGE_HEAD.replace("@TITLE@", _esc(title)) + payload + _PAGE_TAIL
