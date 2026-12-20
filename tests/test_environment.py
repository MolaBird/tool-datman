"""The per-project log of package versions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import datman
from datman import environment
from datman.environment import ENVIRONMENT_FILE


def use(monkeypatch: pytest.MonkeyPatch, **packages: str) -> None:
    """Pretend these packages are installed, as a new process would see them."""
    monkeypatch.setattr(environment, "_snapshot", {"python": "3.12.10", "packages": dict(sorted(packages.items()))})
    monkeypatch.setattr(environment, "_recorded", set())


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_real_environment_lists_installed_packages() -> None:
    state = environment.snapshot()
    assert "pytest" in state["packages"] and state["python"].count(".") == 2
    assert len(environment.fingerprint()) == 12 and environment.fingerprint() == environment.fingerprint(state)


def test_datman_itself_is_listed_as_the_version_that_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    # An editable install keeps the version number it was installed with, whatever the code says by now.
    monkeypatch.setattr(environment, "_snapshot", None)
    monkeypatch.setattr(datman, "__version__", "9.8.7")
    assert environment.snapshot()["packages"]["datman"] == "9.8.7"


def test_the_log_grows_with_changes_not_with_entries(store: datman.Store, monkeypatch: pytest.MonkeyPatch) -> None:
    log = store.local / "proj" / ENVIRONMENT_FILE
    use(monkeypatch, numpy="2.1.0", tidy3d="2.7.3")
    first = [store.save(f"run {number}", {"a.txt": "x"}) for number in range(3)]
    assert len(lines(log)) == 1 and lines(log)[0]["changed"] == {}

    use(monkeypatch, numpy="2.1.0", tidy3d="2.7.3")  # another day, nothing upgraded
    store.save("run 3", {"a.txt": "x"})
    assert len(lines(log)) == 1

    use(monkeypatch, numpy="2.1.0", tidy3d="2.8.0", scipy="1.14.0")
    later = store.save("after the upgrade", {"a.txt": "x"})
    assert len(lines(log)) == 2
    assert lines(log)[1]["changed"] == {"scipy": [None, "1.14.0"], "tidy3d": ["2.7.3", "2.8.0"]}

    assert first[0].source["environment"] == lines(log)[0]["id"] != later.source["environment"]
    assert store.get(first[2].id).environment["packages"]["tidy3d"] == "2.7.3"
    assert store.get(later.id).environment["packages"] == {"numpy": "2.1.0", "scipy": "1.14.0", "tidy3d": "2.8.0"}
    assert store.verify() == {}


def test_the_log_reaches_the_remote_and_other_computers(store: datman.Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, numpy="2.1.0")
    entry = store.save("here", {"a.txt": "x"})
    remote_log = store.remote / "proj" / ENVIRONMENT_FILE
    assert lines(remote_log) == lines(store.local / "proj" / ENVIRONMENT_FILE)

    use(monkeypatch, numpy="1.26.4")
    other = datman.Store(tmp_path / "other", store.remote, author="B", host="otherhost", project="proj").init()
    other.sync()
    assert other.get(entry.id).environment["packages"] == {"numpy": "2.1.0"}  # a stub knows its versions
    theirs = other.save("there", {"a.txt": "x"})
    assert [line["host"] for line in lines(remote_log)] == ["testhost", "otherhost"]

    use(monkeypatch, numpy="2.1.0")
    store.sync()
    assert len(lines(store.local / "proj" / ENVIRONMENT_FILE)) == 2  # back on the first computer: nothing new to say
    assert store.get(theirs.id).environment["packages"] == {"numpy": "1.26.4"}
    assert str(store.sync()) == "sync: nothing to do"


def test_an_entry_without_an_id_is_placed_by_computer_and_time(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    rows = [
        {"at": "2026-01-10T09:00:00-07:00", "host": "a", "id": "one", "python": "3.12.1", "packages": {"x": "1"}},
        {"at": "2026-03-02T09:00:00-07:00", "host": "b", "id": "two", "python": "3.12.1", "packages": {"x": "5"}},
        {"at": "2026-03-05T09:00:00-07:00", "host": "a", "id": "three", "python": "3.12.1", "packages": {"x": "2"}},
    ]
    (project / ENVIRONMENT_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows) + "not json\n", encoding="utf-8")
    at = datman._util.parse_time
    assert environment.lookup(project, host="a", at=at("2026-03-04T12:00:00-07:00"))["id"] == "one"
    assert environment.lookup(project, host="a", at=at("2026-03-06T12:00:00-07:00"))["id"] == "three"
    assert environment.lookup(project, host="a", at=at("2026-01-01T00:00:00-07:00")) is None
    assert environment.lookup(project, ident="two", host="a", at=at("2026-03-06T12:00:00-07:00"))["id"] == "two"
    assert environment.lookup(tmp_path / "none", ident="two") is None


def test_a_named_line_this_copy_lacks_is_looked_for_elsewhere_and_never_guessed(
    store: datman.Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, numpy="2.1.0")
    entry = store.save("here", {"a.txt": "x"})

    other = datman.Store(tmp_path / "other", store.remote, author="B", host="testhost", project="proj").init()
    fetched = other.fetch(entry.id)  # brings the entry, not the log
    log = other.local / "proj" / ENVIRONMENT_FILE
    earlier = {"at": "2020-01-01T00:00:00+00:00", "host": "testhost", "id": "old", "python": "3.9.0", "packages": {"numpy": "1.19.0"}}
    log.write_text(json.dumps(earlier) + "\n", encoding="utf-8")  # an older line of a computer of the same name

    named = entry.source["environment"]
    assert environment.lookup(other.local / "proj", ident=named, host="testhost", at=entry.sealed) is None
    assert environment.lookup(other.local / "proj", host="testhost", at=entry.sealed)["id"] == "old"  # only without a name
    assert fetched.environment["packages"] == {"numpy": "2.1.0"}  # found in the log beside the other copy

    alone = datman.Store(other.local, None, author="B", host="testhost", project="proj")
    assert alone.get(entry.id).environment is None  # no other copy in reach: unknown, not the line of 2020


def test_a_damaged_line_costs_only_itself(store: datman.Store, monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, numpy="2.1.0")
    entry = store.save("before", {"a.txt": "x"})
    log = store.local / "proj" / ENVIRONMENT_FILE
    with log.open("ab") as file:
        file.write(b'{"at": "2026-01-01T00:00:00+00:00", "host": "caf\xe9", "packages": {}}\n')  # not UTF-8
        file.write('{"at": "2026-01-02T00:00:00+00:00", "host": "a\u2028b", "id": "x", "packages": {"p": "1"}}\n'.encode())

    assert [line.get("host") for line in environment.read_log(log)] == ["a\u2028b", "testhost"]
    assert store.get(entry.id).environment["packages"] == {"numpy": "2.1.0"}
    use(monkeypatch, numpy="2.2.0")
    assert store.save("after", {"a.txt": "x"}).environment["packages"] == {"numpy": "2.2.0"}
    assert str(store.sync()) in ("sync: nothing to do", "sync: pushed 0")  # and a sync goes through
    assert len(environment.read_log(store.remote / "proj" / ENVIRONMENT_FILE)) == 3


def test_saving_never_fails_over_the_environment(store: datman.Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> dict:
        raise RuntimeError("metadata unreadable")

    monkeypatch.setattr(environment, "snapshot", broken)
    entry = store.save("still saved", {"a.txt": "x"})
    assert entry.source["environment"] is None and entry.environment is None
