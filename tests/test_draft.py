"""Tests for datman.draft: writing files into a draft and sealing it into an entry."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from datman import _util
from datman.draft import RECORD_KEYS, Draft
from datman.entry import Entry
from datman.errors import ConflictError, DatmanError, SealedError

CREATED = datetime(2026, 12, 16, 21, 58, 6)
ISO_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d")

# Just enough of each format for it to be recognised.
PNG = b"\x89PNG\r\n\x1a\n" + bytes(24)
JPEG = b"\xff\xd8\xff\xe0" + bytes(24)
GIF = b"GIF89a" + bytes(24)
WEBP = b"RIFF" + (28).to_bytes(4, "little") + b"WEBPVP8 " + bytes(16)
SVG = b'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>\n'


# --- helpers ------------------------------------------------------------------------------


@pytest.fixture
def np() -> Any:
    return pytest.importorskip("numpy")


@pytest.fixture
def pd() -> Any:
    return pytest.importorskip("pandas")


@pytest.fixture
def figure() -> Any:
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    drawn = Figure(figsize=(3, 2))
    drawn.subplots().plot([0, 1, 2], [0, 1, 4])
    return drawn


@pytest.fixture
def picture() -> Any:
    return pytest.importorskip("PIL.Image").new("RGB", (8, 6), "red")


def new_draft(tmp_path: Path, *, within: Path | None = None, **options: Any) -> Draft:
    settings: dict[str, Any] = {
        "name": "test-device",
        "project": "proj",
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "created": CREATED,
    }
    return Draft.create(within or tmp_path / "drafts", **{**settings, **options})


def month(tmp_path: Path) -> Path:
    """Where the store would put the sealed folder."""
    return tmp_path / "root" / "proj" / "2026-12"


def names_in(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def files_of(folder: Path) -> dict[str, bytes]:
    return {name: path.read_bytes() for name, path in _util.walk_files(folder)}


def lines_of(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def read_only(path: Path) -> bool:
    return os.stat(path).st_mode & 0o222 == 0


def strict_json(text: str) -> Any:
    def refuse(token: str) -> None:
        raise AssertionError(f"{token} is not JSON")

    return json.loads(text, parse_constant=refuse)


def make_tree(folder: Path) -> Path:
    (folder / "sub" / "deeper").mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"a")
    (folder / "sub" / "b.txt").write_bytes(b"b")
    (folder / "sub" / "deeper" / "c.bin").write_bytes(b"c")
    return folder


TREE = {"a.txt": b"a", "sub/b.txt": b"b", "sub/deeper/c.bin": b"c"}


class Simulation:
    """Stands in for objects that write themselves, as tidy3d's do."""

    def to_file(self, fname: str) -> None:
        Path(fname).write_text(f"simulation saved as {Path(fname).suffix}", encoding="utf-8")


class Broken:
    def to_file(self, fname: str) -> None:
        Path(fname).write_bytes(b"half a fi")
        raise RuntimeError("the writer gave up")


def refuse_to_rename(source: Any, target: Any) -> None:
    raise PermissionError(errno.EACCES, "Access is denied")


def interrupt(source: Any, target: Any) -> None:
    raise KeyboardInterrupt


def kept_at(error: BaseException) -> Path | None:
    """The draft folder that the notes of a sealing error point to."""
    for note in getattr(error, "__notes__", []):
        if found := re.search(r"The draft is kept at (.+) \('datman drafts' lists unfinished drafts\)\.", note):
            return Path(found[1])
    return None


@pytest.fixture
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the pauses between retries of a file operation."""
    monkeypatch.setattr(_util.time, "sleep", lambda seconds: None)


# --- creating -----------------------------------------------------------------------------


def test_create_makes_a_folder_with_data_and_a_header(tmp_path: Path) -> None:
    draft = new_draft(
        tmp_path, meta={"points": 41}, tags="manual, good", notes="by hand", priority=1, source={"commit": "3f2a9c1"}
    )

    assert _util.ID_PATTERN.fullmatch(draft.id) and draft.id.startswith("20261216-215806-")
    assert draft.folder == tmp_path / "drafts" / f"{draft.id}_test-device"
    assert draft.data == draft.folder / "data" and draft.data.is_dir()
    assert (draft.name, draft.project, draft.author, draft.host) == ("test-device", "proj", "Ruiheng Yin", "XIAOXIN")
    assert draft.created == CREATED.astimezone() and draft.created.tzinfo is not None
    assert (draft.meta, draft.tags, draft.notes, draft.priority) == ({"points": 41}, ["good", "manual"], "by hand", 1)
    assert draft.source == {"commit": "3f2a9c1"}
    assert (draft.destination, draft.on_sealed, draft.path_budget, draft.entry) == (None, None, None, None)

    header = _util.read_json(draft.folder / "draft.json")
    assert header == {
        "datman": 1,
        "id": draft.id,
        "name": "test-device",
        "project": "proj",
        "created": _util.iso(CREATED.astimezone()),
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "tags": ["good", "manual"],
        "priority": 1,
        "notes": "by hand",
        "meta": {"points": 41},
        "source": {"commit": "3f2a9c1"},
        "preview": None,
    }
    assert list(header) == [key for key in RECORD_KEYS if key in header]
    assert names_in(draft.folder) == ["data", "draft.json"]


@pytest.mark.parametrize("name", ["", "   ", "\n\t"])
def test_create_needs_a_name_one_can_see(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="name"):
        new_draft(tmp_path, name=name)
    assert not (tmp_path / "drafts").exists()


@pytest.mark.parametrize("project", ["", "my project", ".hidden", "a/b", "nul", "trailing."])
def test_create_rejects_a_bad_project_name(tmp_path: Path, project: str) -> None:
    with pytest.raises(ValueError):
        new_draft(tmp_path, project=project)
    assert not (tmp_path / "drafts").exists()


def test_create_checks_everything_before_it_makes_a_folder(tmp_path: Path) -> None:
    for bad in ({"priority": 1.5}, {"priority": True}, {"tags": [1]}, {"meta": [("a", 1)]}, {"source": "git"}):
        with pytest.raises(TypeError):
            new_draft(tmp_path, **bad)
    with pytest.raises(ValueError):
        new_draft(tmp_path, tags=["two\nlines"])
    assert not (tmp_path / "drafts").exists()


def test_create_takes_another_id_when_the_folder_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = iter(["20261216-215806-aaaa", "20261216-215806-aaaa", "20261216-215806-bbbb"])
    monkeypatch.setattr(_util, "new_id", lambda moment: next(ids))

    first, second = new_draft(tmp_path), new_draft(tmp_path)

    assert (first.id, second.id) == ("20261216-215806-aaaa", "20261216-215806-bbbb")
    assert first.folder.is_dir() and second.folder.is_dir()
    assert _util.read_json(first.folder / "draft.json")["id"] == "20261216-215806-aaaa"


def test_the_name_is_kept_while_the_folder_gets_a_slug(tmp_path: Path) -> None:
    draft = new_draft(tmp_path, name="  Kühlung:  2. Lauf (5 K)\n")
    assert draft.name == "Kühlung: 2. Lauf (5 K)"
    assert draft.folder.name == f"{draft.id}_K-hlung-2.-Lauf-5-K"

    no_slug = new_draft(tmp_path, name="冷却测试")
    assert no_slug.name == "冷却测试" and no_slug.folder.name == no_slug.id


def test_a_time_from_another_zone_still_gives_a_local_id(tmp_path: Path) -> None:
    moment = datetime(2026, 12, 17, 4, 58, 6, 999, tzinfo=timezone.utc)
    draft = new_draft(tmp_path, created=moment)
    assert draft.created == moment.replace(microsecond=0)
    assert draft.id.startswith(f"{moment.astimezone():%Y%m%d-%H%M%S}-")


def test_a_draft_starts_now_by_default(tmp_path: Path) -> None:
    before = _util.now().replace(microsecond=0)
    draft = new_draft(tmp_path, created=None)
    assert before <= draft.created <= _util.now()
    assert draft.id.startswith(f"{draft.created:%Y%m%d-%H%M%S}-")


# --- path ---------------------------------------------------------------------------------


def test_path_creates_parent_folders_inside_data(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    target = draft.path("sweep/run-1/scan.bin")
    assert target == draft.data / "sweep" / "run-1" / "scan.bin"
    assert target.parent.is_dir() and not target.exists()
    assert draft.path(PurePosixPath("sweep/other.bin")) == draft.data / "sweep" / "other.bin"
    assert draft.path(Path("sweep") / "third.bin") == draft.data / "sweep" / "third.bin"


@pytest.mark.parametrize(
    "name", ["/abs/x.bin", "C:/abs/x.bin", "../x.bin", "a/../../x.bin", "..", "", "a\\b.bin", "nul.txt", "ends.", "what?.txt"]
)
def test_path_rejects_names_that_leave_data_or_are_not_portable(tmp_path: Path, name: str) -> None:
    draft = new_draft(tmp_path)
    with pytest.raises(ValueError):
        draft.path(name)
    assert names_in(draft.data) == []


def test_path_rejects_an_absolute_path_of_this_computer(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    for absolute in (tmp_path / "x.bin", str(tmp_path / "x.bin")):
        with pytest.raises(ValueError):
            draft.path(absolute)
    assert not (tmp_path / "x.bin").exists()


# --- put ----------------------------------------------------------------------------------


def test_put_writes_bytes_as_they_are_under_any_extension(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    contents = {
        "raw.bin": b"\x00\x01\xff",
        "odd.xyz": bytearray(b"abc"),
        "deep/er/view.dat": memoryview(b"view"),
        "looks.json": b"not json at all",
        "plain": b"no extension",
    }
    for name, content in contents.items():
        path = draft.put(name, content)
        assert path == draft.data / name and path.read_bytes() == bytes(content)


def test_put_copies_a_path(tmp_path: Path) -> None:
    source = tmp_path / "instrument.h5"
    source.write_bytes(b"hdf5 bytes")
    draft = new_draft(tmp_path)

    assert draft.put("scan.h5", source).read_bytes() == b"hdf5 bytes"
    assert source.read_bytes() == b"hdf5 bytes"
    for not_a_file in (tmp_path / "nowhere.h5", tmp_path):
        with pytest.raises(FileNotFoundError):
            draft.put("other.h5", not_a_file)
    assert names_in(draft.data) == ["scan.h5"]


def test_put_json_takes_any_jsonable_object(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    obj = {"a": 1, "pair": (1, 2), "nan": float("nan"), 5: "five", "when": CREATED, "µ": "ü"}
    text = draft.put("params.json", obj).read_text(encoding="utf-8")
    assert strict_json(text) == {"a": 1, "pair": [1, 2], "nan": None, "5": "five", "when": CREATED.isoformat(), "µ": "ü"}
    assert "µ" in text and text.endswith("\n")
    assert strict_json(draft.put("list.json", [1, 2.5, None]).read_text(encoding="utf-8")) == [1, 2.5, None]
    assert strict_json(draft.put("text.json", "plain text").read_text(encoding="utf-8")) == "plain text"


def test_put_json_keeps_everything_or_refuses(tmp_path: Path, np: Any) -> None:
    draft = new_draft(tmp_path)
    trace = np.arange(50_000, dtype=float)  # far above what metadata takes: a data file is never shortened
    stored = strict_json(draft.put("big.json", {"trace": trace, "text": "x" * 5000}).read_text(encoding="utf-8"))
    assert stored["trace"] == trace.tolist() and stored["text"] == "x" * 5000

    class Simulation:
        pass

    loop: list[Any] = []
    loop.append(loop)
    for obj, reason in (({"sim": Simulation()}, "a Simulation has no JSON form"), ([1, {2, object()}], "a object"), (loop, "nested more than")):
        with pytest.raises(TypeError, match="cannot be stored as a .json file") as failure:
            draft.put("refused.json", obj)
        assert reason in str(failure.value) and "draft.path(name)" in str(failure.value)
    assert names_in(draft.data) == ["big.json"]  # nothing of the refused ones is left behind


def test_metadata_is_never_refused_but_shortened(tmp_path: Path, np: Any) -> None:
    class Simulation:
        def __str__(self) -> str:
            return "S" * 3000

    with pytest.warns(UserWarning, match="too large"):
        draft = new_draft(tmp_path, meta={"trace": np.zeros(50_000), "sim": Simulation()})
        draft.put("a.txt", "x")
        meta = draft.seal(month(tmp_path)).meta
    assert meta["trace"].startswith("<array shape=(50000,)") and meta["sim"] == "S" * 1000 + "..."


def test_put_json_flattens_numpy_values(tmp_path: Path, np: Any) -> None:
    draft = new_draft(tmp_path)
    path = draft.put("values.json", {"n": np.int64(3), "x": np.float32(0.5), "trace": np.array([1.0, np.nan])})
    assert strict_json(path.read_text(encoding="utf-8")) == {"n": 3, "x": 0.5, "trace": [1.0, None]}


@pytest.mark.parametrize("name", ["notes.txt", "README.md", "run.log"])
def test_put_text_is_utf8_with_its_line_ends_untouched(tmp_path: Path, name: str) -> None:
    text = "Kühlung läuft\r\nµ = 0,5\nend"
    assert new_draft(tmp_path).put(name, text).read_bytes() == text.encode("utf-8")


def test_put_csv_from_text(tmp_path: Path) -> None:
    assert new_draft(tmp_path).put("table.csv", "x,y\r\n1,2\r\n").read_bytes() == b"x,y\r\n1,2\r\n"


def test_put_csv_from_columns(tmp_path: Path) -> None:
    columns = {"x": [1, 2, 3], "label": ["a", "b,c", None], "y": (0.5, 1.5, 2.5)}
    path = new_draft(tmp_path).put("table.csv", columns)
    assert path.read_bytes() == b'x,label,y\n1,a,0.5\n2,"b,c",1.5\n3,,2.5\n'


def test_put_csv_refuses_columns_that_do_not_line_up(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    with pytest.raises(ValueError, match="equal lengths"):
        draft.put("table.csv", {"x": [1, 2], "y": [1]})
    for not_a_column in ("abc", 5):
        with pytest.raises(TypeError, match="sequence"):
            draft.put("table.csv", {"x": not_a_column})
    assert names_in(draft.data) == []


def test_put_csv_from_numpy(tmp_path: Path, np: Any) -> None:
    draft = new_draft(tmp_path)
    records = np.array([(1, 0.5), (2, 1.5)], dtype=[("n", "i4"), ("v", "f8")])
    assert draft.put("floats.csv", np.array([[1.0, 2.5], [3.0, 4.0]])).read_bytes() == b"1.0,2.5\n3.0,4.0\n"
    assert draft.put("ints.csv", np.arange(6).reshape(2, 3)).read_bytes() == b"0,1,2\n3,4,5\n"
    assert draft.put("records.csv", records).read_bytes() == b"n,v\n1,0.5\n2,1.5\n"
    assert draft.put("column.csv", np.array([1.5, 2.5])).read_bytes() == b"1.5\n2.5\n"
    assert draft.put("named.csv", {"x": np.arange(3), "y": np.linspace(0, 1, 3)}).read_bytes() == (
        b"x,y\n0,0.0\n1,0.5\n2,1.0\n"
    )
    with pytest.raises(TypeError, match="table"):
        draft.put("cube.csv", np.zeros((2, 2, 2)))

    awkward = np.array([[0.1, 1 / 3], [1e-300, 6.02214076e23]])
    assert np.array_equal(np.loadtxt(draft.put("exact.csv", awkward), delimiter=","), awkward)


def test_put_csv_from_pandas_writes_only_an_index_that_says_something(tmp_path: Path, pd: Any) -> None:
    draft = new_draft(tmp_path)
    frame = pd.DataFrame({"x": [1, 2], "y": [0.5, 1.5]})
    assert lines_of(draft.put("plain.csv", frame)) == ["x,y", "1,0.5", "2,1.5"]
    assert lines_of(draft.put("named.csv", frame.set_index("x"))) == ["x,y", "1,0.5", "2,1.5"]
    assert lines_of(draft.put("labels.csv", frame.set_axis(["a", "b"]))) == [",x,y", "a,1,0.5", "b,2,1.5"]
    assert lines_of(draft.put("slice.csv", frame.iloc[1:])) == [",x,y", "1,2,1.5"]
    pd.testing.assert_frame_equal(pd.read_csv(draft.data / "plain.csv"), frame)


def test_put_npy_and_npz(tmp_path: Path, np: Any) -> None:
    draft = new_draft(tmp_path)
    array = np.linspace(0, 1, 12).reshape(3, 4)
    assert np.array_equal(np.load(draft.put("trace.npy", array)), array)
    assert np.array_equal(np.load(draft.put("nested.npy", [[1, 2], [3, 4]])), [[1, 2], [3, 4]])
    with np.load(draft.put("pack.npz", {"x": array, "n": range(3)})) as pack:
        assert sorted(pack.files) == ["n", "x"]
        assert np.array_equal(pack["x"], array) and np.array_equal(pack["n"], [0, 1, 2])


def test_put_npy_and_npz_keep_the_name_as_given(tmp_path: Path, np: Any) -> None:
    # numpy appends ".npy" or ".npz" to a file name that does not end in exactly that
    draft = new_draft(tmp_path)
    array = np.arange(6).reshape(2, 3)
    assert np.array_equal(np.load(draft.put("TRACE.NPY", array)), array)
    with np.load(draft.put("Pack.Npz", {"x": array})) as pack:
        assert np.array_equal(pack["x"], array)
    assert names_in(draft.data) == ["Pack.Npz", "TRACE.NPY"]
    assert draft.seal(month(tmp_path)).files == ("Pack.Npz", "TRACE.NPY")


def test_put_never_pickles(tmp_path: Path, np: Any) -> None:
    draft = new_draft(tmp_path)
    objects = np.array([{"a": 1}], dtype=object)
    with pytest.raises(ValueError):
        draft.put("objects.npy", objects)
    with pytest.raises(ValueError, match="npz"):
        draft.put("objects.npz", {"fine": np.arange(3), "o": objects})
    with pytest.raises(ValueError, match="npz"):
        draft.put("reserved.npz", {"file": np.arange(3)})
    with pytest.raises(TypeError, match=r"draft\.path"):
        draft.put("bare-array.npz", np.arange(3))
    assert names_in(draft.data) == []


@pytest.mark.parametrize(
    ("name", "start"),
    [("plot.png", b"\x89PNG"), ("plot.jpg", b"\xff\xd8\xff"), ("plot.JPEG", b"\xff\xd8\xff"), ("plot.pdf", b"%PDF"), ("plot.svg", b"<?xml")],
)
def test_put_saves_a_figure_in_the_format_of_the_extension(tmp_path: Path, figure: Any, name: str, start: bytes) -> None:
    content = new_draft(tmp_path).put(name, figure).read_bytes()
    assert content.startswith(start) and len(content) > 200


@pytest.mark.parametrize(("name", "start"), [("shot.png", b"\x89PNG"), ("shot.jpg", b"\xff\xd8\xff")])
def test_put_saves_a_pil_image(tmp_path: Path, picture: Any, name: str, start: bytes) -> None:
    assert new_draft(tmp_path).put(name, picture).read_bytes().startswith(start)


def test_put_lets_an_object_with_to_file_write_itself(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    for name in ("sim.hdf5", "nested/sim.yaml", "sim.json"):  # even .json: the object knows its own format best
        assert draft.put(name, Simulation()).read_text(encoding="utf-8") == f"simulation saved as {Path(name).suffix}"


def test_put_refuses_what_it_cannot_write(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    cases = [("thing.xyz", object()), ("text.yaml", "a: 1"), ("notes.txt", 42), ("plot.png", {"no": "figure"}), ("t.csv", 3.5)]
    for name, obj in cases:
        with pytest.raises(TypeError, match=r"draft\.path\('" + re.escape(name)):
            draft.put(name, obj)
    assert names_in(draft.data) == []


def test_put_replaces_a_file_and_a_failed_write_keeps_the_earlier_one(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("state.bin", b"first")
    assert draft.put("state.bin", b"second").read_bytes() == b"second"

    with pytest.raises(RuntimeError, match="gave up"):
        draft.put("state.bin", Broken())
    assert files_of(draft.data) == {"state.bin": b"second"}

    with pytest.raises(RuntimeError, match="gave up"):
        draft.put("never.bin", Broken())
    assert files_of(draft.data) == {"state.bin": b"second"}


def test_put_replaces_a_read_only_file(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    _util.set_readonly(draft.put("state.bin", b"old"))
    assert draft.put("state.bin", b"new").read_bytes() == b"new"


def test_the_header_on_disk_follows_every_file_that_is_written(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.meta["gain"] = 3
    draft.tags.append("checked")
    draft.notes = "second thoughts"
    draft.priority = 2
    assert _util.read_json(draft.folder / "draft.json")["meta"] == {}

    draft.put("a.bin", b"x")

    header = _util.read_json(draft.folder / "draft.json")
    assert (header["meta"], header["tags"], header["notes"], header["priority"]) == (
        {"gain": 3},
        ["checked"],
        "second thoughts",
        2,
    )


# --- add ----------------------------------------------------------------------------------


def test_add_copies_a_file(tmp_path: Path) -> None:
    source = tmp_path / "scan.dat"
    source.write_bytes(b"scan")
    draft = new_draft(tmp_path)

    assert draft.add(source) == draft.data / "scan.dat"
    assert draft.add(str(source), "renamed/again.dat") == draft.data / "renamed" / "again.dat"

    assert files_of(draft.data) == {"scan.dat": b"scan", "renamed/again.dat": b"scan"}
    assert source.read_bytes() == b"scan"


def test_add_copies_a_folder_with_everything_below_it(tmp_path: Path) -> None:
    source = make_tree(tmp_path / "run7")
    draft = new_draft(tmp_path)

    assert draft.add(source) == draft.data / "run7"
    assert draft.add(source, "copies/second") == draft.data / "copies" / "second"

    assert files_of(draft.data / "run7") == TREE == files_of(draft.data / "copies" / "second")
    assert files_of(source) == TREE


def test_add_never_overwrites(tmp_path: Path) -> None:
    source = tmp_path / "scan.dat"
    source.write_bytes(b"theirs")
    tree = make_tree(tmp_path / "run7")
    draft = new_draft(tmp_path)
    draft.put("scan.dat", b"mine")
    draft.put("run7/sub/b.txt", b"mine")

    with pytest.raises(FileExistsError, match="scan.dat"):
        draft.add(source)
    with pytest.raises(FileExistsError, match="run7/sub/b.txt"):
        draft.add(tree)
    with pytest.raises(FileExistsError):
        draft.add(tree, "scan.dat")  # a folder where a file is

    assert files_of(draft.data) == {"scan.dat": b"mine", "run7/sub/b.txt": b"mine"}  # nothing was half copied
    assert files_of(tree) == TREE and source.read_bytes() == b"theirs"


def test_add_fills_an_existing_folder_when_no_file_clashes(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("run7/extra.txt", b"x")
    draft.add(make_tree(tmp_path / "run7"))
    assert files_of(draft.data / "run7") == {**TREE, "extra.txt": b"x"}


def test_add_can_move_instead(tmp_path: Path) -> None:
    source = tmp_path / "scan.dat"
    source.write_bytes(b"scan")
    tree = make_tree(tmp_path / "run7")
    draft = new_draft(tmp_path)

    draft.add(source, move=True)
    draft.add(tree, move=True)

    assert not source.exists() and not tree.exists()
    assert files_of(draft.data) == {"scan.dat": b"scan", **{f"run7/{name}": content for name, content in TREE.items()}}


def test_a_refused_move_leaves_the_source_alone(tmp_path: Path) -> None:
    tree = make_tree(tmp_path / "run7")
    draft = new_draft(tmp_path)
    draft.put("run7/a.txt", b"mine")
    with pytest.raises(FileExistsError):
        draft.add(tree, move=True)
    assert files_of(tree) == TREE


def test_add_moves_across_volumes_by_copying_checking_and_deleting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def other_volume(source: Any, target: Any) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    tree = make_tree(tmp_path / "run7")
    draft = new_draft(tmp_path)
    monkeypatch.setattr(os, "rename", other_volume)

    draft.add(tree, move=True)

    assert files_of(draft.data / "run7") == TREE and not tree.exists()


def test_add_needs_a_source_that_exists_and_is_not_around_the_draft(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    with pytest.raises(FileNotFoundError):
        draft.add(tmp_path / "nowhere.dat")
    with pytest.raises(ValueError, match="contains the draft"):
        draft.add(tmp_path, "everything", move=True)
    assert names_in(draft.data) == [] and (draft.folder / "draft.json").is_file()


# --- preview ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (PNG, "preview.png"),
        (JPEG, "preview.jpg"),
        (GIF, "preview.gif"),
        (WEBP, "preview.webp"),
        (SVG, "preview.svg"),
        (b"\xef\xbb\xbf\n  <svg viewBox='0 0 1 1'/>", "preview.svg"),
        (bytearray(PNG), "preview.png"),
    ],
)
def test_preview_from_bytes_is_named_after_what_the_bytes_are(tmp_path: Path, content: bytes, name: str) -> None:
    draft = new_draft(tmp_path)
    path = draft.preview(content)
    assert path == draft.folder / name and path.read_bytes() == content
    assert _util.read_json(draft.folder / "draft.json")["preview"] == name
    assert names_in(draft.folder) == ["data", "draft.json", name] and names_in(draft.data) == []


def test_preview_refuses_what_is_not_an_image(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    document = tmp_path / "report.pdf"
    document.write_bytes(b"%PDF-1.7 not an image")
    for not_an_image in (b"%PDF-1.7 not an image", b"", b"<html><body/></html>", document):
        with pytest.raises(ValueError, match="PNG, JPEG, GIF, WebP or SVG"):
            draft.preview(not_an_image)
    with pytest.raises(TypeError):
        draft.preview(42)
    with pytest.raises(FileNotFoundError):
        draft.preview(tmp_path / "missing.png")
    assert names_in(draft.folder) == ["data", "draft.json"]
    assert _util.read_json(draft.folder / "draft.json")["preview"] is None


def test_preview_from_a_path_copies_the_image(tmp_path: Path) -> None:
    source = tmp_path / "plot.jpeg"
    source.write_bytes(JPEG)
    draft = new_draft(tmp_path)
    assert draft.preview(source) == draft.folder / "preview.jpg"
    assert draft.preview(str(source)).read_bytes() == JPEG == source.read_bytes()


def test_preview_from_a_figure_is_a_png(tmp_path: Path, figure: Any) -> None:
    draft = new_draft(tmp_path)
    path = draft.preview(figure)
    assert path == draft.folder / "preview.png"
    assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_a_figure_is_rendered_tight_at_dpi_110(tmp_path: Path) -> None:
    class Recorder:
        options: dict[str, Any] = {}

        def savefig(self, file: Any, **options: Any) -> None:
            self.options = options
            file.write(PNG)

    recorder = Recorder()
    assert new_draft(tmp_path).preview(recorder).read_bytes() == PNG
    assert recorder.options == {"format": "png", "dpi": 110, "bbox_inches": "tight"}


def test_preview_from_a_pil_image_is_a_png(tmp_path: Path, picture: Any) -> None:
    draft = new_draft(tmp_path)
    path = draft.preview(picture)
    assert path == draft.folder / "preview.png"
    with pytest.importorskip("PIL.Image").open(path) as stored:
        assert (stored.format, stored.size) == ("PNG", (8, 6))


def test_a_new_preview_replaces_the_earlier_one(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.preview(JPEG)
    draft.preview(PNG)
    assert names_in(draft.folder) == ["data", "draft.json", "preview.png"]
    draft.preview(PNG + b"again")
    assert (draft.folder / "preview.png").read_bytes() == PNG + b"again"

    entry = draft.seal(month(tmp_path))

    assert entry.record["preview"] == "preview.png" and list(entry.record["files"]) == ["preview.png"]
    assert entry.preview == entry.folder / "preview.png"
    assert entry.files == ()  # the preview is not a data file


# --- sealing ------------------------------------------------------------------------------


def test_the_sealed_folder_is_exactly_the_documented_format(tmp_path: Path) -> None:
    draft = new_draft(
        tmp_path,
        meta={"lockin": {"time_constant_s": 0.3}, "points": 41},
        tags=["manual", "good", "manual"],
        notes="  current tuned by hand\n",
        source={"repo": "https://github.com/user/exp-cavity_scan", "commit": "3f2a9c1", "dirty": True},
    )
    draft.put("scan.csv", "x,y\n1,2\n")
    draft.put("raw/b.bin", b"\x00\x01")
    draft.put("raw/a.bin", b"\x02")
    draft.preview(PNG)
    folder_name = draft.folder.name
    before = _util.now().replace(microsecond=0)

    entry = draft.seal(month(tmp_path))

    folder = month(tmp_path) / folder_name
    assert entry.folder == folder and folder.is_dir() and not draft.folder.exists()
    assert names_in(folder) == ["data", "entry.json", "preview.png"]  # neither draft.json nor journal.jsonl

    text = (folder / "entry.json").read_text(encoding="utf-8")
    record = strict_json(text)
    assert text == _util.dump_json(record)
    assert tuple(record) == RECORD_KEYS == (
        "datman", "id", "name", "project", "created", "sealed", "author", "host",
        "tags", "priority", "notes", "meta", "source", "preview", "files", "seal",
    )  # fmt: skip
    files = record.pop("files")
    sealed, seal = record.pop("sealed"), record.pop("seal")
    assert record == {
        "datman": 1,
        "id": folder_name[:20],
        "name": "test-device",
        "project": "proj",
        "created": _util.iso(CREATED.astimezone()),
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "tags": ["good", "manual"],
        "priority": 0,
        "notes": "current tuned by hand",
        "meta": {"lockin": {"time_constant_s": 0.3}, "points": 41},
        "source": {"repo": "https://github.com/user/exp-cavity_scan", "commit": "3f2a9c1", "dirty": True},
        "preview": "preview.png",
    }

    assert list(files) == ["data/raw/a.bin", "data/raw/b.bin", "data/scan.csv", "preview.png"]
    for name, info in files.items():
        assert list(info) == ["size", "sha256"]
        assert info == {"size": (folder / name).stat().st_size, "sha256": _util.hash_file(folder / name)}
    assert files["data/scan.csv"] == {"size": 8, "sha256": hashlib.sha256(b"x,y\n1,2\n").hexdigest()}

    assert ISO_TIME.fullmatch(record["created"]) and ISO_TIME.fullmatch(sealed)
    assert before <= _util.parse_time(sealed) <= _util.now()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", seal)
    assert seal == _util.seal_of(strict_json(text)) == entry.seal

    for name in (*files, "entry.json"):
        assert read_only(folder / name), name
    assert folder.stat().st_mtime == int(_util.parse_time(sealed).timestamp())
    assert entry.verify() == []


def test_seal_returns_an_entry_that_annotates_as_the_author(tmp_path: Path) -> None:
    entry = new_draft(tmp_path).seal(month(tmp_path))
    assert isinstance(entry, Entry) and entry.folders == (entry.folder,)
    assert entry.note("signed").journal[0]["by"] == "Ruiheng Yin"
    assert entry.journal[0]["host"] == "XIAOXIN"


def test_what_was_changed_after_creation_is_what_gets_sealed(tmp_path: Path) -> None:
    draft = new_draft(tmp_path, tags=["a"], notes="first", meta={"x": 1})
    draft.tags += ["b", "a"]
    draft.notes = "final words"
    draft.priority = 2
    draft.meta = {"y": 2}
    draft.source["script"] = "scan.py"

    record = draft.seal(month(tmp_path)).record

    assert (record["tags"], record["notes"], record["priority"]) == (["a", "b"], "final words", 2)
    assert (record["meta"], record["source"]) == ({"y": 2}, {"script": "scan.py"})


def test_an_empty_draft_seals_to_an_entry_without_files(tmp_path: Path) -> None:
    entry = new_draft(tmp_path).seal(month(tmp_path))
    assert (entry.record["files"], entry.record["preview"], entry.record["notes"]) == ({}, None, "")
    assert (entry.files, entry.size, entry.preview, entry.complete) == ((), 0, None, True)
    assert names_in(entry.folder) == ["data", "entry.json"]
    assert entry.verify() == []


def test_every_file_in_the_folder_is_listed_except_the_tool_files(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("entry.json", b"a data file that happens to be called entry.json")
    (draft.folder / "README.txt").write_text("written next to data/ by hand", encoding="utf-8")
    entry = draft.seal(month(tmp_path))
    assert list(entry.record["files"]) == ["README.txt", "data/entry.json"]
    assert entry.files == ("entry.json",) and entry.verify() == []


def test_metadata_becomes_plain_json_and_the_seal_survives_a_reload(tmp_path: Path, np: Any) -> None:
    meta = {
        "n": np.int64(3),
        "x": np.float32(0.5),
        "on": np.bool_(True),
        "sweep": np.arange(3),
        "grid": np.array([[1.0, np.nan], [np.inf, 4.0]]),
        "nan": float("nan"),
        "pair": (1, 2),
        5: "five",
        "nested": {1.5: (np.float64(2.5), None), "z": 1 + 2j},
        "when": CREATED,
        "where": PurePosixPath("a/b"),
    }
    draft = new_draft(tmp_path, meta=meta, priority=np.int64(2), source={"python": (3, 12)})
    draft.put("a.bin", b"abc")

    folder = draft.seal(month(tmp_path)).folder

    text = (folder / "entry.json").read_text(encoding="utf-8")
    record = strict_json(text)
    assert record["meta"] == {
        "n": 3,
        "x": 0.5,
        "on": True,
        "sweep": [0, 1, 2],
        "grid": [[1.0, None], [None, 4.0]],
        "nan": None,
        "pair": [1, 2],
        "5": "five",
        "nested": {"1.5": [2.5, None], "z": {"re": 1.0, "im": 2.0}},
        "when": CREATED.isoformat(),
        "where": "a/b",
    }
    assert (record["priority"], record["source"]) == (2, {"python": [3, 12]})
    assert type(record["meta"]["n"]) is int and type(record["meta"]["on"]) is bool
    assert record["seal"] == _util.seal_of(record)
    reloaded = Entry(folder)
    assert reloaded.meta == record["meta"] and reloaded.verify() == []


def test_names_and_notes_in_any_script_are_stored_as_they_are(tmp_path: Path) -> None:
    name, notes = "Kühlung 冷却 №5 – ΔT", "温度が安定した。\nµ = 0,5 Ω · «fertig» 🎉"
    draft = new_draft(tmp_path, name=name, notes=notes, tags=["größe", "測定"], meta={"λ/nm": 1550.5})
    draft.put("data-ü.txt", "ä")

    folder = draft.seal(month(tmp_path)).folder

    raw = (folder / "entry.json").read_bytes()
    assert name.encode("utf-8") in raw and "温度が安定した。".encode("utf-8") in raw  # not \u escapes
    entry = Entry(folder)
    assert (entry.name, entry.notes, entry.tags, entry.meta) == (name, notes, ("größe", "測定"), {"λ/nm": 1550.5})
    assert entry.files == ("data-ü.txt",) and entry.read("data-ü.txt") == "ä"
    assert folder.name == f"{entry.id}_K-hlung-5-T"
    assert entry.verify() == []


def test_seal_needs_a_destination(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    with pytest.raises(DatmanError, match="destination"):
        draft.seal()
    assert names_in(draft.folder) == ["data", "draft.json"] and draft.entry is None

    draft.destination = month(tmp_path)
    assert draft.seal().folder.parent == month(tmp_path)


def test_seal_never_replaces_a_folder_that_is_already_there(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    taken = month(tmp_path) / draft.folder.name
    taken.mkdir(parents=True)

    with pytest.raises(ConflictError):
        draft.seal(month(tmp_path))

    assert names_in(taken) == []
    assert names_in(draft.folder) == ["data", "draft.json"] and not read_only(draft.data / "a.bin")


def test_paths_over_the_budget_stop_sealing_before_anything_is_written(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("short.bin", b"1")
    draft.put("sweep/a-much-longer-file-name-than-the-rest.bin", b"2")
    prefix = f"proj/2026-12/{draft.folder.name}/"
    draft.path_budget = len(prefix + "data/short.bin")

    with pytest.raises(DatmanError) as failure:
        draft.seal(month(tmp_path))

    message = str(failure.value)
    assert f"{prefix}data/sweep/a-much-longer-file-name-than-the-rest.bin" in message and "short.bin" not in message
    assert str(draft.path_budget) in message and kept_at(failure.value) == draft.folder
    assert not month(tmp_path).exists()
    assert names_in(draft.folder) == ["data", "draft.json"] and not read_only(draft.data / "short.bin")

    draft.path_budget = len(prefix + "data/sweep/a-much-longer-file-name-than-the-rest.bin")
    assert draft.seal().verify() == []


def test_a_path_over_the_budget_is_refused_as_soon_as_the_file_is_named(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    prefix = f"proj/2026-12/{draft.folder.name}/"
    draft.path_budget = len(prefix + "data/just-fits.bin")
    export = tmp_path / "export"
    (export / "deep").mkdir(parents=True)
    (export / "ok.bin").write_bytes(b"1")
    (export / "deep" / "a-long-file-name.bin").write_bytes(b"2")

    attempts = (
        lambda: draft.path("one-too-many.bin"),
        lambda: draft.put("sweep/far-too-long-a-name.bin", b"1"),
        lambda: draft.add(export / "deep" / "a-long-file-name.bin"),
        lambda: draft.add(export, "e"),  # "e/ok.bin" would fit, "e/deep/a-long-file-name.bin" would not
    )
    for attempt in attempts:
        with pytest.raises(ValueError, match="shorten the file name") as failure:
            attempt()
        assert f"and {draft.path_budget} is the most" in str(failure.value)
    assert names_in(draft.data) == []  # nothing was written, no folder was made
    assert files_of(export) == {"ok.bin": b"1", "deep/a-long-file-name.bin": b"2"}

    assert draft.put("just-fits.bin", b"3").name == "just-fits.bin"  # exactly at the limit
    draft.path_budget = None  # a draft that no store has given a limit takes any length
    assert draft.path("one-too-many.bin").name == "one-too-many.bin"


def test_names_that_would_not_survive_elsewhere_stop_sealing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = new_draft(tmp_path)
    path = draft.put("fine.bin", b"1")
    # Windows cannot even create such files, so the folder listing is what gets replaced here.
    for names in (["data/what?.bin"], ["data/Scan.bin", "data/scan.bin"], ["data/Run/a.bin", "data/run/b.bin"]):
        monkeypatch.setattr(draft, "_contents", lambda names=names: [(name, path) for name in names])
        with pytest.raises(DatmanError, match="rename them"):
            draft.seal(month(tmp_path))
    assert not month(tmp_path).exists() and names_in(draft.folder) == ["data", "draft.json"]


def test_seal_is_idempotent_once_it_has_succeeded(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    entry = draft.seal(month(tmp_path))
    assert draft.seal() is entry and draft.seal(tmp_path / "elsewhere") is entry and draft.entry is entry
    assert not (tmp_path / "elsewhere").exists()


def test_the_on_sealed_hook_supplies_what_seal_returns(tmp_path: Path) -> None:
    seen: list[Path] = []

    def hook(folder: Path) -> Entry:
        assert (folder / "entry.json").is_file() and folder.stat().st_mtime == int(Entry(folder).sealed.timestamp())
        seen.append(folder)
        return Entry(folder, location="local")

    draft = new_draft(tmp_path)
    draft.destination, draft.on_sealed = month(tmp_path), hook

    entry = draft.seal()

    assert seen == [month(tmp_path) / f"{draft.id}_test-device"]
    assert entry.location == "local" and draft.entry is entry and draft.seal() is entry and len(seen) == 1


def test_a_hook_that_fails_is_tried_again_without_sealing_twice(tmp_path: Path) -> None:
    calls: list[Path] = []

    def hook(folder: Path) -> Entry:
        calls.append(folder)
        if len(calls) == 1:
            raise RuntimeError("the remote went away")
        return Entry(folder)

    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    draft.destination, draft.on_sealed = month(tmp_path), hook

    with pytest.raises(RuntimeError, match="went away"):
        draft.seal()
    assert draft.entry is None and (calls[0] / "entry.json").is_file() and not draft.folder.exists()
    with pytest.raises(SealedError):
        draft.put("b.bin", b"too late")
    with pytest.raises(SealedError):
        draft.discard()

    entry = draft.seal()
    assert calls == [entry.folder, entry.folder] and entry.verify() == []


def test_a_failed_move_leaves_a_draft_that_seals_later(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_waiting: None) -> None:
    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    draft.preview(PNG)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", refuse_to_rename)
        with pytest.raises(DatmanError, match=r"close it; then call seal\(\) again") as failure:
            draft.seal(month(tmp_path))

    assert not isinstance(failure.value, ConflictError) and isinstance(failure.value.__cause__, PermissionError)
    assert kept_at(failure.value) == draft.folder
    assert draft.entry is None and names_in(draft.folder) == ["data", "draft.json", "preview.png"]  # a draft again
    assert not read_only(draft.data / "a.bin") and not read_only(draft.folder / "preview.png")
    assert Draft.open(draft.folder).id == draft.id
    draft.put("a.bin", b"changed meanwhile")

    entry = draft.seal()  # the destination is remembered

    assert entry.folder.parent == month(tmp_path) and entry.read("a.bin") == b"changed meanwhile"
    assert entry.verify() == [] and read_only(entry.folder / "data" / "a.bin")


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to move a folder that holds an open file")
def test_an_open_file_blocks_sealing_until_it_is_closed(tmp_path: Path, no_waiting: None) -> None:
    draft = new_draft(tmp_path)
    with draft.path("still-open.bin").open("wb") as handle:
        handle.write(b"abc")
        handle.flush()
        with pytest.raises(DatmanError, match="still open"):
            draft.seal(month(tmp_path))
        assert names_in(draft.folder) == ["data", "draft.json"]

    entry = draft.seal()

    assert entry.read("still-open.bin") == b"abc" and entry.verify() == []


def test_an_interrupted_seal_leaves_a_plain_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", interrupt)
        with pytest.raises(KeyboardInterrupt):
            draft.seal(month(tmp_path))

    assert names_in(draft.folder) == ["data", "draft.json"] and not read_only(draft.data / "a.bin")
    assert draft.seal().verify() == []


def test_a_seal_cut_off_before_the_move_is_picked_up_by_a_later_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drafts_area = tmp_path / "local" / ".datman" / "drafts" / "proj"  # where the store keeps drafts
    draft = new_draft(tmp_path, within=drafts_area, meta={"k": 1}, tags=["a"], notes="almost sealed")
    draft.put("a.bin", b"abc")
    draft.preview(PNG)
    with monkeypatch.context() as patch:  # the process dies at the move: no clean-up runs
        patch.setattr(os, "rename", interrupt)
        patch.setattr(Draft, "_roll_back", lambda self, files: None)
        with pytest.raises(KeyboardInterrupt):
            draft.seal(month(tmp_path))
    assert names_in(draft.folder) == ["data", "entry.json", "preview.png"]  # no draft.json any more
    before = files_of(draft.folder)

    reopened = Draft.open(draft.folder)

    assert files_of(draft.folder) == before and read_only(draft.data / "a.bin")  # opening changes nothing
    assert (reopened.id, reopened.name, reopened.created) == (draft.id, "test-device", draft.created)
    assert (reopened.meta, reopened.tags, reopened.notes) == ({"k": 1}, ["a"], "almost sealed")
    reopened.put("a.bin", b"can still be replaced")
    entry = reopened.seal(month(tmp_path))
    assert entry.record["preview"] == "preview.png" and entry.read("a.bin") == b"can still be replaced"
    assert entry.verify() == [] and not draft.folder.exists()


def test_entry_json_alone_makes_a_draft_only_inside_a_drafts_area(tmp_path: Path) -> None:
    entry = new_draft(tmp_path).seal(month(tmp_path))  # a sealed entry: entry.json, no draft.json
    in_flight = tmp_path / "local" / ".datman" / "incoming" / f"{entry.folder.name}.1a2b3c4d"
    shutil.copytree(entry.folder, in_flight)
    for sealed in (entry.folder, in_flight):
        with pytest.raises(DatmanError, match="not a draft"):
            Draft.open(sealed)
    assert entry.verify() == [] and Entry(in_flight).verify() == []


def test_a_header_cannot_point_the_preview_outside_the_draft(tmp_path: Path) -> None:
    bystander = tmp_path / "bystander.png"
    bystander.write_bytes(PNG)
    draft = new_draft(tmp_path)
    header = _util.read_json(draft.folder / "draft.json")
    _util.write_atomic(draft.folder / "draft.json", _util.dump_json({**header, "preview": "../../bystander.png"}))
    assert (draft.folder / "../../bystander.png").exists()

    reopened = Draft.open(draft.folder)
    reopened.preview(JPEG)  # replaces "the earlier preview", which must not be that file

    assert bystander.read_bytes() == PNG
    assert reopened.seal(month(tmp_path)).record["preview"] == "preview.jpg"


def test_seal_recomputes_everything_over_the_remains_of_an_interrupted_seal(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    path = draft.put("a.bin", b"abc")
    stale = draft.folder / "entry.json"
    stale.write_text('{"stale": true}', encoding="utf-8")
    for leftover in (path, stale):
        _util.set_readonly(leftover)
    (draft.folder / "draft.json").unlink()

    entry = draft.seal(month(tmp_path))

    assert "stale" not in entry.record and list(entry.record["files"]) == ["data/a.bin"]
    assert entry.verify() == []


def test_a_file_that_cannot_be_read_stops_sealing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def locked(path: Any) -> str:
        raise PermissionError(errno.EACCES, "locked by the instrument software")

    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    with monkeypatch.context() as patch:
        patch.setattr(_util, "hash_file", locked)
        with pytest.raises(DatmanError, match="a.bin.*locked by the instrument software"):
            draft.seal(month(tmp_path))
    assert names_in(draft.folder) == ["data", "draft.json"] and not month(tmp_path).exists()
    assert draft.seal().verify() == []


# --- after sealing or discarding ----------------------------------------------------------


def test_a_sealed_draft_refuses_every_change(tmp_path: Path) -> None:
    source = tmp_path / "late.dat"
    source.write_bytes(b"late")
    draft = new_draft(tmp_path)
    draft.put("a.bin", b"abc")
    entry = draft.seal(month(tmp_path))

    for change in (
        lambda: draft.path("b.bin"),
        lambda: draft.put("b.bin", b"late"),
        lambda: draft.add(source),
        lambda: draft.add(source, move=True),
        lambda: draft.preview(PNG),
        draft.checkpoint,
        draft.discard,
    ):
        with pytest.raises(SealedError):
            change()

    assert source.read_bytes() == b"late" and not draft.folder.exists()
    assert entry.verify() == [] and names_in(entry.folder) == ["data", "entry.json"]


def test_discard_deletes_the_draft_for_good(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    _util.set_readonly(draft.put("a.bin", b"abc"))
    draft.preview(PNG)

    draft.discard()
    draft.discard()  # nothing left to do

    assert not draft.folder.exists() and (tmp_path / "drafts").is_dir()
    with pytest.raises(SealedError, match="discarded"):
        draft.seal(month(tmp_path))
    for change in (lambda: draft.put("b.bin", b"x"), lambda: draft.path("b.bin"), draft.checkpoint):
        with pytest.raises(SealedError, match="discarded"):
            change()
    assert not draft.folder.exists() and not month(tmp_path).exists()


# --- context manager and reopening --------------------------------------------------------


def test_a_with_block_seals_when_it_ends_normally(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with new_draft(tmp_path) as draft:
        draft.destination = month(tmp_path)
        draft.put("a.bin", b"abc")
        assert draft.entry is None

    assert isinstance(draft.entry, Entry) and draft.entry.folder == month(tmp_path) / f"{draft.id}_test-device"
    assert draft.entry.verify() == [] and not draft.folder.exists()
    assert capsys.readouterr().err == ""


def test_a_with_block_that_fails_keeps_the_draft_and_says_where(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(ZeroDivisionError):
        with new_draft(tmp_path, tags=["a"]) as draft:
            draft.destination = month(tmp_path)
            draft.put("a.bin", b"abc")
            draft.preview(PNG)
            draft.meta["reached"] = "step 2"
            draft.notes = "stopped early"
            1 / 0

    assert draft.entry is None and not month(tmp_path).exists()
    assert files_of(draft.data) == {"a.bin": b"abc"}
    report = capsys.readouterr().err
    assert report.count("\n") == 1 and _util.shown(draft.folder) in report and "datman drafts" in report

    reopened = Draft.open(draft.folder)

    assert (reopened.id, reopened.name, reopened.project) == (draft.id, draft.name, draft.project)
    assert (reopened.author, reopened.host, reopened.created) == (draft.author, draft.host, draft.created)
    assert (reopened.meta, reopened.tags, reopened.notes) == ({"reached": "step 2"}, ["a"], "stopped early")
    assert (reopened.folder, reopened.data) == (draft.folder, draft.data)
    assert (reopened.destination, reopened.on_sealed, reopened.path_budget) == (None, None, None)

    reopened.put("b.bin", b"added later")
    entry = reopened.seal(month(tmp_path))

    assert entry.id == draft.id and entry.files == ("a.bin", "b.bin")
    assert entry.record["preview"] == "preview.png" and entry.record["meta"] == {"reached": "step 2"}
    assert entry.created == draft.created and entry.verify() == []


def test_a_with_block_leaves_a_discarded_or_sealed_draft_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with new_draft(tmp_path) as discarded:
        discarded.discard()
    with pytest.raises(KeyError):
        with new_draft(tmp_path) as discarded_then_failed:
            discarded_then_failed.discard()
            raise KeyError("after the discard")
    with new_draft(tmp_path) as sealed_inside:
        entry = sealed_inside.seal(month(tmp_path))
    with pytest.raises(KeyError):
        with new_draft(tmp_path) as sealed_then_failed:
            sealed_then_failed.seal(month(tmp_path))
            raise KeyError("after the seal")

    assert sealed_inside.entry is entry and sealed_then_failed.entry is not None
    assert names_in(tmp_path / "drafts") == [] and len(names_in(month(tmp_path))) == 2
    assert capsys.readouterr().err == ""


def test_a_with_block_without_destination_fails_and_keeps_the_draft(tmp_path: Path) -> None:
    with pytest.raises(DatmanError, match="destination"):
        with new_draft(tmp_path) as draft:
            draft.put("a.bin", b"abc")
    assert files_of(draft.data) == {"a.bin": b"abc"} and (draft.folder / "draft.json").is_file()


def test_open_only_accepts_a_draft_folder(tmp_path: Path) -> None:
    entry = new_draft(tmp_path).seal(month(tmp_path))
    empty = tmp_path / "drafts" / "20261216-215806-zzzz"
    empty.mkdir()
    broken = tmp_path / "drafts" / "20261216-215806-yyyy"
    broken.mkdir()
    (broken / "draft.json").write_text('{"id": "20261216-215806-yyyy"}', encoding="utf-8")

    for not_a_draft in (entry.folder, empty, broken, tmp_path / "nowhere", entry.folder / "entry.json"):
        with pytest.raises(DatmanError):
            Draft.open(not_a_draft)

    assert entry.verify() == [] and names_in(empty) == []


def test_open_accepts_text_and_tolerates_unknown_header_fields(tmp_path: Path) -> None:
    draft = new_draft(tmp_path, notes="kept")
    header = _util.read_json(draft.folder / "draft.json")
    _util.write_atomic(draft.folder / "draft.json", _util.dump_json({**header, "datman": 2, "from_the_future": [1]}))

    reopened = Draft.open(str(draft.folder))

    assert (reopened.id, reopened.notes) == (draft.id, "kept")
    assert reopened.seal(month(tmp_path)).verify() == []


def test_repr_names_the_draft(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    assert repr(draft) == f"Draft({draft.id} proj 'test-device')"


# --- added with the review of the data-safety paths ----------------------------------------


def test_a_with_block_that_fails_before_anything_is_written_leaves_no_draft(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ZeroDivisionError):
        with new_draft(tmp_path) as draft:
            1 / 0
    assert not draft.folder.exists() and capsys.readouterr().err == ""


def test_a_file_left_by_a_write_that_was_cut_off_blocks_sealing(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    draft.put("scan.csv", "x,y\n1,2\n")
    leftover = draft.data / ".0a1b2c3d.trace.npy"  # what put() and add() write to until a file is complete
    leftover.write_bytes(b"half of the fi")

    with pytest.raises(DatmanError, match="did not finish") as failure:
        draft.seal(month(tmp_path))
    assert "data/.0a1b2c3d.trace.npy" in str(failure.value) and not month(tmp_path).exists()

    leftover.unlink()
    for name in (".draft.json.0a1b2c3d.tmp", ".preview.png.0a1b2c3d.tmp", "data/.scan.csv.0a1b2c3d.tmp"):
        leftover = draft.folder / name  # what an atomic write of datman's own files goes to first
        leftover.write_bytes(b"half of the fi")
        with pytest.raises(DatmanError, match="did not finish") as failure:
            draft.seal(month(tmp_path))
        assert name in str(failure.value) and not month(tmp_path).exists()
        leftover.unlink()
    (draft.data / ".hidden.0a1b2c3d.txt").write_text("a file of the user that only looks similar", encoding="utf-8")
    assert draft.seal(month(tmp_path)).files == (".hidden.0a1b2c3d.txt", "scan.csv")


def test_a_journal_placed_in_a_draft_blocks_sealing(tmp_path: Path) -> None:
    draft = new_draft(tmp_path)
    (draft.folder / "journal.jsonl").write_text('{"note": "mine"}\n', encoding="utf-8")

    with pytest.raises(DatmanError, match="journal.jsonl"):
        draft.seal(month(tmp_path))

    (draft.folder / "journal.jsonl").rename(draft.data / "journal.jsonl")  # below data/ the name is free
    entry = draft.seal(month(tmp_path))
    assert entry.files == ("journal.jsonl",) and entry.journal == [] and entry.verify() == []


def test_a_link_in_a_draft_blocks_sealing(tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.bin"
    outside.write_bytes(b"not in the entry")
    draft = new_draft(tmp_path)
    try:
        (draft.data / "linked.bin").symlink_to(outside)
    except OSError:
        pytest.skip("this account may not create symbolic links")

    with pytest.raises(DatmanError, match="a link"):
        draft.seal(month(tmp_path))

    (draft.data / "linked.bin").unlink()
    draft.add(outside, "linked.bin")
    assert draft.seal(month(tmp_path)).read("linked.bin") == b"not in the entry"


def test_a_link_is_recognised_wherever_it_sits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = new_draft(tmp_path)
    draft.put("sub/real.bin", b"x")
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name in ("sub", "real.bin"))

    with pytest.raises(DatmanError) as failure:
        draft.seal(month(tmp_path))

    assert "data/sub: a link" in str(failure.value) and "data/sub/real.bin: a link" in str(failure.value)


def test_a_copy_that_is_cut_off_leaves_no_file_under_the_final_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "big.bin"
    source.write_bytes(b"0123456789")
    draft = new_draft(tmp_path)

    def cut_off(_source: Any, target: Any) -> None:
        Path(target).write_bytes(b"0123")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(_util, "copy_file", cut_off)
    with pytest.raises(OSError, match="No space"):
        draft.add(source)

    assert files_of(draft.data) == {} and source.read_bytes() == b"0123456789"
