"""The shared helpers: ids and names, time, JSON and seals, careful file operations."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
import os
import random
import re
import stat
import string
import threading
import warnings
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from enum import Enum, IntEnum
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import numpy as np
import pytest

from datman import _util as u
from datman import errors

MST = timezone(timedelta(hours=-7))
MOMENT = datetime(2026, 12, 16, 21, 58, 6, tzinfo=MST)
ID = "20261216-215806-k3f9"
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
IS_ROOT = getattr(os, "geteuid", lambda: -1)() == 0  # root ignores permission bits


# --- time ---------------------------------------------------------------------------------


def test_now_is_aware_local_time() -> None:
    moment = u.now()
    assert moment.utcoffset() is not None
    assert abs(moment - datetime.now(timezone.utc)) < timedelta(seconds=5)


def test_iso_carries_the_utc_offset() -> None:
    assert u.iso(MOMENT) == "2026-12-16T21:58:06-07:00"
    assert u.iso(MOMENT.replace(microsecond=123_456)) == "2026-12-16T21:58:06-07:00"
    assert u.iso(MOMENT.replace(microsecond=123_456), "milliseconds") == "2026-12-16T21:58:06.123-07:00"


def test_iso_and_parse_time_round_trip() -> None:
    moment = u.now().replace(microsecond=0)
    assert u.parse_time(u.iso(moment)) == moment
    assert u.parse_time(u.iso(MOMENT)).utcoffset() == timedelta(hours=-7)


def test_parse_time_accepts_text_dates_and_datetimes() -> None:
    assert u.parse_time("  2026-12-16T21:58:06-07:00\n") == MOMENT
    assert u.parse_time("2026-12-17T04:58:06+00:00") == MOMENT
    assert u.parse_time(MOMENT) is MOMENT
    for midnight in (u.parse_time("2026-12-16"), u.parse_time(date(2026, 12, 16))):
        assert midnight.utcoffset() is not None
        assert (midnight.year, midnight.month, midnight.day, midnight.hour, midnight.minute) == (2026, 12, 16, 0, 0)


def test_parse_time_takes_naive_values_as_local_time() -> None:
    naive = datetime(2026, 12, 16, 21, 58, 6)
    parsed = u.parse_time(naive)
    assert parsed.utcoffset() is not None
    assert parsed.replace(tzinfo=None) == naive
    assert u.parse_time("2026-12-16T21:58:06") == parsed


@pytest.mark.parametrize("text", ["", "yesterday", "2026-13-01", "12/16/2026"])
def test_parse_time_rejects_what_is_not_iso(text: str) -> None:
    with pytest.raises(ValueError):
        u.parse_time(text)


# --- ids ----------------------------------------------------------------------------------


def test_new_id_is_the_creation_time_plus_four_characters() -> None:
    entry_id = u.new_id(MOMENT)
    assert len(entry_id) == u.ID_LENGTH == 20
    assert entry_id[:16] == "20261216-215806-"
    assert set(entry_id[16:]) <= set(ALPHABET)
    assert u.ID_PATTERN.fullmatch(entry_id)


def test_new_id_uses_the_wall_clock_of_the_moment_it_is_given() -> None:
    for zone in (timezone.utc, MST, timezone(timedelta(hours=9))):
        assert u.new_id(datetime(2027, 1, 2, 3, 4, 5, tzinfo=zone)).startswith("20270102-030405-")
    assert u.new_id(datetime(2027, 1, 2, 3, 4, 5)).startswith("20270102-030405-")


def test_new_ids_within_one_second_practically_never_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = []
    for step in range(2000):  # as 2000 computers would make them: each at its own moment of the same second
        monkeypatch.setattr(u, "_last_id", "")
        ids.append(u.new_id(MOMENT + timedelta(microseconds=step * 499)))
    # 32**4 suffixes: about two equal pairs are expected among 2000 draws, twenty would mean a broken generator.
    assert len(set(ids)) > 1980
    assert {character for entry_id in ids for character in entry_id[16:]} == set(ALPHABET)
    assert all(u.ID_PATTERN.fullmatch(entry_id) for entry_id in ids)


def test_ids_sort_by_time() -> None:
    ids = [u.new_id(MOMENT + timedelta(seconds=step)) for step in range(1000)]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_the_first_suffix_character_counts_32nds_of_the_second(monkeypatch: pytest.MonkeyPatch) -> None:
    for microsecond, character in ((0, "0"), (31_249, "0"), (31_250, "1"), (500_000, "g"), (968_750, "z"), (999_999, "z")):
        monkeypatch.setattr(u, "_last_id", "")
        assert u.new_id(MOMENT.replace(microsecond=microsecond))[16] == character
    monkeypatch.setattr(u, "_last_id", "")
    ids = [u.new_id(MOMENT + timedelta(milliseconds=40 * step)) for step in range(100)]  # 40 ms apart, over 4 seconds
    assert ids == sorted(ids) and len(set(ids)) == 100


def test_ids_one_process_makes_within_a_second_ascend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(u, "_last_id", "")
    ids = [u.new_id(MOMENT) for _ in range(32)]  # the same moment every time, as for a backdated batch
    assert ids == sorted(ids)
    assert [entry_id[16] for entry_id in ids] == list(ALPHABET)  # so they differ right after the time
    assert all(u.ID_PATTERN.fullmatch(entry_id) for entry_id in ids)

    monkeypatch.setattr(u, "_last_id", "")
    burst = [u.new_id(MOMENT) for _ in range(5)]  # uses the characters 0 to 4 ...
    after = [u.new_id(MOMENT.replace(microsecond=100_000)) for _ in range(3)]  # ... and 100 ms would be character 3
    assert [entry_id[16] for entry_id in burst + after] == list("01234567")
    assert u.new_id(MOMENT.replace(microsecond=900_000))[16] == "w"  # the clock is ahead again: its own character


def test_a_second_that_runs_out_of_characters_still_gets_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(u, "_last_id", "20261216-215806-zzzz")
    more = [u.new_id(MOMENT) for _ in range(50)]  # in no particular order from here on: the order is given up, not the ids
    assert all(u.ID_PATTERN.fullmatch(entry_id) and entry_id[16] == "z" for entry_id in more)
    assert u.new_id(MOMENT + timedelta(seconds=1))[:17] == "20261216-215807-0"  # the next second starts afresh


@pytest.mark.parametrize(
    "text",
    [
        "",
        "20261216-215806-k3f",  # too short
        "20261216-215806-k3f9a",  # too long
        "20261216-215806-K3F9",  # upper case
        "20261216-215806-i000",  # i, l, o and u are left out of the alphabet
        "20261216-215806-l000",
        "20261216-215806-o000",
        "20261216-215806-u000",
        "20261216_215806_k3f9",
        "2026-12-16T21:58:06",
        " 20261216-215806-k3f9",
        "٢٠٢٦١٢١٦-٢١٥٨٠٦-k3f9",  # digits, but not the ones an id is made of
    ],
)
def test_id_pattern_rejects_lookalikes(text: str) -> None:
    assert not u.ID_PATTERN.fullmatch(text)
    assert not u.is_entry_folder_name(text)


def test_month_of() -> None:
    assert u.month_of(ID) == "2026-12"
    assert u.month_of(u.folder_name(ID, "test-device")) == "2026-12"
    assert u.month_of(u.new_id(datetime(2027, 1, 31, 23, 59, 59))) == "2027-01"


# --- names --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("test-device", "test-device"),
        ("two words", "two-words"),
        ("  padded  ", "padded"),
        ("with_under_scores", "with_under_scores"),
        ("v1.2_final-run", "v1.2_final-run"),
        ("a/b\\c:d*e?f", "a-b-c-d-e-f"),
        ("tabs\tand\nnewlines", "tabs-and-newlines"),
        ("δ-scan λ=1550nm", "scan-1550nm"),
        ("naïve café", "na-ve-caf"),
        ("__init__", "init"),
        ("..hidden..", "hidden"),
        ("-_.mixed._-", "mixed"),
        ("测试", ""),
        ("🔬", ""),
        ("", ""),
        ("   ", ""),
        ("...", ""),
        ("___", ""),
        ("-", ""),
    ],
)
def test_slugify(name: str, slug: str) -> None:
    assert u.slugify(name) == slug


def test_slug_length_is_limited_and_never_ends_in_a_separator() -> None:
    assert u.slugify("x" * 100) == "x" * 40
    assert u.slugify("a" * 39 + " " + "b" * 10) == "a" * 39
    assert u.slugify("a" * 39 + "." + "b" * 10) == "a" * 39
    assert u.slugify("abcdefgh", max_length=3) == "abc"
    assert u.slugify("ab-cdefgh", max_length=3) == "ab"


def _arbitrary_names(count: int) -> list[str]:
    rng = random.Random(20261216)
    pool = string.ascii_letters + string.digits + "    ...___---/\\:*?\"<>|\t\n" + "δλµé测试🔬"
    return ["".join(rng.choices(pool, k=rng.randint(0, 90))) for _ in range(count)]


def test_slugs_and_folder_names_of_arbitrary_names_are_always_safe() -> None:
    for name in _arbitrary_names(500):
        slug = u.slugify(name)
        assert re.fullmatch(r"[A-Za-z0-9._-]{0,40}", slug), name
        assert slug == slug.strip("-._"), name
        assert u.slugify(slug) == slug, name
        folder = u.folder_name(ID, name)
        assert folder == (f"{ID}_{slug}" if slug else ID), name
        assert u.split_folder_name(folder) == (ID, slug), name
        u.check_portable(folder)


@pytest.mark.parametrize(
    "name",
    ["test-device", "with_under_scores", "a_b_c", "_leading", "trailing_", "two words", "δλ", "测试 scan_3", "", "   "],
)
def test_folder_name_round_trip(name: str) -> None:
    folder = u.folder_name(ID, name)
    assert folder[: u.ID_LENGTH] == ID
    assert u.split_folder_name(folder) == (ID, u.slugify(name))
    assert u.is_entry_folder_name(folder)


def test_folder_name_examples() -> None:
    assert u.folder_name(ID, "test device") == f"{ID}_test-device"
    assert u.folder_name(ID, "a_b_c") == f"{ID}_a_b_c"
    assert u.split_folder_name(f"{ID}_a_b_c") == (ID, "a_b_c")
    assert u.folder_name(ID, "x" * 100) == f"{ID}_{'x' * 40}"


@pytest.mark.parametrize("name", ["", "   ", "测试", "...", "_"])
def test_a_name_without_usable_characters_gives_the_bare_id(name: str) -> None:
    assert u.folder_name(ID, name) == ID
    assert u.folder_name(ID) == ID
    assert u.split_folder_name(ID) == (ID, "")


@pytest.mark.parametrize(
    "folder",
    [
        "",
        "notes",
        "2026-12",
        ".datman",
        "datman.json",
        ID[:-1],
        ID + "x",
        ID + "-slug",
        ID + " slug",
        ID.upper(),
        "x" + ID,
        f"draft_{ID}",
    ],
)
def test_split_folder_name_rejects_other_folders(folder: str) -> None:
    assert not u.is_entry_folder_name(folder)
    with pytest.raises(ValueError):
        u.split_folder_name(folder)


# --- tags and priority --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tags", "cleaned"),
    [
        (None, []),
        ("", []),
        ((), []),
        (" , ,", []),
        ("good", ["good"]),
        ("  good  ", ["good"]),
        ("b, a,,c ,", ["a", "b", "c"]),
        (["b", "a", "b"], ["a", "b"]),
        (["x,y", "y, z"], ["x", "y", "z"]),
        (("b", "a"), ["a", "b"]),
        ({"only"}, ["only"]),
        ("to do", ["to do"]),
        (["b", "A", "a", "B"], ["A", "B", "a", "b"]),
        ("trailing newline\n", ["trailing newline"]),
        ("a,\n b", ["a", "b"]),
        ("λ=1550, 测试", ["λ=1550", "测试"]),
    ],
)
def test_clean_tags(tags: Any, cleaned: list[str]) -> None:
    assert u.clean_tags(tags) == cleaned


def test_clean_tags_accepts_any_iterable_and_returns_a_new_list() -> None:
    given = ["b", "a"]
    assert u.clean_tags(tag for tag in given) == ["a", "b"]
    assert u.clean_tags(given) is not given
    assert given == ["b", "a"]


@pytest.mark.parametrize("tags", [5, [1], ["a", None], [b"a"], [["nested"]], 2.5])
def test_a_tag_must_be_text(tags: Any) -> None:
    with pytest.raises(TypeError):
        u.clean_tags(tags)


@pytest.mark.parametrize("tags", ["a\nb", "a\rb", ["ok", "two\nlines"], "fine, not\r\nfine"])
def test_a_tag_cannot_span_lines(tags: Any) -> None:
    with pytest.raises(ValueError):
        u.clean_tags(tags)


@pytest.mark.parametrize("level", [0, 1, -1, 7, -100])
def test_clean_priority_keeps_whole_numbers(level: int) -> None:
    assert u.clean_priority(level) == level
    assert type(u.clean_priority(level)) is int


@pytest.mark.parametrize("level", [np.int64(2), np.int8(-1), np.uint16(3), np.intp(0)])
def test_clean_priority_accepts_numpy_integers(level: Any) -> None:
    cleaned = u.clean_priority(level)
    assert cleaned == int(level)
    assert type(cleaned) is int


@pytest.mark.parametrize(
    "level", [True, False, np.True_, np.False_, 1.0, 1.5, np.float64(1.0), "1", None, [1], (1,), float("nan")]
)
def test_clean_priority_rejects_everything_else(level: Any) -> None:
    with pytest.raises(TypeError):
        u.clean_priority(level)


# --- portable paths -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "scan.csv",
        "sub/dir/scan.csv",
        "a b/c d.txt",
        ".hidden",
        "no_extension",
        "v1.2/result.tar.gz",
        "数据/扫描 λ=1550.csv",
        "console.txt",
        "com10.txt",
        "nul_values.csv",
        "auxiliary/lpt.dat",
        "it's (fine) [really] {yes} #1 & 100% = ok!.txt",
        "x" * 200,
    ],
)
def test_check_portable_accepts(path: str) -> None:
    u.check_portable(path)


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "/",
        "/abs/scan.csv",
        "C:/abs/scan.csv",
        "C:\\abs\\scan.csv",
        "//server/share/scan.csv",
        "\\\\server\\share\\scan.csv",
        "..",
        "../scan.csv",
        "sub/../scan.csv",
        "sub/..",
        "sub\\scan.csv",
    ],
)
def test_check_portable_wants_a_relative_posix_path_inside_the_entry(path: str) -> None:
    with pytest.raises(ValueError):
        u.check_portable(path)


@pytest.mark.parametrize(
    "path",
    ["CON", "con", "nul.txt", "Prn.tar.gz", "COM1", "com9.log", "lpt1", "LPT9.dat", "data/aux.csv", "sub/NUL/scan.csv"],
)
def test_check_portable_rejects_names_windows_reserves(path: str) -> None:
    with pytest.raises(ValueError):
        u.check_portable(path)


@pytest.mark.parametrize("path", ["name.", "name ", "name. ", "dir./scan.csv", "dir /scan.csv", "scan.csv ", "...", " "])
def test_check_portable_rejects_a_trailing_dot_or_space(path: str) -> None:
    with pytest.raises(ValueError):
        u.check_portable(path)


@pytest.mark.parametrize("character", list('<>:"|?*\\') + ["\x00", "\x01", "\t", "\n", "\r", "\x1f"])
def test_check_portable_rejects_characters_windows_refuses(character: str) -> None:
    for path in (f"sc{character}an.csv", f"sub/sc{character}an/scan.csv"):
        with pytest.raises(ValueError):
            u.check_portable(path)


def test_check_portable_names_the_part_that_is_wrong() -> None:
    with pytest.raises(ValueError, match=re.escape("'what?'")):
        u.check_portable("fine/what?/scan.csv")


# --- small helpers ------------------------------------------------------------------------


def test_whoami_gives_a_user_and_a_host() -> None:
    user, host = u.whoami()
    assert isinstance(user, str) and user
    assert isinstance(host, str) and host


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 B"),
        (1, "1 B"),
        (1023, "1023 B"),
        (1024, "1.0 kB"),
        (1536, "1.5 kB"),
        (18234, "17.8 kB"),
        (1024**2, "1.0 MB"),
        (5 * 1024**3, "5.0 GB"),
        (3 * 1024**4, "3.0 TB"),
        (2048 * 1024**4, "2048.0 TB"),
    ],
)
def test_human_size(size: int, text: str) -> None:
    assert u.human_size(size) == text


def test_errors_share_one_base_and_lookups_are_lookup_errors() -> None:
    kinds = [
        errors.ConfigError,
        errors.NotARootError,
        errors.RemoteUnavailable,
        errors.EntryNotFound,
        errors.AmbiguousId,
        errors.SealedError,
        errors.IntegrityError,
        errors.ConflictError,
    ]
    assert all(issubclass(kind, errors.DatmanError) for kind in kinds)
    assert issubclass(errors.EntryNotFound, LookupError)
    assert issubclass(errors.AmbiguousId, LookupError)


# --- to_jsonable --------------------------------------------------------------------------


class Colour(Enum):
    RED = "red"


class Level(IntEnum):
    HIGH = 3


class Mode(str, Enum):  # the usual way to write a text enum
    TE = "te"


class Box(Enum):
    UNIT = (1.0, 2.0)


@dataclasses.dataclass
class Lockin:
    time_constant_s: float
    harmonics: tuple[int, ...] = (1, 2)


@dataclasses.dataclass
class Setup:
    name: str
    lockin: Lockin
    mode: Mode = Mode.TE
    trace: Any = None
    handle: Any = None


class Instrument:
    def __str__(self) -> str:
        return "Keithley 2400 at GPIB0::24"


class Chatty:
    def __str__(self) -> str:
        return "x" * 5000


class TensorLike:
    """Like a torch tensor: `size` is a method, not a number."""

    def size(self) -> tuple[int, ...]:
        return (2,)

    def tolist(self) -> list[float]:
        return [1.0, 2.0]


class QuantityLike:
    """Like a pint quantity with a plain number inside: it has `tolist`, which then refuses."""

    def tolist(self) -> list[float]:
        raise AttributeError("Magnitude 'float' does not support tolist.")

    def __str__(self) -> str:
        return "1550.0 nanometer"


def assert_plain_json(value: Any) -> None:
    """Only what JSON itself has, in exactly the built-in types."""
    if type(value) is dict:
        for key, item in value.items():
            assert type(key) is str, key
            assert_plain_json(item)
    elif type(value) is list:
        for item in value:
            assert_plain_json(item)
    elif type(value) is float:
        assert math.isfinite(value)
    else:
        assert value is None or type(value) in (str, int, bool), repr(value)


@pytest.mark.parametrize("value", [None, True, False, 0, -3, 2**70, 1.5, -0.25, "", "text", "δλ 测试 🔬"])
def test_plain_values_pass_through(value: Any) -> None:
    result = u.to_jsonable(value)
    assert result == value
    assert type(result) is type(value)


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), float("-inf"), np.nan, np.float64("inf"), np.float32("-inf"), np.float32("nan")]
)
def test_non_finite_floats_become_null(value: Any) -> None:
    assert u.to_jsonable(value) is None


def test_non_finite_floats_become_null_wherever_they_hide() -> None:
    assert u.to_jsonable({"a": [1.0, float("nan")], "b": (float("inf"),)}) == {"a": [1.0, None], "b": [None]}
    assert u.to_jsonable(np.array([1.0, np.nan, np.inf])) == [1.0, None, None]
    assert u.to_jsonable(complex(float("nan"), 2)) == {"re": None, "im": 2.0}


@pytest.mark.parametrize("value", [1 + 2j, np.complex128(1 + 2j), np.complex64(1 + 2j)])
def test_complex_numbers_become_re_and_im(value: Any) -> None:
    assert u.to_jsonable(value) == {"re": 1.0, "im": 2.0}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (np.int64(3), 3),
        (np.int8(-3), -3),
        (np.uint8(255), 255),
        (np.float64(0.1), 0.1),
        (np.float32(0.5), 0.5),
        (np.bool_(True), True),
        (np.bool_(False), False),
        (np.str_("text"), "text"),
    ],
)
def test_numpy_scalars_become_python_values(value: Any, expected: Any) -> None:
    result = u.to_jsonable(value)
    assert result == expected
    assert type(result) is type(expected)


def test_numpy_arrays_become_lists() -> None:
    assert u.to_jsonable(np.arange(6).reshape(2, 3)) == [[0, 1, 2], [3, 4, 5]]
    assert u.to_jsonable(np.array([0.5, 1.5])) == [0.5, 1.5]
    assert u.to_jsonable(np.array([True, False])) == [True, False]
    assert u.to_jsonable(np.array(["a", "b"])) == ["a", "b"]
    assert u.to_jsonable(np.array([1 + 2j])) == [{"re": 1.0, "im": 2.0}]
    assert u.to_jsonable(np.array(7)) == 7
    assert u.to_jsonable(np.array([])) == []
    assert_plain_json(u.to_jsonable(np.linspace(0, 1, 11, dtype=np.float32)))


def test_an_array_up_to_the_limit_is_kept() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert u.to_jsonable(np.zeros(u.MAX_META_ARRAY)) == [0.0] * u.MAX_META_ARRAY


def test_an_oversized_array_becomes_a_remark_with_a_warning() -> None:
    with pytest.warns(UserWarning, match="too large"):
        result = u.to_jsonable({"points": 41, "trace": np.zeros((u.MAX_META_ARRAY + 1, 2))})
    assert result["points"] == 41
    assert isinstance(result["trace"], str)
    assert f"({u.MAX_META_ARRAY + 1}, 2)" in result["trace"]
    assert "float64" in result["trace"]
    u.canonical_json(result)


def test_tuples_become_lists() -> None:
    assert u.to_jsonable((1, "a", (2.5, None))) == [1, "a", [2.5, None]]
    assert u.to_jsonable({"shape": (3, 4)}) == {"shape": [3, 4]}


def test_sets_become_lists_in_an_order_that_does_not_depend_on_the_set() -> None:
    assert u.to_jsonable({3, 1, 2}) == [1, 2, 3]
    assert u.to_jsonable(frozenset({"b", "a"})) == ["a", "b"]
    assert u.to_jsonable({(2, "b"), (1, "a")}) == [[1, "a"], [2, "b"]]
    items = [1, "a", None, 2.5, (1, 2), "δ", 10, 9, 100, float("nan")]
    forwards, backwards = u.to_jsonable(set(items)), u.to_jsonable(set(reversed(items)))
    assert forwards == backwards
    assert len(forwards) == len(items)
    assert_plain_json(forwards)


def test_keys_become_text() -> None:
    result = u.to_jsonable({1: "a", 2.5: "b", None: "c", (1, 2): "d", False: "e", "plain": "f"})
    assert result == {"1": "a", "2.5": "b", "None": "c", "(1, 2)": "d", "False": "e", "plain": "f"}
    assert u.to_jsonable({10: {9: "deep"}}) == {"10": {"9": "deep"}}


def test_dates_and_times_become_iso_text() -> None:
    assert u.to_jsonable(MOMENT) == "2026-12-16T21:58:06-07:00"
    assert u.to_jsonable(datetime(2026, 12, 16, 21, 58, 6, 500_000)) == "2026-12-16T21:58:06.500000"
    assert u.to_jsonable(date(2026, 12, 16)) == "2026-12-16"


def test_paths_become_posix_text() -> None:
    assert u.to_jsonable(PureWindowsPath("C:\\data\\scan.csv")) == "C:/data/scan.csv"
    assert u.to_jsonable(PurePosixPath("/data/scan.csv")) == "/data/scan.csv"
    assert u.to_jsonable(Path("sub") / "scan.csv") == "sub/scan.csv"


def test_enums_become_their_values() -> None:
    assert u.to_jsonable(Colour.RED) == "red"
    assert u.to_jsonable(Box.UNIT) == [1.0, 2.0]
    assert u.to_jsonable(Level.HIGH) == 3
    assert type(u.to_jsonable(Level.HIGH)) is int
    assert u.to_jsonable(Mode.TE) == "te"
    assert type(u.to_jsonable(Mode.TE)) is str
    assert u.to_jsonable({"mode": Mode.TE, "levels": [Level.HIGH]}) == {"mode": "te", "levels": [3]}


def test_dataclasses_become_mappings() -> None:
    setup = Setup("rig", Lockin(0.3), trace=np.array([1.0, 2.0]))
    assert u.to_jsonable(setup) == {
        "name": "rig",
        "lockin": {"time_constant_s": 0.3, "harmonics": [1, 2]},
        "mode": "te",
        "trace": [1.0, 2.0],
        "handle": None,
    }
    assert u.to_jsonable({"setups": [setup]})["setups"][0]["lockin"]["time_constant_s"] == 0.3


def test_a_dataclass_may_hold_things_that_cannot_be_copied() -> None:
    result = u.to_jsonable(Setup("rig", Lockin(0.3), handle=threading.Lock()))
    assert result["name"] == "rig"
    assert isinstance(result["handle"], str)
    assert_plain_json(result)


def test_unknown_objects_become_their_text() -> None:
    assert u.to_jsonable(Instrument()) == "Keithley 2400 at GPIB0::24"
    assert u.to_jsonable({"source": Instrument()}) == {"source": "Keithley 2400 at GPIB0::24"}
    assert u.to_jsonable(timedelta(seconds=90)) == "0:01:30"
    assert u.to_jsonable(b"\x00raw") == str(b"\x00raw")
    for value in (object(), Setup, len, lambda: None, range(3), threading.Lock()):
        assert type(u.to_jsonable(value)) is str


def test_the_text_of_an_unknown_object_is_cut_but_real_text_is_not() -> None:
    assert u.to_jsonable(Chatty()) == "x" * 1000 + "..."
    assert u.to_jsonable("x" * 5000) == "x" * 5000


def test_array_lookalikes_do_not_raise() -> None:
    assert u.to_jsonable(TensorLike()) == [1.0, 2.0]
    assert u.to_jsonable(QuantityLike()) == "1550.0 nanometer"
    assert u.to_jsonable({"wavelength": QuantityLike(), "weights": TensorLike()}) == {
        "wavelength": "1550.0 nanometer",
        "weights": [1.0, 2.0],
    }


def test_pandas_values() -> None:
    pd = pytest.importorskip("pandas")
    assert u.to_jsonable(pd.Timestamp("2026-12-16T21:58:06")) == "2026-12-16T21:58:06"
    assert u.to_jsonable(pd.Series([1, 2, 3])) == [1, 2, 3]
    assert_plain_json(u.to_jsonable({"frame": pd.DataFrame({"a": [1.0, None]}), "missing": pd.NA, "never": pd.NaT}))


def _everything() -> dict[Any, Any]:
    return {
        "none": None,
        "flags": (True, False),
        "numbers": [0, -1, 2**70, 0.1, 1e-300, 1.7976931348623157e308, -0.0, float("nan"), float("-inf")],
        "text": ["", "plain", "δλ 测试 🔬", 'quote " backslash \\ tab \t newline \n', "line\u2028separator"],
        "complex": [1 + 2j, np.complex64(3 - 4j), complex(float("inf"), 0)],
        "numpy": [np.int64(3), np.float32(0.5), np.bool_(True), np.str_("s"), np.arange(4).reshape(2, 2), np.array(2.5)],
        "sets": [{3, 1, 2}, frozenset({"b", "a"}), {1, "a", None, (1, 2)}],
        "times": [MOMENT, date(2026, 12, 16), timedelta(seconds=1)],
        "paths": [Path("a/b"), PureWindowsPath("C:\\x\\y")],
        "enums": [Colour.RED, Level.HIGH, Mode.TE, Box.UNIT],
        "dataclass": Setup("rig", Lockin(0.3), handle=threading.Lock()),
        "objects": [Instrument(), Chatty(), TensorLike(), QuantityLike(), object(), b"bytes", range(3)],
        "nested": {"a": {"b": {"c": [{"d": ({"e": np.float64("nan")},)}]}}},
        1: "integer key",
        2.5: "float key",
        None: "null key",
        (1, 2): "tuple key",
        10: {9: "keys that sort differently as numbers and as text"},
    }


def test_the_result_is_always_plain_json() -> None:
    plain = u.to_jsonable(_everything())
    assert_plain_json(plain)
    assert json.loads(u.canonical_json(plain)) == plain
    assert json.loads(u.dump_json(plain)) == plain
    assert u.to_jsonable(plain) == plain


def test_the_result_seals_the_same_after_being_written_and_read() -> None:
    plain = u.to_jsonable(_everything())
    assert u.seal_of(json.loads(u.dump_json(plain))) == u.seal_of(plain)
    assert u.canonical_json(json.loads(u.canonical_json(plain))) == u.canonical_json(plain)


def test_to_jsonable_leaves_its_input_alone() -> None:
    given = {"tags": {"b", "a"}, "shape": (1, 2), "nested": {"list": [1, (2, 3)], "array": np.arange(3)}}
    before = copy.deepcopy(given)
    u.to_jsonable(given)
    assert given["tags"] == before["tags"]
    assert given["shape"] == before["shape"]
    assert given["nested"]["list"] == before["nested"]["list"]
    assert isinstance(given["nested"]["array"], np.ndarray)


# --- JSON text and seals ------------------------------------------------------------------


def test_canonical_json_is_sorted_compact_utf8() -> None:
    assert u.canonical_json({"b": [1, 2.5, None, True], "a": {"δ": "测试"}}) == '{"a":{"δ":"测试"},"b":[1,2.5,null,true]}'.encode()
    assert u.canonical_json({"b": 1, "a": 2}) == u.canonical_json({"a": 2, "b": 1})
    assert isinstance(u.canonical_json({}), bytes)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), {"a": [float("-inf")]}])
def test_json_text_refuses_non_finite_numbers(value: Any) -> None:
    with pytest.raises(ValueError):
        u.canonical_json(value)
    with pytest.raises(ValueError):
        u.dump_json(value)


def test_dump_json_is_readable_and_ends_with_a_newline() -> None:
    assert u.dump_json({"name": "δ-scan", "meta": {"points": 41}}) == (
        '{\n  "name": "δ-scan",\n  "meta": {\n    "points": 41\n  }\n}\n'
    )
    assert list(json.loads(u.dump_json({"z": 1, "a": 2}))) == ["z", "a"]  # the order given is the order written


def test_json_files_round_trip(tmp_path: Path) -> None:
    record = {"name": "δ-scan 测试 🔬", "values": [0.1, 1e-300, -0.0, 2**70], "nested": {"empty": {}, "none": None}}
    path = tmp_path / "entry.json"
    u.write_atomic(path, u.dump_json(record))
    assert u.read_json(path) == record
    assert u.read_json(str(path)) == record
    assert path.read_bytes().endswith(b"}\n")
    assert b"\r" not in path.read_bytes()


def _record() -> dict[str, Any]:
    return {
        "datman": 1,
        "id": ID,
        "name": "δ-scan 测试 🔬",
        "project": "exp-cavity_scan",
        "created": "2026-12-16T21:58:06-07:00",
        "sealed": "2026-12-16T22:00:31-07:00",
        "author": "Ruiheng Yin",
        "host": "XIAOXIN",
        "tags": ["manual"],
        "priority": 0,
        "notes": 'tuned by hand\nsecond line with "quotes", a \\ and a \u2028 separator',
        "meta": {
            "lockin": {"time_constant_s": 0.3},
            "points": 41,
            "floats": [0.1, 1 / 3, 1e-7, 1e22, 5e-324, 1.7976931348623157e308, -0.0, 2.5e-10, 123456789.123456789],
            "big": 2**64 + 1,
            "nothing": None,
            "combining": "e\u0301 é",
        },
        "source": {"repo": None, "dirty": True},
        "preview": None,
        "files": {"data/scan.csv": {"size": 18234, "sha256": "ab" * 32}},
    }


def test_seal_is_the_sha256_of_the_canonical_record() -> None:
    assert u.seal_of({"b": 1, "a": "é"}) == "sha256:" + hashlib.sha256('{"a":"é","b":1}'.encode()).hexdigest()
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", u.seal_of(_record()))


def test_seal_ignores_the_seal_field_itself() -> None:
    record = _record()
    seal = u.seal_of(record)
    record["seal"] = seal
    assert u.seal_of(record) == seal
    record["seal"] = "sha256:" + "0" * 64
    assert u.seal_of(record) == seal
    assert "seal" in record  # and the record is left as it was


def test_seal_does_not_depend_on_key_order() -> None:
    record = _record()
    shuffled = {key: record[key] for key in reversed(list(record))}
    shuffled["meta"] = {key: record["meta"][key] for key in sorted(record["meta"], reverse=True)}
    assert list(shuffled) != list(record)
    assert u.seal_of(shuffled) == u.seal_of(record)


def test_seal_survives_being_written_and_read(tmp_path: Path) -> None:
    record = _record()
    record["seal"] = u.seal_of(record)
    path = tmp_path / "entry.json"
    u.write_atomic(path, u.dump_json(record))
    stored = u.read_json(path)
    assert stored == record
    assert u.seal_of(stored) == stored["seal"]
    assert u.seal_of(json.loads(json.dumps(record, ensure_ascii=True))) == record["seal"]  # however it is escaped


@pytest.mark.parametrize(
    "change",
    [
        lambda record: record.update(name="other"),
        lambda record: record.update(priority=1),
        lambda record: record["tags"].append("good"),
        lambda record: record["meta"]["lockin"].update(time_constant_s=0.30000000000000004),
        lambda record: record["meta"].update(points=41.0),
        lambda record: record["files"]["data/scan.csv"].update(size=18235),
        lambda record: record["files"]["data/scan.csv"].update(sha256="ac" * 32),
        lambda record: record["files"].update({"data/extra.csv": {"size": 0, "sha256": "00" * 32}}),
        lambda record: record.pop("preview"),
        lambda record: record.update(notes=record["notes"] + " "),
    ],
)
def test_seal_changes_with_any_change_to_the_record(change: Callable[[dict[str, Any]], Any]) -> None:
    record = _record()
    before = u.seal_of(record)
    change(record)
    assert u.seal_of(record) != before


# --- flatten and dig ----------------------------------------------------------------------


def test_flatten() -> None:
    assert u.flatten({"a": {"b": 1}}) == {"a.b": 1}
    assert u.flatten({}) == {}
    assert u.flatten({"lockin": {"time_constant_s": 0.3, "filter": {"order": 4}}, "points": 41}) == {
        "lockin.time_constant_s": 0.3,
        "lockin.filter.order": 4,
        "points": 41,
    }
    assert u.flatten({"a": {"b": 1}}, prefix="meta.") == {"meta.a.b": 1}


def test_flatten_keeps_lists_and_empty_mappings_as_values() -> None:
    assert u.flatten({"sweep": [1, {"x": 2}], "empty": {}, "nothing": None, "deep": {"empty": {}}}) == {
        "sweep": [1, {"x": 2}],
        "empty": {},
        "nothing": None,
        "deep.empty": {},
    }
    assert u.flatten({1: {2: "numbers as keys"}}) == {"1.2": "numbers as keys"}


META: dict[str, Any] = {
    "lockin": {"time_constant_s": 0.3, "filter": {"order": 4}},
    "sweep": [{"start": 1.0}, {"start": 2.0}],
    "shape": (3, 4),
    "zero": 0,
    "empty": "",
    "off": False,
    "nothing": None,
    "a.b": "literal",
    "a": {"b": "nested"},
}


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("lockin.time_constant_s", 0.3),
        ("lockin.filter.order", 4),
        ("lockin.filter", {"order": 4}),
        ("sweep.1.start", 2.0),
        ("sweep.0", {"start": 1.0}),
        ("shape.1", 4),
        ("zero", 0),
        ("empty", ""),
        ("off", False),
        ("nothing", None),
        ("a.b", "literal"),
    ],
)
def test_dig_finds(path: str, value: Any) -> None:
    assert u.dig(META, path, default="missing") == value


@pytest.mark.parametrize(
    "path",
    [
        "missing",
        "lockin.missing",
        "lockin.time_constant_s.deeper",
        "sweep.2",
        "sweep.-1",
        "sweep.start",
        "sweep.1.5",
        "sweep.²",
        "shape.x",
        "zero.0",
        "",
        ".",
        "lockin.",
        ".lockin",
    ],
)
def test_dig_gives_the_default_for_what_is_not_there(path: str) -> None:
    assert u.dig(META, path) is None
    assert u.dig(META, path, default="missing") == "missing"


def test_dig_reads_back_what_flatten_wrote() -> None:
    meta = {"lockin": {"time_constant_s": 0.3, "filter": {"order": 4, "slope": None}}, "points": 41, "empty": {}}
    for path, value in u.flatten(meta).items():
        assert u.dig(meta, path, default="missing") == value


# --- hashing ------------------------------------------------------------------------------


def test_hash_file(tmp_path: Path) -> None:
    path = tmp_path / "scan.bin"
    path.write_bytes(b"abc")
    assert u.hash_file(path) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert u.hash_file(str(path)) == u.hash_file(path)
    path.write_bytes(b"")
    assert u.hash_file(path) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    content = random.Random(1).randbytes(3 * u.CHUNK + 17)
    path.write_bytes(content)
    assert u.hash_file(path) == hashlib.sha256(content).hexdigest()


# --- careful filesystem operations --------------------------------------------------------


def _is_readonly(path: Path) -> bool:
    return not os.stat(path).st_mode & stat.S_IWUSR


def _leftovers(folder: Path) -> list[str]:
    return sorted(name for name in os.listdir(folder) if name.endswith(".tmp"))


def test_retry_tries_again_on_permission_errors() -> None:
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("held by a virus scanner")
        return "done"

    assert u.retry(flaky, delay=0) == "done"
    assert len(calls) == 3


def test_retry_gives_up_after_the_last_attempt() -> None:
    calls: list[int] = []

    def locked() -> None:
        calls.append(1)
        raise PermissionError("still held")

    with pytest.raises(PermissionError, match="still held"):
        u.retry(locked, attempts=4, delay=0)
    assert len(calls) == 4


def test_retry_does_not_repeat_other_errors() -> None:
    calls: list[int] = []

    def missing() -> None:
        calls.append(1)
        raise FileNotFoundError("gone")

    with pytest.raises(FileNotFoundError):
        u.retry(missing, delay=0)
    assert len(calls) == 1


def test_readonly_and_writable(tmp_path: Path) -> None:
    path = tmp_path / "entry.json"
    path.write_text("sealed", encoding="utf-8")
    u.set_readonly(path)
    assert _is_readonly(path)
    if not IS_ROOT:
        with pytest.raises(PermissionError):
            path.write_text("changed", encoding="utf-8")
    assert path.read_text(encoding="utf-8") == "sealed"
    u.set_readonly(path)  # twice is fine
    u.set_writable(path)
    assert not _is_readonly(path)
    path.write_text("changed", encoding="utf-8")
    assert path.read_text(encoding="utf-8") == "changed"


def test_write_atomic_creates_a_file(tmp_path: Path) -> None:
    u.write_atomic(tmp_path / "text.json", "δ line one\nline two\n")
    u.write_atomic(str(tmp_path / "bytes.bin"), b"\x00\x01\r\n\xff")
    assert (tmp_path / "text.json").read_bytes() == "δ line one\nline two\n".encode()  # no translation of line ends
    assert (tmp_path / "bytes.bin").read_bytes() == b"\x00\x01\r\n\xff"
    assert sorted(os.listdir(tmp_path)) == ["bytes.bin", "text.json"]


def test_write_atomic_replaces_a_file(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    u.write_atomic(path, "first version, which is the longer one\n")
    u.write_atomic(path, "second\n")
    assert path.read_text(encoding="utf-8") == "second\n"
    assert os.listdir(tmp_path) == ["journal.jsonl"]


def test_write_atomic_replaces_a_readonly_file(tmp_path: Path) -> None:
    path = tmp_path / "entry.json"
    path.write_text("old", encoding="utf-8")
    u.set_readonly(path)
    u.write_atomic(path, "new")
    assert path.read_text(encoding="utf-8") == "new"
    assert os.listdir(tmp_path) == ["entry.json"]


def test_write_atomic_leaves_the_old_file_when_it_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "entry.json"
    path.write_text("old", encoding="utf-8")

    def fail(source: Any, target: Any) -> None:
        raise OSError("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="the disk is full"):
            u.write_atomic(path, "new")
    assert path.read_text(encoding="utf-8") == "old"
    assert os.listdir(tmp_path) == ["entry.json"]


def test_write_atomic_into_a_missing_folder_fails_cleanly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        u.write_atomic(tmp_path / "missing" / "entry.json", "text")
    assert os.listdir(tmp_path) == []


def test_write_atomic_many_times_leaves_no_temporary_files(tmp_path: Path) -> None:
    for step in range(50):
        u.write_atomic(tmp_path / f"file-{step % 5}.json", f"{step}\n")
    assert _leftovers(tmp_path) == []
    assert len(os.listdir(tmp_path)) == 5


def test_append_line_writes_one_line_at_a_time(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    u.append_line(path, '{"note": "first"}')
    u.append_line(str(path), '{"note": "δ second"}\n')  # a newline that is already there is not doubled
    u.append_line(path, '{"note": "third"}\n\n')
    assert path.read_bytes() == '{"note": "first"}\n{"note": "δ second"}\n{"note": "third"}\n'.encode()


def test_append_line_repairs_a_missing_final_newline(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    path.write_bytes(b'{"note": "complete"}\n{"note": "torn off in the mi')
    u.append_line(path, '{"note": "next"}')
    assert path.read_bytes() == b'{"note": "complete"}\n{"note": "torn off in the mi\n{"note": "next"}\n'
    u.append_line(path, '{"note": "last"}')
    assert path.read_bytes().count(b"\n") == 4
    assert b"\n\n" not in path.read_bytes()


def test_append_line_to_an_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    path.write_bytes(b"")
    u.append_line(path, "line")
    assert path.read_bytes() == b"line\n"


def test_append_line_keeps_everything_over_many_appends(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    lines = [json.dumps({"step": step, "note": "测" * (step % 7)}, ensure_ascii=False) for step in range(200)]
    for line in lines:
        u.append_line(path, line)
    assert path.read_text(encoding="utf-8") == "".join(line + "\n" for line in lines)
    assert b"\r" not in path.read_bytes()


def test_copy_file_reports_size_and_hash_and_keeps_the_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(u, "CHUNK", 7)  # several chunks without a large file
    content = random.Random(2).randbytes(1000)
    source, target = tmp_path / "scan.bin", tmp_path / "copy" / "deep" / "scan.bin"
    source.write_bytes(content)
    os.utime(source, (1_000_000_000, 1_000_000_000))
    assert u.copy_file(source, target) == (1000, hashlib.sha256(content).hexdigest())
    assert target.read_bytes() == content
    assert os.stat(target).st_mtime == os.stat(source).st_mtime == 1_000_000_000
    assert source.read_bytes() == content


def test_copy_file_of_an_empty_file(tmp_path: Path) -> None:
    source = tmp_path / "empty.csv"
    source.write_bytes(b"")
    assert u.copy_file(str(source), str(tmp_path / "copy.csv")) == (0, hashlib.sha256(b"").hexdigest())
    assert (tmp_path / "copy.csv").read_bytes() == b""


def test_copy_file_agrees_with_hash_file(tmp_path: Path) -> None:
    source = tmp_path / "scan.bin"
    source.write_bytes(random.Random(3).randbytes(2 * u.CHUNK + 5))
    size, digest = u.copy_file(source, tmp_path / "copy.bin")
    assert size == 2 * u.CHUNK + 5
    assert digest == u.hash_file(source) == u.hash_file(tmp_path / "copy.bin")


def test_copy_file_without_a_source_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        u.copy_file(tmp_path / "missing.csv", tmp_path / "copy.csv")


def _tree(folder: Path, names: list[str]) -> None:
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")


def test_walk_files_lists_every_file_sorted_by_relative_path(tmp_path: Path) -> None:
    names = [
        "preview.png",
        "entry.json",
        "data/scan.csv",
        "data/Zeta.csv",
        "data/a.b",
        "data/a/b.csv",
        "data/a/deeper/still/c.csv",
        "data/a-b.csv",
        "data/测试.csv",
        "data/10.csv",
        "data/9.csv",
    ]
    _tree(tmp_path, names)
    (tmp_path / "data" / "empty folder").mkdir()
    found = u.walk_files(tmp_path)
    assert [name for name, _path in found] == sorted(names)
    assert all(path == tmp_path / name and path.is_file() for name, path in found)
    assert u.walk_files(str(tmp_path)) == found


def test_walk_files_of_an_empty_or_missing_folder(tmp_path: Path) -> None:
    assert u.walk_files(tmp_path) == []
    assert u.walk_files(tmp_path / "missing") == []


def test_remove_tree_deletes_readonly_files_too(tmp_path: Path) -> None:
    folder = tmp_path / "entry"
    _tree(folder, ["entry.json", "data/scan.csv", "data/deep/er/raw.bin"])
    for _name, path in u.walk_files(folder):
        u.set_readonly(path)
    (folder / "journal.jsonl").write_text("", encoding="utf-8")
    u.remove_tree(folder)
    assert not folder.exists()
    assert os.listdir(tmp_path) == []


# --- added with the review of the data-safety paths ----------------------------------------


def test_copy_file_never_overwrites(tmp_path: Path) -> None:
    source, target = tmp_path / "new.bin", tmp_path / "kept.bin"
    source.write_bytes(b"new")
    target.write_bytes(b"kept")
    with pytest.raises(FileExistsError):
        u.copy_file(source, target)
    with pytest.raises(FileExistsError):
        u.copy_file(source, source)  # onto itself: this would otherwise empty the file
    assert target.read_bytes() == b"kept" and source.read_bytes() == b"new"


def test_copy_file_makes_a_missing_folder_but_asks_for_none_that_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "scan.bin"
    source.write_bytes(b"scan")
    u.copy_file(source, tmp_path / "a" / "b" / "one.bin")
    monkeypatch.setattr(Path, "mkdir", lambda *_arguments, **_options: pytest.fail("the folder is there already"))
    u.copy_file(source, tmp_path / "a" / "b" / "two.bin")
    assert (tmp_path / "a" / "b" / "two.bin").read_bytes() == b"scan"


def test_walk_files_leaves_out_what_the_system_adds(tmp_path: Path) -> None:
    for name in ("data/scan.csv", "data/Thumbs.db", "desktop.ini", "data/sub/.DS_Store", "data/thumbs.db.csv"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    assert [name for name, _path in u.walk_files(tmp_path)] == ["data/scan.csv", "data/thumbs.db.csv"]


def test_text_that_is_not_valid_unicode_is_made_storable() -> None:
    plain = u.to_jsonable({"half\ud800": "pair\udfff", "fine": "Ta₂O₅ 测试"})
    assert plain == {"half?": "pair?", "fine": "Ta₂O₅ 测试"}
    u.canonical_json(plain)  # which is what sealing needs


def test_a_container_that_holds_itself_ends_as_text() -> None:
    loop: list[Any] = [1]
    loop.append(loop)
    knot: dict[str, Any] = {"n": 1}
    knot["self"] = knot
    for plain in (u.to_jsonable(loop), u.to_jsonable(knot)):
        assert "..." in u.canonical_json(plain).decode()


def test_an_object_that_cannot_describe_itself_is_named_by_its_type() -> None:
    class Mute:
        def __str__(self) -> str:
            raise RuntimeError("no words")

    assert u.to_jsonable({"device": Mute()}) == {"device": "<Mute>"}


# --- paths as people are shown them --------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="only on Windows is a backslash a separator")
@pytest.mark.parametrize(
    ("path", "text"),
    [
        (PureWindowsPath(r"D:\Data-Storage\exp-cavity_scan\2026-12"), "D:/Data-Storage/exp-cavity_scan/2026-12"),
        (r"\\server\share\Data-Storage", "//server/share/Data-Storage"),
        ("D:/already/fine", "D:/already/fine"),
        ("relative\\folder", "relative/folder"),
        ("\\\\?\\D:\\a path\\that Windows takes literally", "\\\\?\\D:\\a path\\that Windows takes literally"),
    ],
)
def test_a_path_is_shown_in_the_form_every_shell_takes_back(path: Any, text: str) -> None:
    """Git Bash removes the backslashes of a pasted path; PowerShell and the Explorer take forward slashes as well."""
    assert u.shown(path) == text


def test_a_shown_path_still_names_the_same_place(tmp_path: Path) -> None:
    folder = tmp_path / "exp-cavity_scan" / "2026-12"
    folder.mkdir(parents=True)
    assert Path(u.shown(folder)) == folder and Path(u.shown(folder)).is_dir()
