"""Per-computer configuration, project detection, and provenance of the running code."""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import tomllib
import warnings
from collections.abc import Callable
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, TypeVar

from ._util import write_atomic
from .errors import ConfigError, DatmanWarning

T = TypeVar("T")

PROJECT_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # project names, docs/DESIGN.md section 2
PROJECT_FILE = "datman.toml"  # optional file in a project folder: project = "name"
ENVIRONMENT = {
    "local": "DATMAN_LOCAL",
    "remote": "DATMAN_REMOTE",
    "author": "DATMAN_AUTHOR",
    "project": "DATMAN_PROJECT",
}
GIT_TIMEOUT = 2.0  # seconds allowed for each git call

_NAME_RULE = "use letters, digits, '.', '_' and '-', starting with a letter or digit"
_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/]*)@")


@dataclass(frozen=True)
class Config:
    """Settings of this computer. Everything is optional; unset values fall back as noted."""

    local: Path | None = None
    remote: Path | None = None
    author: str = ""  # falls back to the OS user name
    host: str = ""  # falls back to the machine name
    project: str | None = None  # explicit project; otherwise detected per call
    mirror: bool = True  # copy to the remote as soon as an entry is sealed


_KEYS = tuple(field.name for field in fields(Config))


# --- configuration file -------------------------------------------------------------------


def config_path() -> Path:
    """Where the configuration file lives: $DATMAN_CONFIG, else ~/.datman/config.toml."""
    explicit = os.environ.get("DATMAN_CONFIG", "").strip()
    return Path(explicit).expanduser() if explicit else Path.home() / ".datman" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    """Read the configuration file (absent: all defaults); DATMAN_LOCAL, _REMOTE, _AUTHOR and _PROJECT override it."""
    path = Path(path).expanduser() if path is not None else config_path()
    table = _read_toml(path)
    values = {key: _convert(key, table[key], str(path)) for key in _KEYS if key in table}
    for key, variable in ENVIRONMENT.items():
        if os.environ.get(variable, "").strip():
            values[key] = _convert(key, os.environ[variable], f"environment variable {variable}")
    return Config(**values)


def save_config(config: Config, path: Path | None = None) -> Path:
    """Write the configuration file, listing only the settings that are set; returns its path."""
    path = Path(path).expanduser() if path is not None else config_path()
    lines = ["# datman settings of this computer"]
    for key in _KEYS:
        value = getattr(config, key)
        if value is None or value == "":
            continue
        if key in ("local", "remote"):
            value = Path(value).as_posix()
        elif key == "project":
            value = _project_name(value, "project")
        lines.append(f"{key} = {_toml(value)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, "\n".join(lines) + "\n")
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot write {path}: {error}") from None
    return path


def _read_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file: an absent file is an empty table, an unusable one a ConfigError naming it."""
    try:
        text = path.read_text(encoding="utf-8-sig")  # Windows editors like to add a byte order mark
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        hint = ' (write Windows paths as "D:/data" or in single quotes)' if "\\" in text else ""
        raise ConfigError(f"{path} is not valid TOML: {error}{hint}") from None


def _convert(key: str, value: Any, origin: str) -> Any:
    """One setting in its final type; a ConfigError names where an unusable value came from."""
    if key == "mirror":
        if not isinstance(value, bool):
            raise ConfigError(f"{origin}: mirror must be true or false, got {value!r}")
        return value
    if not isinstance(value, str):
        raise ConfigError(f"{origin}: {key} must be text in quotes, got {value!r}")
    value = value.strip()
    if key in ("local", "remote"):
        return _folder(value, f"{origin}: {key}") if value else None
    if key == "project":
        return _project_name(value, f"{origin}: project") if value else None
    return value


def _folder(text: str, origin: str) -> Path:
    """A configured folder with `~` expanded."""
    if any(ord(character) < 32 for character in text):  # "D:\temp" in a TOML basic string holds a tab
        raise ConfigError(f'{origin} = {text!r} contains control characters: write it as "D:/temp" or in single quotes')
    try:
        return Path(text).expanduser()
    except RuntimeError as error:  # no home folder to expand "~" with
        raise ConfigError(f"{origin} = {text!r}: {error}") from None


def _project_name(name: Any, origin: str) -> str:
    """`name` if it is a valid project name; ConfigError otherwise."""
    if not isinstance(name, str) or not PROJECT_PATTERN.fullmatch(name):
        raise ConfigError(f"{origin} = {name!r} is not a valid project name: {_NAME_RULE}")
    return name


def _toml(value: bool | str) -> str:
    """A TOML literal: booleans lower-case, text as a basic string."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")  # TOML wants DEL escaped as well


# --- project detection --------------------------------------------------------------------


def detect_project(start: Path | None = None) -> tuple[str, Path] | None:
    """(name, folder) of the project around `start` (default: the current directory); None outside any project."""
    located = _locate(start)
    if located is None:
        return None
    folder, declared = located
    if declared is not None:
        return _project_name(declared, f"{folder / PROJECT_FILE}: project"), folder
    if PROJECT_PATTERN.fullmatch(folder.name):
        return folder.name, folder
    warnings.warn(
        f"the folder name {folder.name!r} of the repository at {folder} cannot serve as a project name ({_NAME_RULE}). "
        f'Choose one in a {PROJECT_FILE} there:  project = "my-project"',
        DatmanWarning,
        stacklevel=2,
    )
    return None


def _locate(start: Path | None) -> tuple[Path, Any] | None:
    """(folder, declared name) of the nearest folder upwards that has a datman.toml naming a project, or a .git."""
    for folder in _upwards(start):
        declared = _read_toml(folder / PROJECT_FILE).get("project")
        if declared is not None or (folder / ".git").exists():
            return folder, declared
    return None


def _upwards(start: Path | None) -> tuple[Path, ...]:
    """The folder of `start` (default: the current directory) followed by its parents, up to the filesystem root."""
    folder = (Path(start) if start is not None else Path.cwd()).resolve()
    if folder.is_file():
        folder = folder.parent
    return (folder, *folder.parents)


# --- provenance ---------------------------------------------------------------------------


def collect_source(start: Path | None = None) -> dict[str, Any]:
    """Provenance of the running code (repository, commit, script, versions); unknown values are None. Never raises."""
    repo, commit, dirty = _attempt(lambda: _git_state(start)) or (None, None, None)
    return {
        "repo": repo,
        "commit": commit,
        "dirty": dirty,
        "script": _attempt(lambda: _script(start)),
        "python": _attempt(platform.python_version),
        "datman": _attempt(_version),
        "platform": _attempt(lambda: f"{platform.system()}-{platform.release()}"),
    }


def _attempt(action: Callable[[], T]) -> T | None:
    """The result of `action`, or None if it fails in any way: provenance is best effort."""
    try:
        return action()
    except Exception:
        return None


def _git_state(start: Path | None) -> tuple[str | None, str | None, bool | None]:
    """(origin URL without credentials, commit, dirty) of the repository around `start`.

    `dirty` tells whether tracked files differ from the commit. Without a `.git` above `start`, git is not even started.
    """
    folder = next((folder for folder in _upwards(start) if (folder / ".git").exists()), None)
    commit = _git(folder, "rev-parse", "HEAD") if folder is not None else None
    if folder is None or commit is None:  # no repository, no commit yet, or no git
        return None, None, None
    url = _git(folder, "config", "--get", "remote.origin.url")
    changes = _git(folder, "status", "--porcelain", "--untracked-files=no")
    return (_without_credentials(url) if url else None), commit, (bool(changes) if changes is not None else None)


def _git(folder: Path, *arguments: str) -> str | None:
    """Output of one quick git command; None if git is missing, too slow, or reports failure."""
    try:
        done = subprocess.run(
            ["git", *arguments],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},  # look only: do not refresh the index on the side
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console flashing up under pythonw
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _without_credentials(url: str) -> str:
    """A remote URL without secrets: https drops `user:password@` and `token@`, other schemes keep only the user."""
    match = _USERINFO.match(url)
    if match is None:  # "git@host:path" and local paths carry no password
        return url
    scheme, userinfo = match.groups()
    user = "" if scheme.lower().startswith("http") else userinfo.split(":")[0]
    return scheme + (f"{user}@" if user else "") + url[match.end() :]


def _script(start: Path | None) -> str | None:
    """The running notebook or script: relative to the project folder when inside it, absolute otherwise."""
    running = _running_file()
    if running is None or running.name.startswith("<"):  # "<stdin>", "<string>": code that came from no file
        return None
    running = running.resolve()
    located = _attempt(lambda: _locate(start))
    if located is not None and running.is_relative_to(located[0]):
        return running.relative_to(located[0]).as_posix()
    return running.as_posix()


def _running_file() -> Path | None:
    """Best guess at the notebook or script that is running; None in a bare interactive session."""
    shell = _ipython()
    notebook = (getattr(shell, "user_ns", None) or {}).get("__vsc_ipynb_file__")  # set by VS Code for its notebooks
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not notebook and not main_file:
        # Jupyter names the notebook for its kernels, whose __main__ has no file. A script started
        # from a notebook inherits the variable but has a file of its own, which then wins.
        notebook = os.environ.get("JPY_SESSION_NAME")
    if notebook or main_file:
        return Path(str(notebook or main_file))
    argument = sys.argv[0] if sys.argv else ""
    if shell is None and argument and Path(argument).is_file():  # in a kernel this would be its launcher
        return Path(argument)
    return None


def _ipython() -> Any:
    """The running IPython shell, if any. IPython is looked up among the loaded modules, never imported."""
    get_ipython = getattr(sys.modules.get("IPython"), "get_ipython", None)
    return get_ipython() if callable(get_ipython) else None


def _version() -> str:
    from . import __version__  # read when called: the package may still be importing when this module loads

    return str(__version__)
