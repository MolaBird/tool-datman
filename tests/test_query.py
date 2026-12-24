"""Filtering, ordering and the `Entries` list, exercised on stand-in entries."""

from __future__ import annotations

import random
import sys
import tempfile
import webbrowser
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from datman import display, query
from datman.errors import DatmanError
from datman.query import COLUMNS, Entries, matches, select


@dataclass
class FakeEntry:
    """Stands in for `datman.entry.Entry`: the documented members that query and display read."""

    id: str
    created: datetime
    name: str = "scan"
    project: str = "exp-lab"
    author: str = "Ada Lovelace"
    host: str = "LAB-PC"
    tags: tuple[str, ...] = ()
    priority: int = 0
    notes: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    source: dict[str, Any] = field(default_factory=dict)
    files: tuple[str, ...] = ()
    size: int = 0
    complete: bool = True
    preview: Path | None = None
    folder: Path = Path("/data/exp-lab/entry").absolute()
    record: dict[str, Any] = field(default_factory=dict)


def make(when: str, key: str, **fields: Any) -> FakeEntry:
    """An entry created at the given local time, as datman itself records creation times."""
    created = datetime.fromisoformat(when).astimezone()
    return FakeEntry(id=f"{created:%Y%m%d-%H%M%S}-{key}", created=created, **fields)


FINE = make(
    "2026-12-16 21:58:06",
    "k3f9",
    name="Cavity scan fine",
    tags=("good", "manual"),
    notes="current tuned by hand",
    meta={"lockin": {"time_constant_s": 0.3}, "points": 41, "device": "chip-7", "sweep_nm": [1550.0, 1551.0]},
    files=("raw/trace.npy", "scan.csv"),
    size=20_000,
)
RING = make(
    "2026-12-17 09:00:00",
    "b2b2",
    name="Ring resonator",
    author="Grace Hopper",
    host="CRYO-1",
    tags=("todo",),
    priority=2,
    meta={"points": 101, "fit": {"q": 120000.0, "ok": True}},
)
DARK = make(
    "2026-12-15 12:00:00",
    "c3c3",
    name="Dark count",
    tags=("bad",),
    priority=-1,
    notes="detector saturated",
    meta={"points": 41, "fit": {"q": None}},
)
COARSE = make(
    "2026-12-18 23:59:59",
    "d4d4",
    name="Cavity scan coarse",
    tags=("good",),
    priority=1,
    notes="[2026-12-19 08:00 Ada Lovelace] repeat with finer steps",
    meta={"power_mW": 1.5},
)
OLD = make("2026-11-02 08:00:00", "e5e5", name="November baseline", project="sim-ring")

ALL = [FINE, RING, DARK, COARSE, OLD]
VISIBLE = [RING, COARSE, FINE, OLD]  # the order of a search: priority first, then newest; DARK is hidden


@pytest.fixture(autouse=True)
def browser(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No test opens a real browser: the addresses it would have shown are recorded instead."""
    opened: list[str] = []

    def record(url: str, *args: Any, **kwargs: Any) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(webbrowser, "open", record)
    return opened


# --- matches and select -------------------------------------------------------------------


def test_without_filters_everything_but_hidden_entries_matches() -> None:
    assert [matches(entry) for entry in ALL] == [True, True, False, True, True]
    assert select(ALL) == VISIBLE


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("k3f9", [FINE]),  # id
        ("RESONATOR", [RING]),  # name, in any case
        ("sim-ring", [OLD]),  # project
        ("hopper", [RING]),  # author
        ("manual", [FINE]),  # tag
        ("tuned by hand", [FINE]),  # notes
        ("time_constant", [FINE]),  # metadata key
        ("chip-7", [FINE]),  # metadata value
        ("120000", [RING]),  # metadata value that is a number
        ("points=41", [FINE]),  # key and value together
        ("finer steps", [COARSE]),  # several words ...
        ("cavity good", [COARSE, FINE]),  # ... that may sit in different fields ...
        ("cavity todo", []),  # ... and must all be found
        ("cav   GOOD\tscan", [COARSE, FINE]),
        (["cavity", "GOOD"], [COARSE, FINE]),  # the words may also come as a list ...
        (("finer steps", "coarse"), [COARSE]),
        (101, [RING]),  # ... or as anything that has a text form
        ("   ", VISIBLE),  # blank text filters nothing
    ],
)
def test_text(text: Any, expected: list[FakeEntry]) -> None:
    assert select(ALL, text=text) == expected


def test_text_does_not_look_at_the_host() -> None:
    assert select(ALL, text="cryo") == []


def test_text_finds_a_renamed_entry_by_the_name_it_has_and_by_the_one_it_was_sealed_with() -> None:
    renamed = make("2026-12-20 10:00:00", "f6f6", name="Ring R3-C2, the good one", record={"name": "Zeeman sweep"})
    entries = [*ALL, renamed]
    assert select(entries, text="the good one") == [renamed]
    assert select(entries, text="zeeman") == [renamed] == select(entries, text="ZEEMAN SWEEP good")
    assert select(entries, text="zeeman ring") == [renamed]  # the words may sit in either name
    assert select(entries, text="zeman", fuzzy=True) == [renamed] and select(entries, text="zeman") == []
    assert select(entries, name="good one") == [renamed] and select(entries, name="zeeman") == []  # `name` is the name it has
    assert query._searchable(FINE).count("cavity scan fine") == 1  # an entry that was never renamed is not listed twice
    same = make("2026-12-20 10:00:00", "g7g7", name="Zeeman sweep", record={"name": "Zeeman sweep"})
    assert query._searchable(same).count("zeeman sweep") == 1


@pytest.mark.parametrize(
    ("tags", "expected"),
    [
        ("good", [COARSE, FINE]),
        ("GOOD", [COARSE, FINE]),
        (["good", "manual"], [FINE]),  # every tag must be carried
        ("good, manual", [FINE]),  # one text may list several
        (("good", "bad"), []),
        ("!good", [RING, OLD]),  # must be absent
        ("-good", [RING, OLD]),
        (["good", "!manual"], [COARSE]),
        ("todo, -good", [RING]),
        ("no-such-tag", []),
        ("!no-such-tag", VISIBLE),
        ([], VISIBLE),
    ],
)
def test_tags(tags: Any, expected: list[FakeEntry]) -> None:
    assert select(ALL, tags=tags) == expected


@pytest.mark.parametrize(
    ("since", "expected"),
    [
        (date(2026, 12, 17), [RING, COARSE]),
        ("2026-12-17", [RING, COARSE]),
        (datetime(2026, 12, 17, 9, 0, 0), [RING, COARSE]),  # the moment itself is included
        ("2026-12-17T09:00:01", [COARSE]),
        (FINE.created, [RING, COARSE, FINE]),
        ("2027-01-01", []),
    ],
)
def test_since(since: Any, expected: list[FakeEntry]) -> None:
    assert select(ALL, since=since) == expected


@pytest.mark.parametrize(
    ("until", "expected"),
    [
        (date(2026, 12, 16), [FINE, OLD]),  # a bare date includes that whole day
        ("2026-12-16", [FINE, OLD]),
        (" 20261216 ", [FINE, OLD]),
        (date(2026, 12, 18), VISIBLE),  # 23:59:59 still belongs to its day ...
        (date(2026, 12, 17), [RING, FINE, OLD]),  # ... and not to the day before
        ("2026-12-16T21:58:06", [FINE, OLD]),  # with a time of day: up to and including that moment
        ("2026-12-16 21:58:05", [OLD]),
        (datetime(2026, 12, 16), [OLD]),  # a datetime at midnight is a moment, not a day
        (FINE.created, [FINE, OLD]),
        ("2026-01-01", []),
    ],
)
def test_until(until: Any, expected: list[FakeEntry]) -> None:
    assert select(ALL, until=until) == expected


def test_a_bare_date_until_ends_with_its_last_second() -> None:
    last, next_day = make("2026-12-18 23:59:59", "aaaa"), make("2026-12-19 00:00:00", "bbbb")
    for until in ("2026-12-18", date(2026, 12, 18)):
        assert matches(last, until=until)
        assert not matches(next_day, until=until)
    assert matches(next_day, since="2026-12-19") and not matches(last, since="2026-12-19")


def test_times_are_compared_as_moments_across_utc_offsets() -> None:
    created = datetime(2026, 12, 16, 21, 58, 6, tzinfo=timezone(timedelta(hours=-7)))
    entry = FakeEntry(id="20261216-215806-k3f9", created=created)
    assert matches(entry, since="2026-12-17T04:58:06+00:00", until="2026-12-17T04:58:06+00:00")
    assert not matches(entry, since="2026-12-17T04:58:07+00:00")
    assert not matches(entry, until="2026-12-17T04:58:05+00:00")


def test_since_and_until_reject_what_is_not_a_time() -> None:
    with pytest.raises(ValueError):
        matches(FINE, since="yesterday")
    with pytest.raises(ValueError):
        matches(FINE, until="2026-13-45")


def test_author_and_host_are_exact_but_caseless() -> None:
    assert select(ALL, author="grace hopper") == [RING]
    assert select(ALL, author="Grace") == []
    assert select(ALL, host="cryo-1") == [RING]
    assert select(ALL, host="CRYO") == []
    assert select(ALL, author="ADA LOVELACE", host="lab-pc") == [COARSE, FINE, OLD]


def test_name_is_a_caseless_substring() -> None:
    assert select(ALL, name="cavity SCAN") == [COARSE, FINE]
    assert select(ALL, name="scan cavity") == []  # one fragment, not a set of words
    assert select(ALL, name="e") == VISIBLE


def test_where_callable_decides_on_the_entry() -> None:
    assert select(ALL, where=lambda entry: entry.meta.get("points", 0) > 50) == [RING]
    assert select(ALL, where=lambda entry: entry.project.startswith("sim-")) == [OLD]
    assert select(ALL, where=lambda entry: None) == []  # any falsy answer rejects


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        ({"points": 41}, [FINE]),  # a value: equality
        ({"points": 41.0}, [FINE]),
        ({"device": "chip-7"}, [FINE]),
        ({"lockin.time_constant_s": 0.3}, [FINE]),  # dotted path into nested metadata
        ({"lockin": {"time_constant_s": 0.3}}, [FINE]),
        ({"sweep_nm": (1550.0, 1551.0)}, [FINE]),  # compared as stored: a tuple equals the saved list
        ({"sweep_nm.1": 1551.0}, [FINE]),
        ({"points": lambda value: value > 50}, [RING]),  # a predicate on the value
        ({"points": lambda value: value < 50}, [FINE]),
        ({"fit.ok": True, "points": 101}, [RING]),  # every condition must hold
        ({"fit.ok": True, "points": 41}, []),
        ({"no.such.path": lambda value: True}, []),  # a missing path never matches ...
        ({"no.such.path": None}, []),  # ... not even a wanted None
        ({"points.deeper": 41}, []),
        ({}, VISIBLE),
    ],
)
def test_where_mapping(where: dict[str, Any], expected: list[FakeEntry]) -> None:
    assert select(ALL, where=where) == expected


def test_where_mapping_finds_a_stored_null() -> None:
    assert select(ALL, where={"fit.q": None}, hidden=True) == [DARK]
    assert select(ALL, where={"fit.q": lambda value: value is None}, hidden=True) == [DARK]


def test_where_must_be_a_callable_or_a_mapping() -> None:
    with pytest.raises(TypeError, match="where"):
        matches(FINE, where="points=41")  # type: ignore[arg-type]


def test_hidden_entries_are_left_out_unless_asked_for() -> None:
    assert not matches(DARK)
    assert matches(DARK, hidden=True)
    assert select(ALL, text="saturated") == []
    assert select(ALL, text="saturated", hidden=True) == [DARK]
    assert select(ALL, hidden=True) == [*VISIBLE, DARK]


def test_min_priority() -> None:
    assert select(ALL, min_priority=1) == [RING, COARSE]
    assert select(ALL, min_priority=2) == [RING]
    assert select(ALL, min_priority=3) == []
    assert select(ALL, min_priority=0) == VISIBLE
    assert select(ALL, min_priority=-1) == VISIBLE  # hidden entries still need hidden=True
    assert select(ALL, min_priority=-1, hidden=True) == [*VISIBLE, DARK]
    assert select(ALL, min_priority=0, hidden=True) == VISIBLE


def test_filters_combine() -> None:
    assert select(ALL, text="cavity", tags="good", since="2026-12-17") == [COARSE]
    assert select(ALL, text="cavity", tags="good", until="2026-12-17", where={"points": 41}) == [FINE]
    assert select(ALL, name="scan", author="ada lovelace", min_priority=1, tags="!manual") == [COARSE]
    assert select(ALL, name="scan", author="grace hopper") == []


def test_select_orders_by_priority_then_newest_whatever_the_input_order() -> None:
    expected = [*VISIBLE, DARK]
    assert select(ALL, hidden=True) == expected
    assert select(reversed(ALL), hidden=True) == expected
    assert select(sorted(ALL, key=lambda entry: entry.name), hidden=True) == expected


def test_entries_of_one_second_come_in_a_fixed_order() -> None:
    twins = [make("2026-12-16 10:00:00", key) for key in ("aaaa", "zzzz", "mmmm")]
    assert [entry.id[-4:] for entry in select(twins)] == ["zzzz", "mmmm", "aaaa"]
    assert select(reversed(twins)) == select(twins)


def test_limit_applies_after_sorting() -> None:
    assert select(ALL, limit=2) == [RING, COARSE]
    assert select(reversed(ALL), limit=1) == [RING]
    assert select(ALL, limit=99) == VISIBLE
    assert select(ALL, limit=0) == []
    assert select(ALL, tags="good", limit=1) == [COARSE]
    with pytest.raises(ValueError, match="limit"):
        select(ALL, limit=-1)


# --- fuzzy text -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cavty", [COARSE, FINE]),  # a letter missing
        ("cavitty", [COARSE, FINE]),  # a letter too many
        ("cavoty", [COARSE, FINE]),  # a wrong letter
        ("caivty", [COARSE, FINE]),  # two neighbours swapped
        ("rnig", [RING, OLD]),  # four letters are enough for one error ...
        ("rng", []),  # ... three are not
        ("novmber", [OLD]),  # one error in a word of up to seven letters ...
        ("nvmber", []),  # ... but not two
        ("resnoatro", [RING]),  # two errors from eight letters on ...
        ("rsenoatro", []),  # ... but not three
        ("lovelase", [COARSE, FINE, OLD]),  # in any field, like an exact search
        ("hoper", [RING]),
        ("reson", [RING]),  # the beginning of a word is enough, as it is without errors ...
        ("resno", [RING]),  # ... and may be mistyped as well
        ("bavity", []),  # an error in the first letter counts twice: too many for a short word ...
        ("xesonator", [RING]),  # ... and all that a long one can take
        ("xesonatro", []),
        ("chip7", [FINE]),  # punctuation and spaces do not matter: "chip-7"
        ("chip_7", [FINE]),
        ("timeconstant", [FINE]),  # "time_constant"
        ("Ring-Resonator", [RING]),
        ("1551", [FINE]),  # a number is found as it is ...
        ("1552", []),  # ... and never loosely:
        ("15500", []),  # not with its decimal point dropped ("1550.0", "0.3") ...
        ("003", []),
        ("20261216215806", []),  # ... nor with any other punctuation dropped, the dashes of an id included
        ("16215", []),  # ("...1216-2158...")
        ("215806-k3f9", [FINE]),
        ("chip8", []),  # nor is a word with a digit in it
        ("good cavty", [COARSE, FINE]),  # exact and loose words mix ...
        ("todo cavty", []),  # ... and every one of them has to be found
        (["cavty", "GOOD"], [COARSE, FINE]),
        ("cavity", [COARSE, FINE]),  # what matches exactly still matches
        ("zebra", []),
    ],
)
def test_fuzzy_text(text: Any, expected: list[FakeEntry]) -> None:
    assert select(ALL, text=text, fuzzy=True) == expected
    assert [entry for entry in ALL if matches(entry, text=text, fuzzy=True)] == [entry for entry in ALL if entry in expected]
    assert select(reversed(ALL), text=text, fuzzy=True) == expected  # whatever was looked at before


def test_text_is_exact_unless_fuzzy_is_asked_for() -> None:
    for text in ("cavty", "chip7", "rnig", "timeconstant"):
        assert select(ALL, text=text) == [] == select(ALL, text=text, fuzzy=False)
        assert select(ALL, text=text, fuzzy=True) != []
    assert not matches(FINE, text="cavty") and matches(FINE, text="cavty", fuzzy=True)


def test_fuzzy_changes_nothing_without_text_and_combines_with_the_other_filters() -> None:
    assert select(ALL, fuzzy=True) == VISIBLE
    assert select(ALL, hidden=True, fuzzy=True) == [*VISIBLE, DARK]
    assert select(ALL, text="cavty", tags="manual", fuzzy=True) == [FINE]
    assert select(ALL, text="cavty", where={"power_mW": 1.5}, fuzzy=True) == [COARSE]
    assert select(ALL, text="cavty", where=lambda entry: entry.size > 0, fuzzy=True) == [FINE]
    assert select(ALL, text="sautrated", fuzzy=True) == [] and select(ALL, text="sautrated", fuzzy=True, hidden=True) == [DARK]
    assert select(ALL, text="cavty", fuzzy=True, limit=1) == [COARSE]


def test_fuzzy_puts_the_more_literal_match_first_within_one_priority() -> None:
    literal = make("2026-12-01 10:00:00", "aaaa", name="lorentzian fit")
    apart = make("2026-12-02 10:00:00", "bbbb", name="lorent-zian fit")
    one_error = make("2026-12-03 10:00:00", "cccc", name="lorentzain fit")
    two_errors = make("2026-12-04 10:00:00", "dddd", name="lorenztain fit")
    starred = make("2026-11-01 10:00:00", "eeee", name="lorenztain, but important", priority=1)
    entries = [two_errors, starred, apart, literal, one_error]
    assert select(entries, text="lorentzian", fuzzy=True) == [starred, literal, apart, one_error, two_errors]
    assert select(entries, text="lorentzian") == [literal]
    assert select(entries, text="fit lorentzian", fuzzy=True) == [literal, apart, one_error, two_errors]
    assert display._by_priority(select(entries, text="lorentzian", fuzzy=True)) == [starred, literal, apart, one_error, two_errors]


def test_fuzzy_ignores_punctuation_only_from_the_beginning_of_a_word() -> None:
    entry = make("2026-12-01 10:00:00", "aaaa", name="chip W12, TE sweep", meta={"laser": {"power_mW": 12, "detuning": 1.25}})
    assert select([entry], text="chipw12", fuzzy=True) == [entry]  # "chip W12"
    assert select([entry], text="w12te", fuzzy=True) == [entry]  # "W12, TE"
    assert select([entry], text="w12tesw", fuzzy=True) == [entry]  # ... and it may end inside a word
    assert select([entry], text="ipw12", fuzzy=True) == []  # but not begin inside "chip"
    other = make("2026-12-01 10:00:00", "bbbb", name="ring", meta={"laser": {"power_mW": 12, "detuning": 1.25}})
    assert select([other], text="w12", fuzzy=True) == []  # "power_mW=12" is not the chip W12
    assert select([other], text="125", fuzzy=True) == []  # nor is 1.25 the number 125
    assert select([other], text="1.25", fuzzy=True) == [other] == select([other], text="mw=12", fuzzy=True)  # literally, as ever
    timed = make("2026-12-01 10:00:00", "cccc", notes="[2026-12-19 15:52 Ada Lovelace] repeat")
    assert select([timed], text="155", fuzzy=True) == [] == select([timed], text="1552", fuzzy=True)  # 15:52 is not 155
    assert select([timed], text="15:52", fuzzy=True) == [timed]


def test_fuzzy_finds_nothing_across_two_fields_and_no_typing_errors_in_the_id() -> None:
    glued = make("2026-12-01 10:00:00", "0mze", name="bragg mirror", notes="a line that ends in ze\nbra begins the next")
    assert select([glued], text="zebra", fuzzy=True) == []  # neither "...0mze" + "bragg..." nor the two lines of the note
    assert select([glued], text="braggmirror", fuzzy=True) == [glued]  # within one field it does

    random_part = make("2026-12-01 10:00:00", "rnig", name="disk")
    assert select([random_part], text="ring", fuzzy=True) == []  # the id is not a word somebody mistyped
    assert select([random_part], text="rnig", fuzzy=True) == [random_part]  # as it is, it is found
    assert select([random_part], text="100000rnig", fuzzy=True) == [random_part]  # also without its dash
    assert select([random_part], text="dsik", fuzzy=True) == [random_part]


def test_a_misspelling_in_the_data_is_found_by_the_right_word() -> None:
    entry = make("2026-12-01 10:00:00", "aaaa", notes="strong resonnance near the band edge")
    assert select([entry], text="resonance") == []
    assert select([entry], text="resonance", fuzzy=True) == [entry]


@pytest.mark.parametrize(
    ("word", "limit"),
    [("abc", 0), ("abcd", 1), ("abcdefg", 1), ("abcdefgh", 2), ("lorentzian", 2), ("r3c2", 0), ("w12abcdefg", 0), ("", 0)],
)
def test_how_many_typing_errors_a_word_may_have(word: str, limit: int) -> None:
    assert query._typo_limit(word) == limit


def test_counting_typing_errors_agrees_with_the_textbook_table() -> None:
    def table(word: str, token: str) -> int:
        """Fewest edits from `word` to any beginning of `token`, by the full table (optimal string alignment)."""
        rows = [[max(i, j) if 0 in (i, j) else 0 for j in range(len(token) + 1)] for i in range(len(word) + 1)]
        for i in range(1, len(word) + 1):
            for j in range(1, len(token) + 1):
                rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + (word[i - 1] != token[j - 1]))
                if i > 1 and j > 1 and word[i - 1] == token[j - 2] and word[i - 2] == token[j - 1]:
                    rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
        return min(rows[len(word)])

    chance = random.Random(20261219)
    for _ in range(4000):
        word = "".join(chance.choice("abcd") for _ in range(chance.randint(1, 9)))
        token = "".join(chance.choice("abcd") for _ in range(chance.randint(0, 12)))
        limit = chance.randint(0, 3)
        assert query._typos(word, token, limit) == min(table(word, token), limit + 1), (word, token, limit)
    assert query._typos("lorentizan", "lorentzian", 2) == 1  # a swap is one error
    assert query._typos("lorenz", "lorentzian", 1) == 1  # against the beginning of a longer word
    assert query._typos("thermal", "terminal", 1) == 2  # reported as limit + 1


def test_a_fuzzy_search_compares_each_distinct_word_of_the_data_once(monkeypatch: pytest.MonkeyPatch) -> None:
    compared: list[str] = []
    counting = query._typos
    monkeypatch.setattr(query, "_typos", lambda word, token, limit: compared.append(token) or counting(word, token, limit))
    entries = [make(f"2026-12-01 10:00:{second:02d}", "aaaa", name="cavity scan fine", notes="cavity again") for second in range(30)]
    assert len(select(entries, text="cavty", fuzzy=True)) == 30
    assert sorted(compared) == sorted(set(compared)) and "cavity" in compared


def test_select_gives_entries_from_any_iterable() -> None:
    found = select(entry for entry in ALL)
    assert type(found) is Entries
    assert type(select(ALL, limit=2)) is Entries
    assert type(select([])) is Entries and select([]) == []


def test_select_agrees_with_matches() -> None:
    several: list[dict[str, Any]] = [{"text": "cavity"}, {"tags": "!good"}, {"until": "2026-12-16"}, {"hidden": True}]
    for filters in several:
        assert set(map(id, select(ALL, **filters))) == {id(entry) for entry in ALL if matches(entry, **filters)}


def test_an_unknown_filter_is_an_error_even_without_entries() -> None:
    with pytest.raises(TypeError, match="tag"):
        select([], tag="good")
    with pytest.raises(TypeError):
        matches(FINE, tag="good")  # type: ignore[call-arg]


# --- Entries ------------------------------------------------------------------------------


def test_entries_is_a_list_whose_slices_stay_entries() -> None:
    found = select(ALL)
    assert isinstance(found, list) and len(found) == 4
    assert found[0] is RING and found[-1] is OLD
    assert type(found[1:3]) is Entries and found[1:3] == [COARSE, FINE]
    assert type(found[::-1]) is Entries and found[::-1][0] is OLD
    assert [entry.name for entry in found][:2] == ["Ring resonator", "Cavity scan coarse"]
    found.append(DARK)
    found.sort(key=lambda entry: entry.created)
    assert found == [OLD, DARK, FINE, RING, COARSE]


def test_repr_is_the_table_followed_by_a_count() -> None:
    found = select(ALL)
    assert repr(found) == display.entries_table(found) + "\n4 entries"
    assert str(found) == repr(found)
    assert repr(found[:1]) == display.entries_table([RING]) + "\n1 entry"
    assert repr(Entries()) == "no entries"


def test_repr_html_is_the_notebook_gallery() -> None:
    found = select(ALL)
    assert found._repr_html_() == display.entries_html(found)
    assert "no entries" in Entries()._repr_html_()


@dataclass
class Annotated(FakeEntry):
    """A stand-in that notes down what it is asked to change, or refuses it."""

    refusal: Exception | None = None
    asked: list[tuple[Any, ...]] = field(default_factory=list)

    def _take(self, *change: Any) -> Annotated:
        if self.refusal is not None:
            raise self.refusal
        self.asked.append(change)
        return self

    def tag(self, *tags: str) -> Annotated:
        return self._take("tag", *tags)

    def untag(self, *tags: str) -> Annotated:
        return self._take("untag", *tags)

    def set_priority(self, level: int) -> Annotated:
        return self._take("priority", level)

    def note(self, text: str) -> Annotated:
        return self._take("note", text)


def annotated(count: int = 3) -> Entries:
    created = datetime(2026, 12, 16, 10, 0, 0).astimezone()
    return Entries(Annotated(id=f"20261216-10000{number}-aaaa", created=created) for number in range(count))


def test_a_change_to_entries_is_made_to_every_one_of_them() -> None:
    found = annotated()
    assert found.tag("good", "checked") is found
    assert found.untag("todo") is found
    assert found.set_priority(2) is found
    assert found.star() is found and found.hide() is found
    assert found.note("all three look alike") is found
    for entry in found:
        assert entry.asked == [
            ("tag", "good", "checked"),
            ("untag", "todo"),
            ("priority", 2),
            ("priority", 1),
            ("priority", -1),
            ("note", "all three look alike"),
        ]
    assert type(found.tag("x")) is Entries and Entries().tag("x") == [] == Entries().hide()


def test_a_change_goes_on_past_the_entries_that_refuse_it_and_then_names_them() -> None:
    found = annotated(4)
    found[1].refusal = DatmanError("no copy is writable")
    found[3].refusal = PermissionError(13, "the share is read-only")
    with pytest.raises(DatmanError) as failure:
        found.tag("good")
    lines = str(failure.value).splitlines()
    assert lines[0] == "2 of 4 entries were not changed:"
    assert lines[1] == f"  {found[1].id}: no copy is writable"
    assert lines[2].startswith(f"  {found[3].id}: ") and "the share is read-only" in lines[2] and len(lines) == 3
    assert [entry.asked for entry in found] == [[("tag", "good")], [], [("tag", "good")], []]  # the others were changed
    with pytest.raises(DatmanError, match="2 of 4 entries were not changed"):
        found.hide()
    assert found[0].asked == found[2].asked == [("tag", "good"), ("priority", -1)]


def test_a_value_that_no_entry_takes_stops_a_change_at_the_first() -> None:
    found = annotated()
    found[0].refusal = ValueError("a note cannot be empty")
    with pytest.raises(ValueError, match="empty"):
        found.note("  ")
    assert [entry.asked for entry in found] == [[], [], []]


def test_a_change_to_real_entries_reaches_their_journals(store: Any, tmp_path: Path) -> None:
    for name in ("first scan", "second scan", "dark count"):
        store.save(name, {"scan.csv": "x,y\n1,2\n"}, tags="todo")
    scans = store.find("scan")
    assert len(scans) == 2

    scans.tag("good", "checked").untag("todo").star().note("both look alike")

    for entry in store.find(hidden=True):
        changed = entry.name != "dark count"
        assert entry.tags == (("checked", "good") if changed else ("todo",))
        assert entry.priority == (1 if changed else 0)
        assert entry.notes.endswith("] both look alike") == changed
        twin = tmp_path / "remote" / entry.folder.relative_to(tmp_path / "local")
        assert (twin / "journal.jsonl").is_file() == changed
        assert not changed or (twin / "journal.jsonl").read_bytes() == (entry.folder / "journal.jsonl").read_bytes()
    assert sorted(entry.name for entry in store.find(tags="good").hide()) == ["first scan", "second scan"]
    assert store.find() == store.find("dark") and len(store.find(hidden=True)) == 3
    with pytest.raises(ValueError):
        store.find(hidden=True).tag()  # nothing to add: refused before any entry is touched
    with pytest.raises(ValueError, match="empty"):
        store.find(hidden=True).note(" ")
    assert [len(entry.journal) for entry in store.find(hidden=True)] == [0, 6, 6]


def test_a_renamed_entry_is_found_under_both_of_its_names(store: Any) -> None:
    entry = store.save("Zeeman sweep", {"scan.csv": "x,y\n1,2\n"})
    other = store.save("dark count", {"scan.csv": "x,y\n1,2\n"})
    entry.rename("ring R3-C2, the good one")
    assert store.find("good one") == [entry] == store.find("zeeman") == store.find("zeman", fuzzy=True)
    assert store.find("good one")[0].name == "ring R3-C2, the good one"
    assert store.find(name="good one") == [entry] and store.find(name="zeeman") == []
    assert store.find("dark") == [other] and store.get(entry.id).name == "ring R3-C2, the good one"
    assert "ring R3-C2, the good one" in repr(store.find()) and "Zeeman" not in repr(store.find())
    assert {row["id"]: row["name"] for row in store.find().rows()}[entry.id] == "ring R3-C2, the good one"


def test_rows_are_flat_dicts() -> None:
    ring, coarse, fine, old = select(ALL).rows()
    assert tuple(fine)[: len(COLUMNS)] == COLUMNS
    assert " ".join(COLUMNS) == "id name project created author host tags priority notes size files"
    assert fine == {
        "id": FINE.id,
        "name": "Cavity scan fine",
        "project": "exp-lab",
        "created": FINE.created,
        "author": "Ada Lovelace",
        "host": "LAB-PC",
        "tags": ["good", "manual"],
        "priority": 0,
        "notes": "current tuned by hand",
        "size": 20_000,
        "files": ["raw/trace.npy", "scan.csv"],
        "meta.lockin.time_constant_s": 0.3,
        "meta.points": 41,
        "meta.device": "chip-7",
        "meta.sweep_nm": [1550.0, 1551.0],
    }
    assert ring["meta.fit.q"] == 120000.0 and ring["meta.fit.ok"] is True and ring["priority"] == 2
    assert coarse["meta.power_mW"] == 1.5
    assert tuple(old) == COLUMNS  # no metadata: only the common fields
    assert Entries().rows() == []


def test_frame_wraps_the_rows() -> None:
    pandas = pytest.importorskip("pandas")
    frame = select(ALL).frame()
    assert isinstance(frame, pandas.DataFrame) and len(frame) == 4
    assert list(frame.columns[: len(COLUMNS)]) == list(COLUMNS)
    assert list(frame["id"]) == [entry.id for entry in VISIBLE]
    assert list(frame["priority"]) == [2, 1, 0, 0]
    assert frame["meta.points"].iloc[0] == 101 and frame["meta.points"].iloc[2] == 41
    assert pandas.isna(frame["meta.points"].iloc[3])  # an entry without that metadata
    assert frame["created"].iloc[2] == FINE.created
    assert frame["tags"].iloc[2] == ["good", "manual"]


def test_frame_of_nothing_keeps_the_common_columns() -> None:
    pytest.importorskip("pandas")
    frame = Entries().frame()
    assert len(frame) == 0 and list(frame.columns) == list(COLUMNS)


def test_frame_says_clearly_when_pandas_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pandas", None)  # makes `import pandas` fail
    with pytest.raises(ImportError, match="needs pandas"):
        select(ALL).frame()
    assert len(select(ALL).rows()) == 4  # the plain rows need no pandas


def test_gallery_writes_the_page_and_returns_its_path(tmp_path: Path, browser: list[str]) -> None:
    found, target = select(ALL), tmp_path / "gallery.html"
    assert found.gallery(target, open_browser=False) == target
    assert target.read_text(encoding="utf-8") == display.gallery_page(found)
    assert found.gallery(str(tmp_path / "again.html"), open_browser=False) == tmp_path / "again.html"
    assert browser == []


def test_gallery_defaults_to_a_new_file_in_the_temp_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser: list[str]
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first = select(ALL).gallery(open_browser=False)
    second = select(ALL).gallery(open_browser=False)
    assert first.parent == tmp_path and first.suffix == ".html" and first != second
    assert first.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    assert browser == []


def test_gallery_opens_the_browser_when_asked(tmp_path: Path, browser: list[str]) -> None:
    page = select(ALL).gallery(tmp_path / "gallery.html")
    assert browser == [page.as_uri()]
    assert page.is_file()


def test_gallery_keeps_text_of_any_script_intact(tmp_path: Path) -> None:
    entry = make("2026-12-16 10:00:00", "aaaa", name="腔扫描 ★ naïve", notes="温度稳定")
    page = Entries([entry]).gallery(tmp_path / "gallery.html", open_browser=False)
    text = page.read_text(encoding="utf-8")
    assert "腔扫描 ★ naïve" in text and "温度稳定" in text
