"""Looking for a newer datman upstream: at most once a day, in a process of its own, never in the way.

A release is a git tag `v<version>` on the upstream repository, described by a section of CHANGELOG.md.
The check asks the repository for its tags and reads its changelog, and keeps the answer in
`update-check.json` beside the configuration file. Using datman only ever reads that file.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from importlib import metadata
from pathlib import Path
from typing import Any

from ._util import write_atomic
from .config import config_path, load_config
from .errors import DatmanError

UPSTREAM = "https://github.com/MolaBird/tool-datman.git"
INTERVAL = 24 * 3600  # seconds between two looks at the upstream
TIMEOUT = 15.0  # seconds allowed for each request
SWITCH = "DATMAN_CHECK_UPDATES"  # environment variable: 0 turns the check off, 1 on, whatever the configuration says

_TAG = re.compile(r"refs/tags/(v?(\d+(?:\.\d+)*))$")
_SECTION = re.compile(r"^## +v?(\d+(?:\.\d+)*)\b.*$", re.MULTILINE)
_GITHUB = re.compile(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$")
_reminded = False


def installed() -> str:
    """The version of the datman that is running."""
    from . import __version__  # read when called: the package may still be importing when this module loads

    return str(__version__)


def parse(version: str) -> tuple[int, ...]:
    """'0.10.2' -> (0, 10, 2), so that versions compare as numbers."""
    return tuple(int(part) for part in re.findall(r"\d+", version))


def is_newer(version: str | None) -> bool:
    """True if `version` is a release after the installed one."""
    return bool(version) and parse(str(version)) > parse(installed())


def enabled() -> bool:
    """Whether datman may look for updates: the SWITCH variable, else `check_updates` of the configuration."""
    switch = os.environ.get(SWITCH, "").strip().lower()
    if switch:
        return switch not in ("0", "false", "no", "off")
    try:
        return load_config().check_updates
    except DatmanError:
        return False


# --- where datman came from ---------------------------------------------------------------


def direct_url() -> dict[str, Any] | None:
    """How pip installed datman (the direct_url.json of PEP 610), or None when that was not recorded."""
    try:
        text = metadata.distribution("datman").read_text("direct_url.json")
        origin = json.loads(text) if text else None
    except (metadata.PackageNotFoundError, ValueError):
        return None
    return origin if isinstance(origin, dict) else None


def origin_url() -> str:
    """The repository datman was installed from; the upstream when it came from a folder or nobody knows."""
    origin = direct_url() or {}
    return str(origin["url"]) if origin.get("url") and isinstance(origin.get("vcs_info"), dict) else UPSTREAM


# --- the changelog ------------------------------------------------------------------------


def local_changelog() -> str:
    """The changelog of the installed datman."""
    try:
        return (Path(__file__).parent / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError:
        return ""


def sections(changelog: str) -> list[tuple[str, str]]:
    """(version, text of its section) for every '## <version>' section, in file order."""
    heads = list(_SECTION.finditer(changelog))
    ends = [head.start() for head in heads[1:]] + [len(changelog)]
    return [(head[1], changelog[head.start() : end].strip()) for head, end in zip(heads, ends)]


def changes_since(changelog: str, version: str) -> str:
    """The sections of every release after `version`, newest first."""
    newer = [(parse(found), text) for found, text in sections(changelog) if parse(found) > parse(version)]
    return "\n\n".join(text for _version, text in sorted(newer, reverse=True))


# --- asking the upstream ------------------------------------------------------------------


def latest_tag(url: str) -> tuple[str, str] | None:
    """(version, tag) of the newest release tag of a repository; None if it has none or cannot be asked."""
    try:
        done = subprocess.run(
            ["git", "ls-remote", "--tags", "--refs", url],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},  # never stop to ask for a password
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    found = [match for line in done.stdout.splitlines() if (match := _TAG.search(line.strip()))]
    if done.returncode != 0 or not found:
        return None
    newest = max(found, key=lambda match: parse(match[2]))
    return newest[2], newest[1]


def fetch_changelog(url: str, tag: str) -> str:
    """CHANGELOG.md of a release on GitHub; '' for other hosts or when it cannot be fetched."""
    place = _GITHUB.search(url)
    if place is None:
        return ""
    address = f"https://raw.githubusercontent.com/{place[1]}/{place[2]}/{tag}/src/datman/CHANGELOG.md"
    try:
        with urllib.request.urlopen(address, timeout=TIMEOUT) as reply:  # noqa: S310 - an https address built above
            return reply.read(1 << 20).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def cache_path() -> Path:
    """Where the result of the last look is kept: `update-check.json` beside the configuration file."""
    return config_path().parent / "update-check.json"


def read_cache() -> dict[str, Any]:
    """The result of the last look; empty if there is none or it cannot be read."""
    try:
        found = json.loads(cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write_cache(found: dict[str, Any]) -> None:
    try:
        cache_path().parent.mkdir(parents=True, exist_ok=True)
        write_atomic(cache_path(), json.dumps(found, indent=2, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a check that cannot be remembered is simply made again


def refresh(url: str | None = None) -> dict[str, Any]:
    """Ask the upstream now and remember the answer: {"checked", "latest", "tag", "changes"}.

    When the upstream cannot be reached, what was known before is kept.
    """
    url = url or origin_url()
    found = {**read_cache(), "checked": time.time()}
    newest = latest_tag(url)
    if newest is not None:
        found["latest"], found["tag"] = newest
        found["changes"] = changes_since(fetch_changelog(url, newest[1]), installed()) if is_newer(newest[0]) else ""
    _write_cache(found)
    return found


# --- telling the user ---------------------------------------------------------------------


def notice() -> str | None:
    """One line about a newer release, from what the last check found; None when there is nothing to say."""
    latest = read_cache().get("latest")
    if not is_newer(latest):
        return None
    return (
        f"datman {latest} is available (this is {installed()}). "
        "Update: `datman update`. What changed: `datman changelog`."
    )


def remind() -> None:
    """Called when datman is first used in a process: show the notice, and start a check if one is due."""
    global _reminded
    if _reminded or not enabled():
        return
    _reminded = True
    message = notice()
    if message:
        print(message, file=sys.stderr)
    try:
        checked = float(read_cache().get("checked") or 0)
    except (TypeError, ValueError):  # a cache file somebody wrote something else into
        checked = 0.0
    if time.time() - checked >= INTERVAL:
        _write_cache({**read_cache(), "checked": time.time()})  # at once, so that a second process does not ask too
        _check_in_background()


def _check_in_background() -> None:
    """Run `refresh` in a process of its own: it outlives a short script and never makes one wait."""
    detached = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            [sys.executable, "-m", "datman.updates"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=detached,
            start_new_session=os.name != "nt",
            close_fds=True,
        )
    except OSError:
        pass


if __name__ == "__main__":
    refresh()
