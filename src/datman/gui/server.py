"""The GUI as a web server for this computer only: one page, and what that page asks for.

`App` answers the questions of the page with plain values and knows nothing of HTTP; `_Handler` is
the plumbing between the two. Reading never touches the remote; a change goes to every copy of an
entry, as it does from Python and from the command line.

The server listens on 127.0.0.1 and answers only to who shows its key: `datman gui` hands the key to
the browser in the address it opens, the page receives it and sends it along from then on.
"""

from __future__ import annotations

import hmac
import json
import math
import os
import secrets
import sys
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .. import __version__, display, roots
from .._store import Store
from .._util import DATA_DIR, clean_priority, clean_tags, human_size, iso, shown
from ..entry import Entry, relative_name
from ..errors import DatmanError, EntryNotFound
from ..journal import SEALED_NOTE
from ..query import Entries, select
from .index import Index

STATIC = Path(__file__).parent / "static"
PAGE_SIZE = 100
MOST_AT_ONCE = 2000  # entries one answer lists at most
UNDO_KEPT = 30
THUMBNAILS_KEPT = 400
WORKERS = 8  # copies on a network drive answer slowly: a batch writes to several entries at once
LOOK_EVERY = 1.5  # seconds between two looks at the data folder while a page listens

_HTML = "text/html; charset=utf-8"
_STATIC_FILES = {  # the files of the page, by the name they are asked for: nothing else is ever served from there
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "icon.svg": "image/svg+xml",
}
WRITERS = 64  # locks that keep two requests from changing one entry at the same moment
_SORTS: dict[str, Callable[[Entries], Iterable[Entry]]] = {
    "priority": lambda found: found,  # as `find` orders them: the important first, then the best match, then the newest
    "newest": lambda found: sorted(found, key=lambda entry: (entry.created, entry.id), reverse=True),
    "oldest": lambda found: sorted(found, key=lambda entry: (entry.created, entry.id)),
    "name": lambda found: sorted(found, key=lambda entry: (entry.name.casefold(), entry.id)),
    "largest": lambda found: sorted(found, key=lambda entry: (-entry.size, entry.id)),
}
_SHOWS = ("normal", "starred", "all", "hidden")
_PAGE_POLICY = "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors *"

Step = tuple[str, str, Any]  # (entry id, action, value): one change to one entry


class App:
    """What the page can ask and do. Safe to use from several threads."""

    def __init__(self, store: Store | None = None, *, key: str | None = None) -> None:
        self.store = Store.from_config() if store is None else store
        self.index = Index(self.store)
        self.key = key or secrets.token_urlsafe(24)
        self._undo: OrderedDict[str, tuple[str, list[Step]]] = OrderedDict()
        self._thumbnails: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
        self._lock = threading.Lock()
        self._writing = [threading.Lock() for _ in range(WRITERS)]

    # --- reading ----------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        """What the page shows around the entries: where the data is, the projects, every tag in use."""
        self.index.refresh()
        return {**self.index.describe(), "version": __version__, "tags": self.index.tags()}

    def entries(
        self,
        *,
        text: str = "",
        fuzzy: bool = False,
        projects: Iterable[str] = (),
        tags: Iterable[str] = (),
        since: str = "",
        until: str = "",
        show: str = "normal",
        sort: str = "priority",
        offset: int = 0,
        limit: int = PAGE_SIZE,
        ids: bool = False,
    ) -> dict[str, Any]:
        """One page of the entries that pass the filters, with the tags they carry and how often.

        A tag that starts with "!" must be absent. `show`: "normal" leaves hidden entries out,
        "starred" keeps the important ones, "all" includes the hidden, "hidden" shows only those.
        When no entry holds the words of `text` exactly, the close ones are listed (`loose`).
        """
        if show not in _SHOWS or sort not in _SORTS:
            raise ValueError(f"show is one of {_SHOWS} and sort one of {tuple(_SORTS)}")
        version = self.index.refresh()
        pool = self.index.entries()
        wanted = set(projects)
        if wanted:
            pool = [entry for entry in pool if entry.project in wanted]
        filters: dict[str, Any] = {
            "tags": list(tags) or None,
            "since": since or None,
            "until": until or None,
            "hidden": show in ("all", "hidden"),
            "min_priority": 1 if show == "starred" else None,
            "where": (lambda entry: entry.priority < 0) if show == "hidden" else None,
        }
        text = text.strip()
        found = select(pool, text=text or None, fuzzy=fuzzy, **filters)
        loose = False
        if text and not fuzzy and not found:
            found = select(pool, text=text, fuzzy=True, **filters)
            loose = bool(found)
        ordered = list(_SORTS[sort](found))
        offset = max(0, offset)
        page = ordered[offset : offset + max(0, min(limit, MOST_AT_ONCE))]
        carried = Counter(tag for entry in found for tag in entry.tags)
        answer: dict[str, Any] = {
            "index": version,
            "total": len(ordered),
            "offset": offset,
            "loose": loose,
            "entries": [self._row(entry) for entry in page],
            "tags": sorted(carried.items(), key=lambda item: (-item[1], item[0].casefold())),
        }
        if ids:
            answer["ids"] = [entry.id for entry in ordered]
        return answer

    def entry(self, ident: str) -> dict[str, Any]:
        """Everything about one entry."""
        self.index.refresh()
        entry = self.index.get(ident)
        record = entry.record
        preview = _preview_file(entry)
        manifest = record.get("files") if isinstance(record.get("files"), Mapping) else {}
        prefix = DATA_DIR + "/"
        return {
            **self._row(entry),
            "sealed_name": str(record.get("name", "")),
            "meta": entry.meta,
            "notes": [_note(number, note) for number, note in enumerate(entry.note_list, 1)],
            "removed": [_note(0, note) for note in entry._effective().removed],
            "files": [
                [name[len(prefix) :], human_size(info.get("size") or 0)]
                for name, info in sorted(manifest.items())
                if name.startswith(prefix) and isinstance(info, Mapping)
            ],
            "source": entry.source,
            "sealed": iso(entry.sealed),
            "preview_path": shown(preview) if preview else None,
            "history": _history(entry.journal),
        }

    def environment(self, ident: str) -> dict[str, Any] | None:
        """The Python and package versions an entry was made with, if the project's log on this computer tells."""
        return self.index.get(ident).environment

    def _row(self, entry: Entry) -> dict[str, Any]:
        """What a line of the list shows of an entry."""
        notes = entry.note_list
        files = entry.files
        preview = entry.record.get("preview")
        remote = self.store.remote
        return {
            "id": entry.id,
            "name": entry.name,
            "project": entry.project,
            "author": entry.author,
            "host": entry.host,
            "created": iso(entry.created),
            "when": f"{entry.created:%Y-%m-%d %H:%M}",
            "tags": list(entry.tags),
            "priority": entry.priority,
            "size": human_size(entry.size),
            "files": len(files),
            "stub": bool(files) and not (entry.folder / DATA_DIR / files[0]).exists(),
            "preview": preview if isinstance(preview, str) else None,
            "notes": len(notes),
            "note": _clip(notes[-1].text, 300) if notes else "",
            "brief": [[key, _clip(value, 60)] for key, value in display.meta_items(entry.meta)[:8]],
            "renamed": entry.name != str(entry.record.get("name", "")),
            "folder": shown(entry.folder),
            "remote": shown(roots.entry_folder(remote, entry.project, entry.folder.name)) if remote is not None else None,
        }

    def picture(self, ident: str, small: bool = False) -> tuple[bytes, str]:
        """The preview of an entry as (bytes, type); `small` asks for a downscaled one, made once and kept."""
        entry = self.index.get(ident)
        path = _preview_file(entry)
        if path is None:
            raise EntryNotFound(f"entry {entry.id} has no preview on this computer")
        kind = display._IMAGE_TYPES.get(path.suffix.lower(), "application/octet-stream")
        if not small:
            return path.read_bytes(), kind
        with self._lock:
            kept = self._thumbnails.get(entry.id)
            if kept is not None:
                self._thumbnails.move_to_end(entry.id)
                return kept
        picture = display._thumbnail(path)
        if picture is None:  # without Pillow, or not a picture it reads: as it is, and not kept in memory
            return path.read_bytes(), kind
        with self._lock:
            self._thumbnails[entry.id] = picture
            while len(self._thumbnails) > THUMBNAILS_KEPT:
                self._thumbnails.popitem(last=False)
        return picture

    # --- changing ---------------------------------------------------------------------------

    def act(self, ids: Iterable[str], do: str, value: Any = None) -> dict[str, Any]:
        """Make one change to every named entry. The answer names what `undo` takes to take it back.

        `do` and `value`: "tag" and "untag" with tags; "priority" with a level; "rename" with a name;
        "note" with a text; "edit_note" with [note id, text]; "remove_note" and "restore_note" with a note id.
        """
        ids = list(dict.fromkeys(ids))
        if do not in _ACTIONS:
            raise ValueError(f"cannot {do!r} an entry: the actions are {', '.join(_ACTIONS)}")
        if not ids:
            raise ValueError("no entry was named")
        try:
            value = _ACTIONS[do][0](value)
        except TypeError as error:
            raise ValueError(str(error)) from None
        return self._carry_out([(ident, do, value) for ident in ids], _label(do, value))

    def undo(self, token: str) -> dict[str, Any]:
        """Take back what one `act` did."""
        with self._lock:
            kept = self._undo.pop(token, None)
        if kept is None:
            raise ValueError("this change can no longer be taken back here")
        label, steps = kept
        return self._carry_out(steps, f"undid: {label}", undoable=False)

    def _carry_out(self, steps: list[Step], label: str, undoable: bool = True) -> dict[str, Any]:
        def one(step: Step) -> tuple[Entry | None, Step | None, str | None]:
            ident, do, value = step
            try:
                entry = self.index.get(ident)
                with self._writing[hash(entry.id) % WRITERS]:  # one change to an entry at a time: what it was before is certain
                    entry.refresh()  # another program may have changed it since the last look
                    return entry, _ACTIONS[do][1](entry, value), None
            except (DatmanError, ValueError, TypeError, OSError) as error:
                return None, None, f"{ident}: {error}"
            except Exception as error:  # a fault of datman: this entry is reported, the others are still changed
                return None, None, f"{ident}: {type(error).__name__}: {error}"

        if len(steps) == 1:
            done = [one(steps[0])]
        else:
            with ThreadPoolExecutor(WORKERS) as pool:
                done = list(pool.map(one, steps))
        touched = [entry for entry, _back, problem in done if entry is not None and problem is None]
        back = [step for _entry, step, _problem in done if step is not None]
        failed = [problem for _entry, _step, problem in done if problem is not None]
        self.index.touched(touched)
        token = None
        if undoable and back:
            token = secrets.token_urlsafe(8)
            with self._lock:
                self._undo[token] = (label, back)
                while len(self._undo) > UNDO_KEPT:
                    self._undo.popitem(last=False)
        return {
            "index": self.index.version,
            "label": label,
            "changed": len(back),
            "asked": len(steps),
            "failed": failed,
            "undo": token,
        }

    def reveal(self, ident: str) -> dict[str, Any]:
        """Open the folder of an entry in the file manager of this computer."""
        from ..cli import _open_path

        entry = self.index.get(ident)
        _open_path(entry.folder)
        return {"opened": shown(entry.folder)}


# --- the actions: (how the value is checked, how one entry is changed) --------------------------
# Changing an entry returns the step that takes the change back, or None when there was nothing to change.


def _tag(entry: Entry, tags: list[str]) -> Step | None:
    new = [tag for tag in tags if tag not in entry.tags]
    if not new:
        return None
    entry.tag(*new)
    return entry.id, "untag", new


def _untag(entry: Entry, tags: list[str]) -> Step | None:
    carried = [tag for tag in tags if tag in entry.tags]
    if not carried:
        return None
    entry.untag(*carried)
    return entry.id, "tag", carried


def _priority(entry: Entry, level: int) -> Step | None:
    before = entry.priority
    if before == level:
        return None
    entry.set_priority(level)
    return entry.id, "priority", before


def _rename(entry: Entry, name: str) -> Step | None:
    before = entry.name
    entry.rename(name)
    return None if entry.name == before else (entry.id, "rename", before)


def _add_note(entry: Entry, text: str) -> Step | None:
    before = {note.id for note in entry.note_list}
    entry.note(text)
    added = [note.id for note in entry.note_list if note.id not in before]
    return (entry.id, "remove_note", added[-1]) if added else None


def _edit_note(entry: Entry, value: tuple[str, str]) -> Step | None:
    ident, text = value
    before = entry._note(ident).text
    entry.edit_note(ident, text)
    return None if before == text.strip() else (entry.id, "edit_note", (ident, before))


def _remove_note(entry: Entry, ident: str) -> Step | None:
    entry.remove_note(ident)
    return entry.id, "restore_note", ident


def _restore_note(entry: Entry, ident: str) -> Step | None:
    entry.restore_note(ident)
    return entry.id, "remove_note", ident


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("this needs a text")
    return value.strip()


def _tags(value: Any) -> list[str]:
    tags = clean_tags(value)
    if not tags:
        raise ValueError("this needs at least one tag")
    return tags


def _note_and_text(value: Any) -> tuple[str, str]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("editing a note takes the note and its new text")
    return _text(value[0]), _text(value[1])


_ACTIONS: dict[str, tuple[Callable[[Any], Any], Callable[[Entry, Any], Step | None]]] = {
    "tag": (_tags, _tag),
    "untag": (_tags, _untag),
    "priority": (clean_priority, _priority),
    "rename": (_text, _rename),
    "note": (_text, _add_note),
    "edit_note": (_note_and_text, _edit_note),
    "remove_note": (_text, _remove_note),
    "restore_note": (_text, _restore_note),
}


def _label(do: str, value: Any) -> str:
    """A change in a few words, for the line that offers to take it back."""
    if do in ("tag", "untag"):
        return f"{'added' if do == 'tag' else 'removed'} tag {', '.join(value)}"
    if do == "priority":
        return {1: "starred", 0: "set to normal", -1: "hidden"}.get(value, f"priority {value}")
    return {
        "rename": "renamed",
        "note": "added a note",
        "edit_note": "edited a note",
        "remove_note": "removed a note",
        "restore_note": "brought a note back",
    }[do]


# --- small pieces ---------------------------------------------------------------------------------


def _clip(text: str, length: int) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= length else line[: length - 1] + "…"


def _preview_file(entry: Entry) -> Path | None:
    """The preview in the folder on this computer. The other copy is not asked: that may be a slow network drive."""
    name = entry.record.get("preview")
    try:
        path = entry.folder / relative_name(name) if isinstance(name, str) else None
    except ValueError:
        return None
    return path if path is not None and path.is_file() else None


def _note(number: int, note: Any) -> dict[str, Any]:
    return {
        "n": number,
        "id": note.id,
        "when": f"{note.at:%Y-%m-%d %H:%M}",
        "by": note.by,
        "text": note.text,
        "edited": f"{note.edited:%Y-%m-%d %H:%M}" if note.edited else None,
        "sealed": note.id == SEALED_NOTE,
    }


def _history(events: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The journal in words, oldest first."""
    gone: set[Any] = set()
    told = []
    for event in events:
        line = _told(event)
        if "retract" in event:
            gone.add(event["retract"])
        elif "revise" in event and event["revise"] in gone:
            gone.discard(event["revise"])
            line["what"] = "brought a note back"
        told.append(line)
    return told


def _told(event: Mapping[str, Any]) -> dict[str, str]:
    """A journal event in words."""
    if "note" in event:
        what = "added a note: " + _clip(str(event["note"]), 80)
    elif "tag" in event:
        what = f"added tag {event['tag']}"
    elif "untag" in event:
        what = f"removed tag {event['untag']}"
    elif "priority" in event:
        what = {1: "starred", 0: "set to normal", -1: "hid"}.get(event["priority"], f"priority {event['priority']}")
    elif "name" in event:
        what = f"renamed to {event['name']}"
    elif "revise" in event:
        what = "edited a note: " + _clip(str(event.get("text", "")), 80)
    elif "retract" in event:
        what = "removed a note"
    else:
        what = "a change this version of datman does not know"
    at = str(event.get("at", ""))
    return {"when": at[:16].replace("T", " "), "by": str(event.get("by", "")), "host": str(event.get("host", "")), "what": what}


# --- HTTP -----------------------------------------------------------------------------------------


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let a second server take a port that is in use

    def __init__(self, app: App, port: int = 0) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.app = app
        self.closing = threading.Event()
        # The entries are read while the browser is still opening. A large store takes a while the first time.
        threading.Thread(target=app.index.refresh, kwargs={"force": True}, daemon=True, name="datman-gui-first-look").start()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):  # a browser that hangs up is no fault
            super().handle_error(request, client_address)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    @property
    def link(self) -> str:
        """The address that lets a browser in."""
        return f"{self.address}?key={self.app.key}"

    def shutdown(self) -> None:
        self.closing.set()
        super().shutdown()


def proof(key: str, port: int, nonce: str) -> str:
    """What only the holder of the key can answer to `nonce` on this port."""
    return hmac.new(key.encode(), f"{port}:{nonce}".encode(), "sha256").hexdigest()


def _finite(value: Any) -> Any:
    """The same value with every number that JSON has no form for (NaN, infinity) as text."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_finite(item) for item in value]
    return value


class _Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "datman"
    sys_version = ""
    server: Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the name the base class uses
        pass

    def do_GET(self) -> None:  # noqa: N802
        self._answer("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._answer("POST")

    def _answer(self, method: str) -> None:
        if (method != "POST" and self.headers.get("Content-Length", "0").strip() != "0") or "Transfer-Encoding" in self.headers:
            self.close_connection = True  # a body nobody reads would be taken for the next request
        try:
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            self._check_caller(method, url.path, query)
            route = _ROUTES.get((method, "/" + url.path.strip("/").split("/")[0] if not url.path.startswith("/api/") else url.path))
            if route is None:
                raise _Refused(HTTPStatus.NOT_FOUND, "there is nothing at this address")
            route(self, url.path, query)
        except ConnectionError:
            self.close_connection = True
        except _Refused as refusal:
            self._send_json({"error": str(refusal)}, refusal.status)
        except EntryNotFound as error:
            self._send_json({"error": str(error)}, HTTPStatus.NOT_FOUND)
        except (DatmanError, ValueError, TypeError, OSError) as error:
            self._send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except Exception as error:  # a fault of datman: the page shows it instead of waiting for nothing
            self._send_json({"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    # --- who is asking ------------------------------------------------------------------------

    def _check_caller(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        port = self.server.port
        if self.headers.get("Host", "") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise _Refused(HTTPStatus.FORBIDDEN, "datman answers under the address of this computer only")
        origin = self.headers.get("Origin")
        if origin is not None and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            raise _Refused(HTTPStatus.FORBIDDEN, "datman does not answer to other pages")
        if path.startswith("/static/") or (method, path) == ("GET", "/api/ping"):
            return  # the page's own code and style, and the proof of who serves here: nothing in them is private
        shown_key = self.headers.get("X-Datman-Key") or (query.get("key") or [""])[0]
        if not (shown_key and hmac.compare_digest(shown_key.encode(), self.server.app.key.encode())):
            raise _Refused(HTTPStatus.FORBIDDEN, "this page opens through `datman gui`: run it in a terminal")

    # --- sending ------------------------------------------------------------------------------

    def _send(self, body: bytes, kind: str, status: HTTPStatus = HTTPStatus.OK, headers: Mapping[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")  # the address of the page holds the key
        if status >= HTTPStatus.BAD_REQUEST:
            self.close_connection = True  # what was refused may have a body that was never read
            self.send_header("Connection", "close")
        for name, value in {"Cache-Control": "no-store", **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        # Plain ASCII and no NaN: whatever a record holds, the answer is JSON that a browser reads.
        try:
            body = json.dumps(value, separators=(",", ":"), default=str, allow_nan=False)
        except ValueError:
            body = json.dumps(_finite(value), separators=(",", ":"), default=str)
        self._send(body.encode("ascii"), "application/json; charset=utf-8", status)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= 4_000_000:
            raise _Refused(HTTPStatus.BAD_REQUEST, "this request carries nothing, or too much")
        try:
            value = json.loads(self.rfile.read(length))
        except ValueError:
            raise _Refused(HTTPStatus.BAD_REQUEST, "this request is not JSON") from None
        if not isinstance(value, dict):
            raise _Refused(HTTPStatus.BAD_REQUEST, "this request is not a JSON object")
        return value

    # --- the routes ---------------------------------------------------------------------------

    def _page(self, path: str, query: dict[str, list[str]]) -> None:
        app = self.server.app
        page = (STATIC / "index.html").read_text(encoding="utf-8").replace("@KEY@", app.key).replace("@VERSION@", __version__)
        self._send(page.encode(), _HTML, headers={"Content-Security-Policy": _PAGE_POLICY})

    def _static(self, path: str, query: dict[str, list[str]]) -> None:
        name = path[len("/static/") :]
        kind = _STATIC_FILES.get(name)
        if kind is None:
            raise _Refused(HTTPStatus.NOT_FOUND, "there is nothing at this address")
        self._send((STATIC / name).read_bytes(), kind, headers={"Cache-Control": "no-cache"})

    def _picture(self, path: str, query: dict[str, list[str]]) -> None:
        _kind, _slash, ident = path.strip("/").partition("/")
        body, kind = self.server.app.picture(ident, small=path.startswith("/thumb/"))
        # A preview never changes. As a document of its own (an SVG may hold scripts) it is given nothing to run.
        headers = {"Cache-Control": "private, max-age=31536000, immutable", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}
        if kind == "image/svg+xml":  # shown inside the page, but never opened as a page of its own: it may hold links
            headers["Content-Disposition"] = 'attachment; filename="preview.svg"'
        self._send(body, kind, headers=headers)

    def _ping(self, path: str, query: dict[str, list[str]]) -> None:
        """Who serves here: proof of holding the key, without showing it. Needs no key, so `datman gui` never sends one to a stranger."""
        asked = (query.get("nonce") or [""])[0][:200]
        self._send_json({"datman": __version__, "pid": os.getpid(), "proof": proof(self.server.app.key, self.server.port, asked)})

    def _state(self, path: str, query: dict[str, list[str]]) -> None:
        self._send_json(self.server.app.state())

    def _entries(self, path: str, query: dict[str, list[str]]) -> None:
        def one(name: str, default: str = "") -> str:
            return (query.get(name) or [default])[0]

        self._send_json(
            self.server.app.entries(
                text=one("q"),
                fuzzy=one("fuzzy") == "1",
                projects=query.get("project", []),
                tags=query.get("tag", []),
                since=one("since"),
                until=one("until"),
                show=one("show", "normal"),
                sort=one("sort", "priority"),
                offset=int(one("offset", "0")),
                limit=int(one("limit", str(PAGE_SIZE))),
                ids=one("ids") == "1",
            )
        )

    def _entry(self, path: str, query: dict[str, list[str]]) -> None:
        ident = (query.get("id") or [""])[0]
        app = self.server.app
        self._send_json(app.environment(ident) if path.endswith("/environment") else app.entry(ident))

    def _act(self, path: str, query: dict[str, list[str]]) -> None:
        body = self._body()
        ids = body.get("ids")
        if not isinstance(ids, list) or not all(isinstance(ident, str) for ident in ids):
            raise _Refused(HTTPStatus.BAD_REQUEST, "name the entries as a list of ids")
        self._send_json(self.server.app.act(ids, str(body.get("do")), body.get("value")))

    def _undo(self, path: str, query: dict[str, list[str]]) -> None:
        self._send_json(self.server.app.undo(str(self._body().get("token"))))

    def _reveal(self, path: str, query: dict[str, list[str]]) -> None:
        self._send_json(self.server.app.reveal(str(self._body().get("id"))))

    def _events(self, path: str, query: dict[str, list[str]]) -> None:
        """Tell the page whenever the entries changed, for as long as it listens."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        index = self.server.app.index
        told = None
        while not self.server.closing.is_set():
            version = index.refresh()
            message = b": still here\n\n" if version == told else f"data: {version}\n\n".encode()
            told = version
            self.wfile.write(message)  # raises once the page has gone
            self.wfile.flush()
            time.sleep(LOOK_EVERY)


_ROUTES: dict[tuple[str, str], Callable[[_Handler, str, dict[str, list[str]]], None]] = {
    ("GET", "/"): _Handler._page,
    ("GET", "/static"): _Handler._static,
    ("GET", "/preview"): _Handler._picture,
    ("GET", "/thumb"): _Handler._picture,
    ("GET", "/api/ping"): _Handler._ping,
    ("GET", "/api/state"): _Handler._state,
    ("GET", "/api/entries"): _Handler._entries,
    ("GET", "/api/entry"): _Handler._entry,
    ("GET", "/api/entry/environment"): _Handler._entry,
    ("GET", "/api/events"): _Handler._events,
    ("POST", "/api/act"): _Handler._act,
    ("POST", "/api/undo"): _Handler._undo,
    ("POST", "/api/reveal"): _Handler._reveal,
}
