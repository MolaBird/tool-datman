"""The package versions a project's data was made with: one append-only log per project.

`<root>/<project>/environment.jsonl` gets a line whenever the installed packages differ from what the
same computer recorded last, so the file grows with the changes of the environment, not with the
entries. Each line is `{"at", "host", "id", "python", "packages", "changed"}`; an entry names its
line by `source.environment` (the id), and can also be placed by its computer and time.
"""

from __future__ import annotations

import hashlib
import json
import platform
from collections.abc import Mapping
from datetime import datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from ._util import append_line, canonical_json, iso, now, parse_time, write_atomic

ENVIRONMENT_FILE = "environment.jsonl"

_snapshot: dict[str, Any] | None = None
_recorded: set[tuple[Path, str, str]] = set()  # (file, host, id) known to be in the log, per process


def snapshot() -> dict[str, Any]:
    """{"python": version, "packages": {name: version}} of the running interpreter; read once per process."""
    global _snapshot
    if _snapshot is None:
        packages: dict[str, str] = {}
        for distribution in metadata.distributions():
            name = distribution.metadata["Name"] if distribution.metadata else None
            if name:
                packages.setdefault(str(name).lower().replace("_", "-"), str(distribution.version))
        from . import __version__  # the code that is running: an editable install's metadata can lag behind it

        packages["datman"] = str(__version__)
        _snapshot = {"python": platform.python_version(), "packages": dict(sorted(packages.items()))}
    return _snapshot


def fingerprint(state: Mapping[str, Any] | None = None) -> str:
    """Short id of an environment: equal exactly when Python and every package version are equal."""
    state = snapshot() if state is None else state
    content = {"python": state.get("python"), "packages": state.get("packages")}
    return hashlib.sha256(canonical_json(content)).hexdigest()[:12]


def read_log(path: Path) -> list[dict[str, Any]]:
    """The lines of an environment log, oldest first; lines that do not parse are skipped."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return []
    found = []
    for line in data.split(b"\n"):  # each line is decoded on its own, as in a journal: a damaged one costs only itself
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("packages"), dict):
            found.append(item)
    return sorted(found, key=lambda item: str(item.get("at", "")))


def record(project_dir: Path, host: str) -> bool:
    """Make sure the log of a project holds the running environment as this computer's latest. True if a line was added."""
    path = Path(project_dir) / ENVIRONMENT_FILE
    state, ident = snapshot(), fingerprint()
    if (path, host, ident) in _recorded:
        return False
    mine = [item for item in read_log(path) if item.get("host") == host]
    added = not mine or mine[-1].get("id") != ident
    if added:
        before = mine[-1]["packages"] if mine else {}
        changed = {
            name: [before.get(name), state["packages"].get(name)]
            for name in sorted({*before, *state["packages"]})
            if before.get(name) != state["packages"].get(name)
        }
        line = {"at": iso(now()), "host": host, "id": ident, **state, "changed": changed if mine else {}}
        path.parent.mkdir(parents=True, exist_ok=True)
        append_line(path, json.dumps(line, ensure_ascii=False))
    _recorded.add((path, host, ident))
    return added


def reconcile(first_dir: Path, second_dir: Path) -> bool:
    """Give the logs of the same project in two roots the union of their lines. True if a file changed."""
    paths = [Path(first_dir) / ENVIRONMENT_FILE, Path(second_dir) / ENVIRONMENT_FILE]
    logs = [read_log(path) for path in paths]
    union: dict[bytes, dict[str, Any]] = {}
    for item in sorted(logs[0] + logs[1], key=lambda item: str(item.get("at", ""))):
        union.setdefault(canonical_json(item), item)
    changed = False
    for path, log in zip(paths, logs):
        if len({canonical_json(item) for item in log}) < len(union) and path.parent.is_dir():
            write_atomic(path, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in union.values()))
            changed = True
    return changed


def lookup(project_dir: Path, *, ident: str | None = None, host: str = "", at: datetime | None = None) -> dict[str, Any] | None:
    """The log line an entry belongs to: the one with its id; for an entry that names none, the latest of its computer up to its time.

    None when this copy of the log does not hold the line: a guess by time could name other versions.
    """
    log = read_log(Path(project_dir) / ENVIRONMENT_FILE)
    if ident:
        named = [item for item in log if item.get("id") == ident]
        return named[-1] if named else None
    if at is None:
        return None
    earlier = [item for item in log if item.get("host") == host and _before(item, at)]
    return earlier[-1] if earlier else None


def _before(item: Mapping[str, Any], moment: datetime) -> bool:
    try:
        return parse_time(item["at"]) <= moment
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False
