"""The GUI: `datman gui` serves a page for browsing and annotating the entries on this computer.

Nothing here is loaded by `import datman`: a project that saves data pays nothing for the GUI.
One GUI runs per computer and settings file. It notes its port and its key next to the settings
file, so starting it a second time opens the page of the one that is running.
"""

from __future__ import annotations

import contextlib
import json
import hmac
import os
import secrets
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .._store import Store
from ..config import config_path
from .server import App, Server, proof

DEFAULT_PORT = 8642
NOTE_FILE = "gui.json"


def note_path() -> Path:
    """Where a running GUI notes its port and key: next to the settings file."""
    return config_path().parent / NOTE_FILE


def read_note() -> dict[str, Any]:
    try:
        noted = json.loads(note_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return noted if isinstance(noted, dict) else {}


def running() -> str | None:
    """The address that opens the GUI already running on this computer, or None."""
    noted = read_note()
    port, key = noted.get("port"), noted.get("key")
    if not isinstance(port, int) or not isinstance(key, str) or not key:
        return None
    # Whoever listens there must prove to hold the key before the key is put into an address for it:
    # another program, or another user of this computer, may have taken the port.
    nonce = secrets.token_urlsafe(16)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # this computer is not reached through a proxy
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/ping?nonce={nonce}", timeout=2) as answer:
            told = json.loads(answer.read(100_000))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    shown = told.get("proof") if isinstance(told, dict) else None
    if isinstance(shown, str) and hmac.compare_digest(shown, proof(key, port, nonce)):
        return f"http://127.0.0.1:{port}/?key={key}"
    return None


def start(store: Store | None = None, port: int | None = None, fall_back: bool = True) -> Server:
    """A server ready to serve, with the key of last time.

    On `port` if one is given. Else on the port of last time (the usual one the first time), and
    if that is taken and `fall_back` allows it, on the usual one or any free one. OSError if taken.
    """
    noted = read_note()
    key = noted.get("key") if isinstance(noted.get("key"), str) and noted.get("key") else None
    last = noted.get("port") if isinstance(noted.get("port"), int) else DEFAULT_PORT
    wanted = [port] if port is not None else [last, DEFAULT_PORT, 0] if fall_back else [last]
    app = App(store, key=key)
    for candidate in dict.fromkeys(wanted):
        try:
            server = Server(app, candidate)
        except OSError:
            continue
        _write_note({"port": server.port, "key": app.key, "pid": os.getpid()})
        return server
    raise OSError(f"port {wanted[0]} of this computer is in use")


def _write_note(noted: dict[str, Any]) -> None:
    path = note_path()
    with contextlib.suppress(OSError):  # without the note the GUI still runs: a second start then opens a second one
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(noted, file)


def run(
    port: int | None = None,
    browser: bool = True,
    say: Callable[[str], None] = print,
    show: Callable[[str], Any] = webbrowser.open,
) -> int:
    """`datman gui`: open the page of the running GUI, or serve one until Ctrl+C."""
    try:
        server = start(port=port, fall_back=False)
    except OSError:
        # Somebody holds the port. Asking first whether a GUI runs would cost seconds when none does.
        noted = read_note()
        link = running() if port is None or port == noted.get("port") else None
        if link is not None:
            say(f"the datman GUI is already running: {link}")
            if browser:
                show(link)
            return 0
        if port is not None:
            raise
        server = start()
    say(f"datman GUI: {server.link}")
    say("It runs for as long as this terminal stays open. Ctrl+C stops it.")
    if browser:
        show(server.link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        say("")
    finally:
        server.closing.set()
        server.server_close()
    return 0
