"""`dfo_client_contract.analysis_summary` reproduces every vector of
`rules/analysis-summary.json`, and every bounded vector is within its caps and
`SUMMARY_MAX_BYTES`.

A vector's `full` summary may hold `$expand` objects in place of long values, which
`expand` builds, so the reviewer's 219,140 shares are stored as their rule.
"""

from __future__ import annotations

import copy
import datetime as dt
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import pytest

from dfo_client_contract import rule
from dfo_client_contract.analysis_summary import (
    BOUNDED_MEMBER,
    CAP_STAMPS,
    DETAIL_OMITTED_MEMBER,
    LIST_CAP,
    PERIOD_CAP,
    SUMMARY_MAX_BYTES,
    SUMMARY_TABLE,
    FieldBound,
    MalformedSummaryError,
    bound_summary,
    summary_bytes,
    summary_kind,
)


def _days(start: str, count: int) -> list[str]:
    first = dt.date.fromisoformat(start)
    return [(first + dt.timedelta(days=at)).isoformat() for at in range(count)]


def _share_grid(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every share of `keys` keys over `days` days, key by key: the numerator
    `(key * k + day * d) % modulus + offset`, over a constant denominator."""
    numerator = spec["numerator"]
    shares = []
    for key in range(spec["keys"]):
        pairs = [[spec["column"], spec["key_format"].format(key)]]
        for day, period in enumerate(_days(spec["start"], spec["days"])):
            value = float(
                (numerator["key"] * key + numerator["day"] * day) % numerator["modulus"]
                + numerator["offset"]
            )
            shares.append(
                {
                    "time_period": period,
                    "numerator_value": value,
                    "denominator_value": spec["denominator"],
                    "percent": (value / spec["denominator"] + 0.0) * 100.0,
                    "key": pairs,
                }
            )
    return shares


_EXPANSIONS: dict[str, Any] = {
    "days": lambda spec: _days(spec["start"], spec["count"]),
    "day_counts": lambda spec: [
        [day, spec["value"]] for day in _days(spec["start"], spec["count"])
    ],
    "share_grid": _share_grid,
    "text": lambda spec: spec["prefix"] + spec["repeat"] * spec["count"],
}


def expand(value: Any) -> Any:
    """`value` with each `$expand` object built by its `_EXPANSIONS` entry."""
    if isinstance(value, list):
        return [expand(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "$expand" in value:
        return _EXPANSIONS[value["$expand"]](value)
    return {name: expand(item) for name, item in value.items()}


_VECTORS = rule("analysis-summary")["vectors"]
_IDS = [vector["name"] for vector in _VECTORS]


@pytest.fixture(scope="module")
def fulls() -> dict[str, dict[str, Any]]:
    return {vector["name"]: expand(vector["full"]) for vector in _VECTORS}


@pytest.mark.parametrize("vector", _VECTORS, ids=_IDS)
def test_the_bound_reproduces_the_vector(
    vector: dict[str, Any], fulls: dict[str, dict[str, Any]]
) -> None:
    bounded = bound_summary(fulls[vector["name"]])

    assert bounded == vector["bounded"]
    assert bound_summary(bounded) == bounded


def _check_list(bound: FieldBound, bounded: Mapping[str, Any]) -> None:
    listed = bounded[bound.name]
    assert bound.cap is not None, bound.name
    assert len(listed) <= bound.cap, bound.name
    if bound.count is not None:
        assert len(listed) <= bounded[bound.count], bound.name


def _within_caps(table: Sequence[FieldBound], bounded: Mapping[str, Any]) -> None:
    """Each list the table bounds holds at most its cap and its count, and the bounded
    result states no field the table does not name."""
    named = {bound.name for bound in table} | {
        bound.count for bound in table if bound.count is not None
    }
    assert set(bounded) <= named, set(bounded) - named
    for bound in table:
        if bound.name not in bounded or bound.rule in ("whole", "dropped"):
            assert bound.rule != "dropped" or bound.name not in bounded
            continue
        if bound.rule == "object":
            _within_caps(bound.fields, bounded[bound.name])
        elif bound.rule not in ("every", "named_parties") and isinstance(
            bounded[bound.name], list
        ):
            _check_list(bound, bounded)


def _lists(value: Any, path: str = "") -> Iterator[tuple[str, list[Any]]]:
    if isinstance(value, list):
        yield path, value
        for item in value:
            yield from _lists(item, path)
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from _lists(item, f"{path}/{name}")


@pytest.mark.parametrize("vector", _VECTORS, ids=_IDS)
def test_a_bounded_vector_is_within_its_caps(vector: dict[str, Any]) -> None:
    bounded = vector["bounded"]
    assert summary_bytes(bounded) <= SUMMARY_MAX_BYTES
    assert {name: bounded[name] for name in CAP_STAMPS} == CAP_STAMPS
    assert "result" not in bounded
    if DETAIL_OMITTED_MEMBER in bounded:
        assert BOUNDED_MEMBER not in bounded
        return
    _within_caps(SUMMARY_TABLE[summary_kind(bounded)], bounded[BOUNDED_MEMBER])
    for block in bounded[BOUNDED_MEMBER].get("rank_blocks", []):
        assert len(block.get("partitions", [])) <= LIST_CAP
        assert len(block.get("omitted_partitions", [])) <= LIST_CAP
    for path, listed in _lists(bounded[BOUNDED_MEMBER]):
        assert len(listed) <= LIST_CAP * PERIOD_CAP, path


@pytest.mark.parametrize("vector", _VECTORS, ids=_IDS)
def test_the_table_declares_every_field_of_a_full_result(
    vector: dict[str, Any], fulls: dict[str, dict[str, Any]]
) -> None:
    full = fulls[vector["name"]]
    declared = {bound.name for bound in SUMMARY_TABLE[summary_kind(full)]}
    assert set(full["result"]) <= declared, set(full["result"]) - declared


def test_the_vectors_cover_every_kind_and_the_budget() -> None:
    kinds = {summary_kind(vector["bounded"]) for vector in _VECTORS}
    over = [vector for vector in _VECTORS if DETAIL_OMITTED_MEMBER in vector["bounded"]]

    assert kinds == set(SUMMARY_TABLE)
    assert sorted("exclusion_counts" in vector["bounded"] for vector in over) == [
        False,
        True,
    ]


# The member counting a two-sided result's cells, by summary kind.
_CELL_COUNTS = {
    "compare": "period_comparison_count",
    "sum_of": "period_sum_count",
    "paired": "cell_count",
}


def test_the_same_stat_var_count_reads_cells_not_lists() -> None:
    """The vectors hold a two-sided result whose cells pair one StatVar with itself in
    every cell, in none and in some, and a crossed pair whose StatVar lists are whole and
    equal while no cell pairs one StatVar with itself, so a count read off the lists
    fails a vector."""
    states = set()
    for vector in _VECTORS:
        kind = summary_kind(vector["bounded"])
        if kind not in _CELL_COUNTS:
            continue
        bounded = vector["bounded"][BOUNDED_MEMBER]
        cells, same = bounded[_CELL_COUNTS[kind]], bounded["same_stat_var_cell_count"]
        assert 0 <= same <= cells, vector["name"]
        states.add("all" if same == cells else "none" if same == 0 else "some")
    crossed = next(
        vector["bounded"][BOUNDED_MEMBER]
        for vector in _VECTORS
        if vector["name"] == "paired-compare-crossed-stat-vars"
    )

    assert states == {"all", "none", "some"}
    assert len(crossed["left_stat_vars"]) == crossed["left_stat_vars_count"]
    assert crossed["left_stat_vars"] == crossed["right_stat_vars"]
    assert (crossed["same_stat_var_cell_count"], crossed["cell_count"]) == (0, 4)


def test_a_minimal_header_too_large_is_refused(
    fulls: dict[str, dict[str, Any]],
) -> None:
    full = _vector_full("aggregate-over-budget", fulls)
    full["spec_id"] = "x" * SUMMARY_MAX_BYTES

    with pytest.raises(MalformedSummaryError) as excinfo:
        bound_summary(full)
    assert excinfo.value.loc == ()


def _vector_full(name: str, fulls: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return copy.deepcopy(fulls[name])


def test_a_field_the_table_does_not_declare_is_not_stated(
    fulls: dict[str, dict[str, Any]],
) -> None:
    full = _vector_full("aggregate-by-reporter", fulls)
    full["result"]["new_list"] = list(range(1000))

    assert "new_list" not in bound_summary(full)[BOUNDED_MEMBER]


@pytest.mark.parametrize(
    ("name", "change", "loc"),
    [
        (
            "aggregate-by-reporter",
            lambda result: result.update(group_summary_count=32),
            ("result", "group_summary_count"),
        ),
        (
            "aggregate-by-reporter",
            lambda result: result["group_summaries"][3].update(value=True),
            ("result", "group_summaries", 3, "value"),
        ),
        (
            "aggregate-by-reporter",
            lambda result: result.update(period_label=["2020"]),
            ("result", "period_label"),
        ),
        (
            "rank-limit",
            lambda result: result["entity_ranks"][0].update(rank="1"),
            ("result", "entity_ranks", 0, "rank"),
        ),
    ],
    ids=[
        "states-a-count",
        "measure-not-a-number",
        "whole-field-a-list",
        "rank-not-int",
    ],
)
def test_a_malformed_full_result_is_refused_at_its_field(
    name: str, change: Any, loc: tuple[str | int, ...], fulls: dict[str, dict[str, Any]]
) -> None:
    full = _vector_full(name, fulls)
    change(full["result"])

    with pytest.raises(MalformedSummaryError) as excinfo:
        bound_summary(full)
    assert excinfo.value.loc == loc


class _Entry(Mapping[str, Any]):
    """An entry that records each field read of it."""

    def __init__(self, entry: Mapping[str, Any], reads: set[str]) -> None:
        self._entry = entry
        self._reads = reads

    def __getitem__(self, name: str) -> Any:
        self._reads.add(name)
        return self._entry[name]

    def __iter__(self) -> Iterator[str]:
        self._reads.add("*")
        return iter(self._entry)

    def __len__(self) -> int:
        return len(self._entry)


def test_an_entry_left_out_is_read_only_for_its_measure(
    fulls: dict[str, dict[str, Any]],
) -> None:
    full = _vector_full("aggregate-ties", fulls)
    entries = full["result"]["group_summaries"]
    reads: list[set[str]] = [set() for _ in entries]
    full["result"]["group_summaries"] = tuple(
        _Entry(entry, read) for entry, read in zip(entries, reads, strict=True)
    )

    shown = bound_summary(full)[BOUNDED_MEMBER]["group_summaries"]
    left_out = [
        read for entry, read in zip(entries, reads, strict=True) if entry not in shown
    ]

    assert len(left_out) == len(entries) - LIST_CAP
    assert all(read <= {"value"} for read in left_out)
