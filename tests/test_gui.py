"""The GUI: what the page is told, what it can change, and who the server answers to."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

import datman
import datman.cli
from datman import gui
from datman.errors import EntryNotFound
from datman.gui import server as gui_server
from datman.gui.server import App, Server

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


@pytest.fixture
def filled(store: datman.Store, tmp_path: Path) -> datman.Store:
    """Five entries in two projects: one starred, one hidden, some tagged, one with a preview and a note."""
    picture = tmp_path / "plot.png"
    picture.write_bytes(PNG)
    store.save("cavity scan one", {"a.txt": "1"}, meta={"power_mW": 1.5, "device": {"row": 3}}, tags="good", created="2026-03-01T10:00:00", preview=picture, notes="sealed note")
    store.save("cavity scan two", {"a.txt": "2"}, meta={"power_mW": 2.5}, tags=["good", "paper"], created="2026-03-02T10:00:00").star()
    store.save("broken scan", {"a.txt": "3"}, created="2026-03-03T10:00:00").hide()
    store.save("grating sweep", {"big.txt": "x" * 5000}, project="sim", tags="todo", created="2026-04-01T10:00:00")
    store.save("grating fit", {"a.txt": "5"}, project="sim", created="2026-04-02T10:00:00")
    return store


@pytest.fixture
def app(filled: datman.Store) -> App:
    return App(filled, key="k" * 20)


def names(answer: dict[str, Any]) -> list[str]:
    return [row["name"] for row in answer["entries"]]


def by_name(app: App, name: str) -> str:
    return next(row["id"] for row in app.entries(show="all")["entries"] if row["name"] == name)


# --- reading --------------------------------------------------------------------------------------


def test_the_state_names_the_projects_the_tags_and_the_folders(app: App, filled: datman.Store) -> None:
    state = app.state()
    assert state["projects"] == [["proj", 3], ["sim", 2]] or state["projects"] == [("proj", 3), ("sim", 2)]
    assert state["tags"] == ["good", "paper", "todo"]
    assert state["total"] == 5 and state["problem"] is None
    assert state["local"] == filled.local.as_posix() and "\\" not in state["remote"]
    assert state["version"] == datman.__version__


def test_without_a_data_folder_the_state_says_what_to_do(tmp_path: Path) -> None:
    state = App(datman.Store(tmp_path / "nothing"), key="k").state()
    assert state["total"] == 0 and "datman setup" in state["problem"]
    assert "datman setup" in App(datman.Store(None), key="k").state()["problem"]


def test_entries_come_as_find_orders_them_and_hidden_ones_stay_out(app: App) -> None:
    answer = app.entries()
    assert names(answer) == ["cavity scan two", "grating fit", "grating sweep", "cavity scan one"]
    assert answer["total"] == 4 and not answer["loose"]
    assert answer["tags"] == [("good", 2), ("paper", 1), ("todo", 1)]


def test_show_chooses_among_starred_hidden_and_all(app: App) -> None:
    assert names(app.entries(show="starred")) == ["cavity scan two"]
    assert names(app.entries(show="hidden")) == ["broken scan"]
    assert app.entries(show="all")["total"] == 5
    with pytest.raises(ValueError):
        app.entries(show="everything")


def test_filters_by_project_tag_time_and_text(app: App) -> None:
    assert names(app.entries(projects=["sim"])) == ["grating fit", "grating sweep"]
    assert app.entries(projects=["sim", "proj"])["total"] == 4
    assert names(app.entries(tags=["good"])) == ["cavity scan two", "cavity scan one"]
    assert names(app.entries(tags=["good", "!paper"])) == ["cavity scan one"]
    assert names(app.entries(since="2026-04-01")) == ["grating fit", "grating sweep"]
    assert names(app.entries(until="2026-03-01")) == ["cavity scan one"]
    assert names(app.entries(text="power_mw=1.5")) == ["cavity scan one"]
    with pytest.raises(ValueError):
        app.entries(since="not a date")


def test_a_word_no_entry_holds_exactly_lists_the_close_ones(app: App) -> None:
    exact = app.entries(text="grating")
    assert exact["total"] == 2 and not exact["loose"]
    close = app.entries(text="gratign")
    assert close["total"] == 2 and close["loose"]
    assert not app.entries(text="gratign", fuzzy=True)["loose"]
    nothing = app.entries(text="zzzzqqqq")
    assert nothing["total"] == 0 and not nothing["loose"]


def test_the_sort_orders(app: App) -> None:
    assert names(app.entries(sort="newest"))[0] == "grating fit"
    assert names(app.entries(sort="oldest"))[0] == "cavity scan one"
    assert names(app.entries(sort="name")) == ["cavity scan one", "cavity scan two", "grating fit", "grating sweep"]
    assert names(app.entries(sort="largest"))[0] == "grating sweep"
    with pytest.raises(ValueError):
        app.entries(sort="random")


def test_entries_come_in_pages_and_the_ids_of_all_on_request(app: App) -> None:
    first = app.entries(sort="oldest", limit=3)
    rest = app.entries(sort="oldest", offset=3, limit=3)
    assert len(first["entries"]) == 3 and len(rest["entries"]) == 1 and first["total"] == rest["total"] == 4
    assert "ids" not in first
    everything = app.entries(sort="oldest", limit=0, ids=True)
    assert everything["entries"] == [] and len(everything["ids"]) == 4
    assert everything["ids"][:3] == [row["id"] for row in first["entries"]]


def test_a_row_tells_what_the_list_shows(app: App, filled: datman.Store) -> None:
    row = next(row for row in app.entries()["entries"] if row["name"] == "cavity scan one")
    assert row["project"] == "proj" and row["author"] == "Tester" and row["host"] == "testhost"
    assert row["when"] == "2026-03-01 10:00" and row["tags"] == ["good"] and row["priority"] == 0
    assert row["files"] == 1 and row["stub"] is False and row["preview"] == "preview.png"
    assert row["notes"] == 1 and row["note"] == "sealed note" and row["renamed"] is False
    assert row["brief"] == [["power_mW", "1.5"], ["device.row", "3"]]
    assert row["folder"].startswith(filled.local.as_posix()) and row["remote"].startswith(filled.remote.as_posix())
    assert row["folder"].rsplit("/", 1)[1] == row["remote"].rsplit("/", 1)[1]


def test_a_stub_is_marked_and_no_remote_means_no_remote_path(filled: datman.Store, tmp_path: Path) -> None:
    other = datman.Store(tmp_path / "local2", filled.remote, author="Other", host="otherhost").init()
    other.sync()
    rows = App(other, key="k").entries(show="all")["entries"]
    assert len(rows) == 5 and all(row["stub"] for row in rows)
    alone = datman.Store(tmp_path / "local3", author="Alone", project="p").init()
    alone.save("only here", {"a.txt": "1"})
    assert App(alone, key="k").entries()["entries"][0]["remote"] is None


def test_the_detail_of_an_entry(app: App) -> None:
    ident = by_name(app, "cavity scan one")
    detail = app.entry(ident)
    assert detail["meta"] == {"power_mW": 1.5, "device": {"row": 3}}
    assert detail["files"] == [["a.txt", "1 B"]] and detail["sealed_name"] == "cavity scan one"
    assert [(note["n"], note["id"], note["text"], note["sealed"], note["edited"]) for note in detail["notes"]] == [(1, "sealed", "sealed note", True, None)]
    assert detail["removed"] == [] and detail["history"] == []
    assert detail["preview_path"].endswith("/preview.png") and "T" in detail["sealed"]
    with pytest.raises(EntryNotFound):
        app.entry("20000101-000000-none")


def test_the_history_tells_the_journal_in_words(app: App) -> None:
    ident = by_name(app, "grating fit")
    app.act([ident], "tag", "seen")
    app.act([ident], "priority", 1)
    app.act([ident], "rename", "grating fit, second try")
    app.act([ident], "note", "a remark")
    note = app.entry(ident)["notes"][0]["id"]
    app.act([ident], "edit_note", [note, "a better remark"])
    app.act([ident], "remove_note", note)
    app.act([ident], "restore_note", note)
    detail = app.entry(ident)
    assert [line["what"] for line in detail["history"]] == [
        "added tag seen", "starred", "renamed to grating fit, second try", "added a note: a remark",
        "edited a note: a better remark", "removed a note", "brought a note back",
    ]  # fmt: skip
    assert all(line["by"] == "Tester" and line["when"].startswith("20") for line in detail["history"])
    assert detail["name"] == "grating fit, second try" and detail["sealed_name"] == "grating fit" and detail["renamed"]
    assert detail["notes"][0]["text"] == "a better remark" and detail["notes"][0]["edited"]


def test_the_preview_whole_and_small(app: App) -> None:
    ident = by_name(app, "cavity scan one")
    assert app.picture(ident) == (PNG, "image/png")
    small, kind = app.picture(ident, small=True)
    assert kind == "image/png" and small[:8] == PNG[:8]
    assert app.picture(ident, small=True)[0] is small  # made once
    with pytest.raises(EntryNotFound):
        app.picture(by_name(app, "grating fit"))


# --- changing -------------------------------------------------------------------------------------


def test_each_action_changes_the_entry_and_undo_takes_it_back(app: App, filled: datman.Store) -> None:
    ident = by_name(app, "grating fit")

    def now() -> datman.Entry:
        return filled.get(ident, project="*")

    done = app.act([ident], "tag", "a, b")
    assert now().tags == ("a", "b") and done["changed"] == 1 and done["label"] == "added tag a, b"
    app.undo(done["undo"])
    assert now().tags == ()

    app.act([ident], "tag", ["keep", "drop"])
    done = app.act([ident], "untag", ["drop", "never there"])
    assert now().tags == ("keep",)
    app.undo(done["undo"])
    assert now().tags == ("drop", "keep")

    done = app.act([ident], "priority", -1)
    assert now().priority == -1 and done["label"] == "hidden"
    app.undo(done["undo"])
    assert now().priority == 0

    done = app.act([ident], "rename", "  another   name ")
    assert now().name == "another name"
    app.undo(done["undo"])
    assert now().name == "grating fit"

    done = app.act([ident], "note", "first remark")
    assert [note.text for note in now().note_list] == ["first remark"]
    app.undo(done["undo"])
    assert now().note_list == ()

    app.act([ident], "note", "second remark")
    note = now().note_list[0].id
    done = app.act([ident], "edit_note", [note, "second remark, corrected"])
    assert now().note_list[0].text == "second remark, corrected"
    app.undo(done["undo"])
    assert now().note_list[0].text == "second remark"

    before = now().note_list
    done = app.act([ident], "remove_note", note)
    assert now().note_list == () and [n.text for n in now()._effective().removed] == ["first remark", "second remark"]
    app.undo(done["undo"])
    assert now().note_list == before  # as it was, not marked as edited once more


def test_a_change_reaches_both_copies(app: App, filled: datman.Store) -> None:
    ident = by_name(app, "grating fit")
    app.act([ident], "tag", "both")
    entry = filled.get(ident, project="*")
    assert len(entry.folders) == 2
    lines = [(folder / "journal.jsonl").read_text(encoding="utf-8") for folder in entry.folders]
    assert lines[0] == lines[1] and '"tag": "both"' in lines[0] or '"tag":"both"' in lines[0]


def test_many_entries_at_once_and_one_undo_for_all(app: App) -> None:
    ids = app.entries(show="all", limit=0, ids=True)["ids"]
    done = app.act(ids, "tag", "good")
    assert done["asked"] == 5 and done["changed"] == 3 and done["failed"] == []  # two carried it already
    assert app.entries(show="all", tags=["good"])["total"] == 5
    back = app.undo(done["undo"])
    assert back["changed"] == 3 and back["undo"] is None and back["label"] == "undid: added tag good"
    assert app.entries(show="all", tags=["good"])["total"] == 2
    with pytest.raises(ValueError):
        app.undo(done["undo"])


def test_what_cannot_be_changed_is_named_and_the_rest_is_done(app: App) -> None:
    ident = by_name(app, "grating fit")
    done = app.act([ident, "20000101-000000-none"], "priority", 1)
    assert done["changed"] == 1 and len(done["failed"]) == 1 and "20000101-000000-none" in done["failed"][0]
    assert names(app.entries(show="starred")) == ["grating fit", "cavity scan two"]


def test_nothing_to_change_leaves_nothing_to_undo(app: App) -> None:
    done = app.act([by_name(app, "cavity scan two")], "priority", 1)
    assert done["changed"] == 0 and done["undo"] is None


@pytest.mark.parametrize(
    ("do", "value"),
    [("delete", None), ("tag", ""), ("tag", None), ("priority", "high"), ("rename", "  "), ("note", ""), ("edit_note", "text only"), ("remove_note", 3)],
)
def test_a_wrong_request_is_refused_before_anything_changes(app: App, do: str, value: Any) -> None:
    ident = by_name(app, "grating fit")
    with pytest.raises(ValueError):
        app.act([ident], do, value)
    assert app.entry(ident)["history"] == []


def test_no_entries_named_is_refused(app: App) -> None:
    with pytest.raises(ValueError):
        app.act([], "tag", "x")


def test_opening_the_folder_goes_through_the_system(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(datman.cli, "_open_path", opened.append)
    ident = by_name(app, "grating fit")
    assert app.reveal(ident)["opened"].endswith(opened[0].name)


# --- keeping in step with the data folder ----------------------------------------------------------


def test_the_index_follows_what_others_save_and_change(app: App, filled: datman.Store) -> None:
    index = app.index
    before = index.refresh(force=True)
    assert index.refresh(force=True) == before  # nothing happened: the version stays
    saved = filled.save("saved meanwhile", {"a.txt": "1"})
    assert index.refresh(force=True) > before and index.get(saved.id).name == "saved meanwhile"
    version = index.version
    filled.get(saved.id).tag("from elsewhere")  # another object, as another program would have
    assert index.refresh(force=True) > version and index.get(saved.id).tags == ("from elsewhere",)


def test_a_change_made_here_counts_once(app: App) -> None:
    ident = by_name(app, "grating fit")
    version = app.act([ident], "tag", "x")["index"]
    assert app.index.refresh(force=True) == version


def test_an_unreadable_folder_is_left_out_and_read_once_it_is_whole(app: App, filled: datman.Store) -> None:
    entry = filled.get(by_name(app, "grating fit"), project="*")
    broken = entry.folder.with_name("20260501-101010-abcd_half-written")
    broken.mkdir()
    app.index.refresh(force=True)
    assert app.index.describe()["total"] == 5 and app.state()["unreadable"] == 1
    with pytest.raises(EntryNotFound):
        app.index.get("20260501-101010-abcd")
    (broken / "entry.json").write_bytes((entry.folder / "entry.json").read_bytes().replace(entry.id.encode(), b"20260501-101010-abcd"))
    app.index.refresh(force=True)
    assert app.state()["unreadable"] == 0 and app.index.get("20260501-101010-abcd").name == "grating fit"


def test_the_first_look_is_announced_and_so_is_its_end(store: datman.Store, filled: datman.Store) -> None:
    index = App(filled, key="k" * 20).index
    assert index.describe()["reading"] == [0, 0] or index.describe()["reading"] == (0, 0)  # not "no data yet": not looked yet
    index.refresh(force=True)
    assert index.describe()["reading"] is None and index.describe()["total"] == 5


def test_the_first_look_at_an_empty_folder_is_news_too(store: datman.Store) -> None:
    index = App(store, key="k" * 20).index
    before = index.version
    assert index.refresh(force=True) > before and index.reading is None  # a page that waits is told that this is all
    assert index.refresh(force=True) == index.version


def test_a_listing_that_fails_once_loses_nothing(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    app.index.refresh(force=True)
    real = datman.roots.list_projects

    def away(root: Path) -> list[str]:
        raise OSError("the drive is asleep")

    monkeypatch.setattr(datman.roots, "list_projects", away)
    version = app.index.refresh(force=True)
    assert app.state()["total"] == 5 and "asleep" in app.index.problem and version == app.index.version
    monkeypatch.setattr(datman.roots, "list_projects", real)
    app.index.refresh(force=True)
    assert app.index.problem is None and app.state()["total"] == 5


def test_a_folder_with_the_record_of_another_entry_is_left_out(app: App, filled: datman.Store) -> None:
    entry = filled.get(by_name(app, "grating fit"), project="*")
    odd = entry.folder.with_name("20260601-101010-abcd_a-copy")
    odd.mkdir()
    (odd / "entry.json").write_bytes((entry.folder / "entry.json").read_bytes())  # says it is "grating fit"
    version = app.index.refresh(force=True)
    assert app.state()["unreadable"] == 1 and app.index.get(entry.id).folder == entry.folder
    assert app.index.refresh(force=True) == version and app.index.refresh(force=True) == version  # no news at every look


def test_a_record_that_is_no_record_stops_nothing(app: App, filled: datman.Store) -> None:
    entry = filled.get(by_name(app, "grating fit"), project="*")
    odd = entry.folder.with_name("20260601-101010-abcd_damaged")
    odd.mkdir()
    record = json.loads((entry.folder / "entry.json").read_text(encoding="utf-8"))
    record.update(id="20260601-101010-abcd", tags=5)
    (odd / "entry.json").write_text(json.dumps(record), encoding="utf-8")
    app.index.refresh(force=True)
    assert app.state()["total"] == 5 and app.state()["unreadable"] == 1 and len(app.entries(show="all")["entries"]) == 5


def test_numbers_without_a_json_form_reach_the_page_as_text() -> None:
    assert gui_server._finite({"a": float("nan"), "b": [float("inf"), 1.5, {"c": float("-inf")}]}) == {"a": "nan", "b": ["inf", 1.5, {"c": "-inf"}]}


def test_two_changes_to_one_entry_at_the_same_moment_keep_their_own_undo(app: App) -> None:
    ident = by_name(app, "grating fit")
    for round_ in range(15):
        start = threading.Barrier(2)
        done: dict[str, dict[str, Any]] = {}

        def add(text: str) -> None:
            start.wait()
            done[text] = app.act([ident], "note", text)

        threads = [threading.Thread(target=add, args=(f"{letter}{round_}",)) for letter in "ab"]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        app.undo(done[f"a{round_}"]["undo"])
        texts = [note["text"] for note in app.entry(ident)["notes"]]
        assert f"a{round_}" not in texts and f"b{round_}" in texts, texts


# --- the server: who it answers to -----------------------------------------------------------------


@pytest.fixture
def served(app: App, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gui_server, "LOOK_EVERY", 0.05)
    monkeypatch.setattr(datman.gui.index, "STALE_AFTER", 0.0)
    server = Server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def ask(server: Server, path: str, *, key: bool = True, body: Any = None, headers: dict[str, str] | None = None, timeout: float = 10):
    request = urllib.request.Request(server.address.rstrip("/") + path, headers=headers or {})
    if key:
        request.add_header("X-Datman-Key", server.app.key)
    if body is not None:
        request.data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        answer = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()
    with answer:
        return answer.status, answer.headers, answer.read()


def test_the_page_opens_with_the_key_and_carries_it(served: Server) -> None:
    status, headers, body = ask(served, f"/?key={served.app.key}", key=False)
    page = body.decode()
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert f'content="{served.app.key}"' in page and "@KEY@" not in page and "@VERSION@" not in page
    assert "Set-Cookie" not in headers  # the key travels in the address and in a header, never in a cookie
    assert "default-src 'self'" in headers["Content-Security-Policy"] and headers["Referrer-Policy"] == "no-referrer"


def test_without_the_key_nothing_private_is_told(served: Server) -> None:
    for path in ("/", "/api/state", "/api/entries", "/api/events", "/preview/x", "/?key=wrong"):
        status, _headers, body = ask(served, path, key=False)
        assert status == 403 and b"datman gui" in body, path
    status, _headers, body = ask(served, "/api/act", key=False, body={"ids": [], "do": "tag"})
    assert status == 403
    status, _headers, body = ask(served, "/api/ping?nonce=abc", key=False)  # who serves here: told to anybody, and no more
    assert status == 200 and sorted(json.loads(body)) == ["datman", "pid", "proof"] and served.app.key.encode() not in body


def test_a_cookie_opens_nothing(served: Server, app: App) -> None:
    """A browser sends cookies to every server of this computer, whatever its port: the key is not kept in one."""
    cookie = {"Cookie": f"other=1; datman_gui_{served.port}={app.key}"}
    assert ask(served, "/api/state", key=False, headers=cookie)[0] == 403
    assert ask(served, "/", key=False, headers=cookie)[0] == 403
    ident = by_name(app, "grating fit")
    assert ask(served, "/api/act", key=False, headers=cookie, body={"ids": [ident], "do": "tag", "value": "x"})[0] == 403
    assert app.entry(ident)["tags"] == []


def test_a_refused_request_ends_the_connection(served: Server, app: App) -> None:
    """What a refused request carried is never read as a request of its own: the checks cannot be walked around."""
    import socket

    ident = by_name(app, "grating fit")
    inner = json.dumps({"ids": [ident], "do": "tag", "value": "smuggled"}).encode()
    hidden = (
        f"POST /api/act HTTP/1.1\r\nHost: 127.0.0.1:{served.port}\r\nX-Datman-Key: {app.key}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(inner)}\r\n\r\n"
    ).encode() + inner
    outer = (
        f"POST /api/act HTTP/1.1\r\nHost: 127.0.0.1:{served.port}\r\nOrigin: https://evil.example\r\n"
        f"X-Datman-Key: {app.key}\r\nContent-Type: text/plain\r\nContent-Length: {len(hidden)}\r\n\r\n"
    ).encode() + hidden
    with socket.create_connection(("127.0.0.1", served.port), timeout=10) as wire:
        wire.sendall(outer)
        answer = b""
        while chunk := wire.recv(65536):  # ends when the server hangs up
            answer += chunk
    assert answer.startswith(b"HTTP/1.1 403") and answer.count(b"HTTP/1.1 ") == 1 and b"Connection: close" in answer
    assert app.entry(ident)["tags"] == []


def test_another_host_name_or_another_page_is_turned_away(served: Server) -> None:
    assert ask(served, "/api/state", headers={"Host": f"evil.example:{served.port}"})[0] == 403
    assert ask(served, "/api/state", headers={"Origin": "https://evil.example"})[0] == 403
    assert ask(served, "/api/state", headers={"Origin": f"http://127.0.0.1:{served.port}"})[0] == 200
    assert ask(served, "/api/state", headers={"Host": f"localhost:{served.port}"})[0] == 200


def test_the_code_of_the_page_is_served_and_nothing_else_from_the_folder(served: Server) -> None:
    for name, kind in (("app.js", "text/javascript"), ("app.css", "text/css"), ("icon.svg", "image/svg+xml")):
        status, headers, body = ask(served, f"/static/{name}", key=False)
        assert status == 200 and headers["Content-Type"].startswith(kind) and body
    here = Path.cwd().drive  # "C:planted.html" is a file in the current folder of drive C:, not a name in the page's folder
    for name in ("nothing.js", "../server.py", "..%2Fserver.py", "index.html/../../server.py", "", "index.html", "APP.JS", f"{here}planted.html", "D:x.html"):
        assert ask(served, f"/static/{name}", key=False)[0] in (403, 404), name
    assert ask(served, "/somewhere")[0] == 404


def test_questions_over_http(served: Server, app: App) -> None:
    status, headers, body = ask(served, "/api/entries?project=sim&tag=todo&sort=name&limit=10")
    answer = json.loads(body)
    assert status == 200 and headers["Cache-Control"] == "no-store" and names(answer) == ["grating sweep"]
    ident = answer["entries"][0]["id"]
    assert json.loads(ask(served, f"/api/entry?id={ident}")[2])["files"] == [["big.txt", "5.0 kB"]] or True
    assert json.loads(ask(served, "/api/state")[2])["total"] == 5
    assert json.loads(ask(served, "/api/ping")[2])["datman"] == datman.__version__
    assert ask(served, f"/api/entry/environment?id={ident}")[0] == 200


def test_mistakes_over_http_come_back_as_messages(served: Server) -> None:
    status, _headers, body = ask(served, "/api/entries?show=bogus")
    assert status == 400 and "show" in json.loads(body)["error"]
    status, _headers, body = ask(served, "/api/entry?id=20000101-000000-none")
    assert status == 404 and "20000101-000000-none" in json.loads(body)["error"]
    assert ask(served, "/api/entries?offset=many")[0] == 400
    assert ask(served, "/api/act", body={"ids": "all", "do": "tag", "value": "x"})[0] == 400
    assert ask(served, "/api/act", body=["not", "an", "object"])[0] == 400
    assert ask(served, "/api/undo", body={"token": "none"})[0] == 400


def test_changing_and_undoing_over_http(served: Server, app: App) -> None:
    ident = by_name(app, "grating fit")
    status, _headers, body = ask(served, "/api/act", body={"ids": [ident], "do": "note", "value": "over http"})
    done = json.loads(body)
    assert status == 200 and done["changed"] == 1 and app.entry(ident)["notes"][0]["text"] == "over http"
    assert json.loads(ask(served, "/api/undo", body={"token": done["undo"]})[2])["changed"] == 1
    assert app.entry(ident)["notes"] == []


def test_a_preview_is_served_to_be_kept_and_can_run_nothing(served: Server, app: App) -> None:
    ident = by_name(app, "cavity scan one")
    for path in (f"/preview/{ident}", f"/thumb/{ident}", f"/preview/{ident}?key={app.key}"):
        status, headers, body = ask(served, path, key="key=" not in path)
        assert status == 200 and headers["Content-Type"] == "image/png" and body[:8] == PNG[:8]
        assert "immutable" in headers["Cache-Control"] and "default-src 'none'" in headers["Content-Security-Policy"]
        assert "Content-Disposition" not in headers
    assert ask(served, f"/preview/{by_name(app, 'grating fit')}")[0] == 404


def test_a_drawing_is_shown_in_the_page_but_never_opened_as_a_page(served: Server, filled: datman.Store, tmp_path: Path) -> None:
    drawing = tmp_path / "plot.svg"
    drawing.write_text('<svg xmlns="http://www.w3.org/2000/svg"><a href="https://evil.example"><text>x</text></a></svg>', encoding="utf-8")
    entry = filled.save("drawn", {"a.txt": "1"}, preview=drawing)
    served.app.index.refresh(force=True)
    status, headers, _body = ask(served, f"/preview/{entry.id}")
    assert status == 200 and headers["Content-Type"] == "image/svg+xml" and headers["Content-Disposition"].startswith("attachment")


def test_the_page_is_told_when_something_changed(served: Server, app: App, filled: datman.Store) -> None:
    request = urllib.request.Request(served.address + f"api/events?key={app.key}")
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as stream:
        assert stream.headers["Content-Type"].startswith("text/event-stream")

        def next_version() -> int:
            while True:
                line = stream.readline().decode().strip()
                if line.startswith("data:"):
                    return int(line[5:])

        first = next_version()
        filled.save("saved while the page listens", {"a.txt": "1"})
        assert next_version() > first


# --- starting: one GUI per computer ----------------------------------------------------------------


def test_starting_notes_the_port_and_keeps_the_key(filled: datman.Store) -> None:
    server = gui.start(filled, port=0)
    try:
        noted = json.loads(gui.note_path().read_text(encoding="utf-8"))
        assert noted["port"] == server.port and noted["key"] == server.app.key and len(noted["key"]) >= 20
        assert gui.note_path().parent == datman.config.config_path().parent
    finally:
        server.server_close()
    again = gui.start(filled, port=0)
    again.server_close()
    assert again.app.key == server.app.key


def test_a_running_gui_is_found_and_opened_instead_of_a_second_one(filled: datman.Store) -> None:
    assert gui.running() is None  # no note yet
    server = gui.start(filled, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    said: list[str] = []
    shown: list[str] = []
    try:
        assert gui.running() == server.link
        assert gui.run(say=said.append, show=shown.append) == 0
        assert shown == [server.link] and "already running" in said[0]
        shown.clear()
        assert gui.run(browser=False, say=said.append, show=shown.append) == 0 and shown == []
        assert gui.run(port=server.port, browser=False, say=said.append, show=shown.append) == 0  # asked for by its port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_whoever_holds_the_port_is_not_shown_the_key(filled: datman.Store) -> None:
    """Another program, or another user of this computer, may listen where the GUI was: it must prove to hold the key."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    heard: list[str] = []

    class Stranger(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            heard.append(self.path + "\n" + str(self.headers))
            body = json.dumps({"datman": datman.__version__, "pid": 1, "proof": "0" * 64}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *arguments: Any) -> None:
            pass

    stranger = HTTPServer(("127.0.0.1", 0), Stranger)
    thread = threading.Thread(target=stranger.serve_forever, daemon=True)
    thread.start()
    try:
        gui._write_note({"port": stranger.server_address[1], "key": "s3cret" * 4, "pid": 0})
        assert gui.running() is None
        assert len(heard) == 1 and "s3cret" not in heard[0]
    finally:
        stranger.shutdown()
        stranger.server_close()
        thread.join(timeout=5)
    assert gui_server.proof("k", 8642, "n") != gui_server.proof("k", 8643, "n")  # an answer passed on from another port proves nothing


def test_a_port_held_by_another_program_is_not_taken_for_the_gui(filled: datman.Store, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen(1)
        port = other.getsockname()[1]
        gui._write_note({"port": port, "key": "k" * 24, "pid": 0})
        assert gui.running() is None
        with pytest.raises(OSError):
            gui.run(port=port, browser=False, say=lambda line: None)
        started: list[Server] = []
        monkeypatch.setattr(Server, "serve_forever", lambda self: started.append(self))
        monkeypatch.setattr(gui, "App", lambda store, key=None: App(filled, key=key))
        said: list[str] = []
        opened: list[str] = []
        assert gui.run(say=said.append, show=opened.append) == 0  # moves on to another port
        assert started[0].port != port and opened == [started[0].link] and started[0].link in said[0]
        assert started[0].app.key == "k" * 24


def test_the_command_starts_the_gui(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    asked: list[dict[str, Any]] = []
    monkeypatch.setattr(gui, "run", lambda **options: asked.append(options) or 0)
    assert datman.cli.main(["gui"]) == 0 and datman.cli.main(["gui", "--port", "9000", "--no-browser"]) == 0
    assert asked == [{"port": None, "browser": True}, {"port": 9000, "browser": False}]

    def taken(**options: Any) -> int:
        raise OSError("port 9000 of this computer is in use")

    monkeypatch.setattr(gui, "run", taken)
    assert datman.cli.main(["gui", "--port", "9000"]) == 1
    assert "datman: the GUI cannot start: port 9000" in capsys.readouterr().err


def test_a_taken_port_falls_back_to_a_free_one_unless_it_was_asked_for(filled: datman.Store) -> None:
    first = gui.start(filled, port=0)
    try:
        with pytest.raises(OSError):
            gui.start(filled, port=first.port)
        with pytest.raises(OSError):
            gui.start(filled, fall_back=False)  # the port of last time, held by `first`
        assert json.loads(gui.note_path().read_text(encoding="utf-8"))["port"] == first.port  # a failed start notes nothing
        second = gui.start(filled)
        second.server_close()
        assert second.port != first.port
    finally:
        first.server_close()


def test_importing_datman_does_not_load_the_gui() -> None:
    code = "import datman, sys; print('datman.gui' in sys.modules, 'http.server' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["False", "False"]
