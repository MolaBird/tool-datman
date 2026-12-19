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


@pytest.fixture
def store(tmp_path: Path) -> "datman.Store":
    """A store with an initialised local and remote root in temporary folders."""
    return datman.Store(
        tmp_path / "local", tmp_path / "remote", author="Tester", host="testhost", project="proj"
    ).init()
