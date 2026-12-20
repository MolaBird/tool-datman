"""Shared fixtures. Every test is kept away from the real configuration and data folders."""

from __future__ import annotations

from pathlib import Path

import pytest

import datman


@pytest.fixture(autouse=True)
def isolated_configuration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATMAN_CONFIG", str(tmp_path / "no-such-config.toml"))
    for name in ("DATMAN_LOCAL", "DATMAN_REMOTE", "DATMAN_AUTHOR", "DATMAN_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(datman, "_default", None, raising=False)
    monkeypatch.setattr(datman.config, "_hinted", set())
    monkeypatch.setattr(datman.environment, "_recorded", set())
    monkeypatch.setenv("DATMAN_CHECK_UPDATES", "0")  # no test looks at the real upstream unless it says so
    monkeypatch.setattr(datman.updates, "_reminded", False)
    monkeypatch.setattr(datman.updates, "latest_tag", lambda url: None)
    monkeypatch.setattr(datman.updates, "fetch_changelog", lambda url, tag: "")
    monkeypatch.setattr(datman.updates, "_check_in_background", lambda: None)


@pytest.fixture
def store(tmp_path: Path) -> "datman.Store":
    """A store with an initialised local and remote root in temporary folders."""
    return datman.Store(
        tmp_path / "local", tmp_path / "remote", author="Tester", host="testhost", project="proj"
    ).init()
