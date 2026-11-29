"""The bounded summary of an analysis answer: the rule that turns the full summary of
a verb call into the bounded one `POST /datasets/analysis` serves.

A full summary states its engine result under `result`, every list whole. Its bounded
form (`bound_summary`) states the result under `bounded`, each field declared in
`SUMMARY_TABLE` for the summary's kind and bounded by the field's rule, and carries
the three caps under `CAP_STAMPS`. A field the table does not declare is not stated,
so every list in a bounded summary has a declared bound. Every other member of the
summary is kept as given.

The caps:

- `LIST_CAP` (20) entries of a per-row list, and of a list with one entry per column,
  role or party;
- `NAMED_CAP` (5) entries of a list of what a two-sided or paired result leaves out;
- `PERIOD_CAP` (100) periods of a list with one entry per period, rank blocks
  included, and shares per key of a keyed `share_of`.

The rules, each `FieldBound.rule`:

- `whole`: stated as the full result states it. Never a list.
- `every`: the list stated whole. Only `warnings`, one entry per condition.
- `dropped`: not stated. `exclusions` is stated at the top level of the summary.
- `head`: the first `cap` entries.
- `largest`: the `LIST_CAP` entries of largest `abs` of the entry's `measure` (for a
  join's `larger_side`, the larger of `abs(left_value)` and `abs(right_value)`), ties
  going to the earlier entry, kept in list order.
- `period_window`: the first entry and the latest `PERIOD_CAP - 1`, in list order
  (`period_window`).
- `key_periods`: a keyed `share_of`'s shares of the `LIST_CAP` keys whose largest
  `abs(percent)` is largest, ties going to the earlier key, and of each such key its
  first share, its largest share (the earliest of equal ones) and its latest shares up
  to `PERIOD_CAP`, in list order. `key_share_counts` gives each shown key's whole share
  count. An un-keyed `share_of` keeps its `LIST_CAP` largest shares and states its
  first and latest share apart (`first_share`, `latest_share`).
- `rank_blocks`: a rank's ranks within `limit` fall in blocks, one per period under
  `per_period` and one otherwise. `rank_blocks` states `PERIOD_CAP` of them, the first
  period and the latest `PERIOD_CAP - 1`, and `rank_block_count` all of them. A shown
  block states its `count` of ranks and shows its first `LIST_CAP`; under
  `partition_by` it shows the ranks `preview_counts` shares across its partitions,
  states `partition_count` and `omitted_partition_count`, and names its first
  `LIST_CAP` shown and omitted partitions with each one's count. `entity_ranks` holds
  the ranks the shown blocks show, in list order, and `kept_rank_count` counts the
  ranks within `limit`.
- `pairs`: the (key, periods) pairs one side alone reports, each stated as
  `{key, period_count, first, last}` with no period list, the first `NAMED_CAP` of
  them. A `share_of` or `quotient_of` pair is first cut to the periods the other side
  reports under some key (`source`), and dropped when none is left.
- `unmatched_periods`: the periods of `source[0]` that `source[1]` does not report,
  the first `NAMED_CAP` in list order.
- `named_parties`: a rank's private parties, those the shown ranks and the named
  omitted partitions name.
- `stated`: a fact the bound states and the full result does not: a count, or an
  entry of a list the bound picks out.

A `compare` or `sum_of`, paired or not, states `same_stat_var_cell_count` whole: the
number of the result's cells whose left row and right row carry the same StatVar. A cell
is one result row, a period of an un-keyed call or a (member, period) of a paired one, so
the count reads against the result's cell count (`period_comparison_count`,
`period_sum_count` or `cell_count`): every cell pairs one StatVar with itself when the count
equals the cell count, none when it is 0, and some otherwise. `left_stat_vars` and `right_stat_vars`
cannot state it, cut or whole: two sides holding the same StatVars can pair them
crosswise.

Every list a rule cuts is stated with the length of the whole list under its `count`,
so a list is cut exactly when it holds fewer entries than its count. A field the full
result does not state is not stated, nor its count.

A bounded summary whose compact UTF-8 JSON (`summary_bytes`) passes `SUMMARY_MAX_BYTES`
is stated by its header alone: every member but `bounded`, the result's `warnings`, and
`detail_omitted: {"code": "summary_over_budget"}`. A header that still passes the
ceiling, such as one whose `exclusions` names keys of megabytes, is stated by its
minimal header (`MINIMAL_HEADER_MEMBERS`): the summary's identity and counts as given,
`role_key_count`, the first `LIST_CAP` warnings each cut to `WARNING_TEXT_CAP`
characters with `warning_count`, `exclusion_counts` in place of `exclusions`, one
`{reason, side, rows}` per reason and side, `detail_omitted` and the stamps. No form
`bound_summary` returns passes `SUMMARY_MAX_BYTES`.

`bound_summary` reads only the field each cut ranks or groups on from the entries it
leaves out, and copies only those it keeps. A list may be any sequence and an entry any
mapping, so a producer can pass views that build an entry when it is read.
"""

from __future__ import annotations

import heapq
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TypeGuard

__all__ = [
    "BOUNDED_MEMBER",
    "CAP_STAMPS",
    "DETAIL_OMITTED_MEMBER",
    "FULL_MEMBER",
    "LIST_CAP",
    "MINIMAL_HEADER_MEMBERS",
    "NAMED_CAP",
    "OVER_BUDGET_CODE",
    "PAIRED",
    "PERIOD_CAP",
    "SUMMARY_MAX_BYTES",
    "SUMMARY_TABLE",
    "WARNING_TEXT_CAP",
    "FieldBound",
    "MalformedSummaryError",
    "bound_summary",
    "is_bounded",
    "period_window",
    "preview_counts",
    "summary_bytes",
    "summary_kind",
]

LIST_CAP = 20
NAMED_CAP = 5
PERIOD_CAP = 100
SUMMARY_MAX_BYTES = 4 * 1024 * 1024

# The stamps a bounded summary carries, each cap under its name.
CAP_STAMPS: Mapping[str, int] = {
    "list_cap": LIST_CAP,
    "named_cap": NAMED_CAP,
    "period_cap": PERIOD_CAP,
}

# The summary member of a full result, and of a bounded one.
FULL_MEMBER = "result"
BOUNDED_MEMBER = "bounded"

# The member, and its code, that replace `bounded` past `SUMMARY_MAX_BYTES`.
DETAIL_OMITTED_MEMBER = "detail_omitted"
OVER_BUDGET_CODE = "summary_over_budget"

# The members of a summary its minimal header keeps as given: identity and counts.
MINIMAL_HEADER_MEMBERS = (
    "verb",
    "spec_id",
    "content_version",
    "frame_content_version",
    "execution_identity",
    "rows",
    "stat_var_count",
    "dropped_key_count",
    "right_dropped_key_count",
    "ranked_before_limit",
)

# The most characters of one warning a minimal header states.
WARNING_TEXT_CAP = 200

# The kind of a `compare` or `sum_of` whose parameters set `on`: its result pairs
# members of the two sides and is bounded under this kind in place of its verb.
PAIRED = "paired"

type Rule = Literal[
    "whole",
    "every",
    "dropped",
    "head",
    "largest",
    "period_window",
    "key_periods",
    "rank_blocks",
    "pairs",
    "unmatched_periods",
    "named_parties",
    "stated",
    "object",
]

type KeyPairs = tuple[tuple[str, str], ...]


class MalformedSummaryError(ValueError):
    """A full summary the bound cannot read, at `loc` within the summary."""

    def __init__(self, loc: tuple[str | int, ...], message: str) -> None:
        self.loc = loc
        super().__init__(f"{'/'.join(map(str, loc))}: {message}")


@dataclass(frozen=True, kw_only=True)
class FieldBound:
    """How a bounded summary states one field of a result: its `rule` (see the module
    docstring), the member stating the whole list's length (`count`), the most entries
    the bounded list holds (`cap`), the entry field a `largest` cut ranks on
    (`measure`), the fields a rule reads beside its own (`source`), and an `object`'s
    own fields (`fields`)."""

    name: str
    rule: Rule
    count: str | None = None
    cap: int | None = None
    measure: str | None = None
    source: tuple[str, ...] = ()
    fields: tuple[FieldBound, ...] = ()


def _whole(*names: str) -> tuple[FieldBound, ...]:
    return tuple(FieldBound(name=name, rule="whole") for name in names)


def _head(name: str, cap: int = LIST_CAP, count: str | None = None) -> FieldBound:
    return FieldBound(name=name, rule="head", count=count or f"{name}_count", cap=cap)


def _heads(*names: str) -> tuple[FieldBound, ...]:
    return tuple(_head(name) for name in names)


def _window(*names: str) -> tuple[FieldBound, ...]:
    return tuple(
        FieldBound(
            name=name, rule="period_window", count=f"{name}_count", cap=PERIOD_CAP
        )
        for name in names
    )


def _largest(name: str, count: str, measure: str) -> FieldBound:
    return FieldBound(
        name=name, rule="largest", count=count, cap=LIST_CAP, measure=measure
    )


def _stated(
    name: str, *source: str, cap: int | None = None, count: str | None = None
) -> FieldBound:
    return FieldBound(name=name, rule="stated", cap=cap, count=count, source=source)


_WARNINGS = FieldBound(name="warnings", rule="every")
_EXCLUSIONS = FieldBound(name="exclusions", rule="dropped")


def _pairs(name: str, count: str, other: str | None) -> FieldBound:
    return FieldBound(
        name=name,
        rule="pairs",
        count=count,
        cap=NAMED_CAP,
        source=() if other is None else (other,),
    )


def _unmatched(own: str, other: str, side: str) -> FieldBound:
    return FieldBound(
        name=f"{side}_unmatched_periods",
        rule="unmatched_periods",
        count=f"{side}_unmatched_period_count",
        cap=NAMED_CAP,
        source=(own, other),
    )


_AGGREGATE = (
    *_whole("resolved_unit"),
    _head("facet_selections"),
    _WARNINGS,
    *_whole(
        "realised_coverage_fraction",
        "skipped_cell_count",
        "expected_cell_count",
        "present_cell_count",
    ),
    _largest("group_summaries", "group_summary_count", "value"),
    *_window("collapsed_periods"),
    *_whole("period_label", "entity_count"),
    *_window("period_entities"),
    _EXCLUSIONS,
    _head("pooled_parties"),
)

_GROWTH = (
    *_whole("resolved_unit"),
    _head("facet_selections"),
    _WARNINGS,
    *_whole("window_start", "window_end"),
    _largest("entity_growths", "entity_growth_count", "growth_rate"),
    *_window("observed_periods"),
    *_whole("change"),
    _EXCLUSIONS,
    *_whole("entities_left_out"),
)

# What each side of a `compare` or `sum_of` measures and holds. `same_stat_var_cell_count`
# counts the result's cells whose two sides carry one StatVar (see the module docstring).
_SIDES = (
    *_heads("left_stat_vars", "right_stat_vars"),
    *_whole("same_stat_var_cell_count", "left_entities", "right_entities"),
)

_COMPARE = (
    *_whole("stat_var"),
    *_SIDES,
    *_whole("left_resolved_unit", "right_resolved_unit"),
    *_heads("left_facet_selections", "right_facet_selections"),
    _WARNINGS,
    *_window("left_periods", "right_periods", "intersected_periods"),
    *_whole("left_coverage_fraction", "right_coverage_fraction"),
    _largest("period_comparisons", "period_comparison_count", "delta"),
    _EXCLUSIONS,
)

_SUM_OF = (
    *_whole("stat_var"),
    *_SIDES,
    *_whole("unit"),
    *_heads("facet_selections", "left_facet_selections", "right_facet_selections"),
    _WARNINGS,
    *_window("left_periods", "right_periods", "intersected_periods"),
    *_whole("left_coverage_fraction", "right_coverage_fraction"),
    _largest("period_sums", "period_sum_count", "value"),
    _head("left_out", LIST_CAP, "left_out_count"),
    _EXCLUSIONS,
)

_TWO_SIDED = (
    *_whole(
        "stat_var",
        "numerator_stat_var",
        "denominator_stat_var",
        "numerator_resolved_unit",
        "denominator_resolved_unit",
    ),
    *_heads("numerator_facet_selections", "denominator_facet_selections"),
    _WARNINGS,
    *_window("numerator_periods", "denominator_periods", "matched_periods"),
    *_whole("numerator_coverage_fraction", "denominator_coverage_fraction"),
    _head("unmatched_keys", NAMED_CAP, "unmatched_key_count"),
    _head("keys_without_shared_period", NAMED_CAP, "key_without_shared_period_count"),
    _pairs("numerator_only_periods", "numerator_only_key_count", "denominator_periods"),
    _pairs(
        "denominator_only_periods", "denominator_only_key_count", "numerator_periods"
    ),
    FieldBound(
        name="coverage",
        rule="object",
        fields=(
            *_whole("entities", "entities_with_fewer_periods", "periods"),
            *_window("period_entities"),
        ),
    ),
    _EXCLUSIONS,
    *_heads("numerator_pooled", "denominator_pooled"),
    _unmatched("numerator_periods", "denominator_periods", "numerator"),
    _unmatched("denominator_periods", "numerator_periods", "denominator"),
)

_SHARE_OF = (
    *_TWO_SIDED,
    FieldBound(
        name="period_shares",
        rule="key_periods",
        count="period_share_count",
        cap=LIST_CAP * PERIOD_CAP,
        measure="percent",
    ),
    _stated("key_count", "period_shares"),
    _stated("key_share_counts", "period_shares", cap=LIST_CAP),
    _stated("first_share", "period_shares"),
    _stated("latest_share", "period_shares"),
)

_QUOTIENT_OF = (
    *_TWO_SIDED,
    *_whole("unit"),
    _head("facet_selections"),
    _largest("period_quotients", "period_quotient_count", "quotient"),
    _stated("key_count", "period_quotients"),
    _head("keys_with_zero_denominator", NAMED_CAP, "key_with_zero_denominator_count"),
    FieldBound(name="zero_denominator_cells", rule="dropped"),
    _stated("zero_denominator_cell_count", "zero_denominator_cells"),
    _stated(
        "zero_denominator_periods",
        "zero_denominator_cells",
        cap=NAMED_CAP,
        count="zero_denominator_period_count",
    ),
)

_JOIN = (
    *_whole("left_resolved_unit", "right_resolved_unit"),
    *_heads("left_facet_selections", "right_facet_selections"),
    _WARNINGS,
    *_heads("join_keys", "right_key_columns"),
    _largest("matched_keys", "matched_key_count", "larger_side"),
    *_whole(
        "left_dropped_key_count",
        "right_dropped_key_count",
        "left_unmatched_entity_count",
        "right_unmatched_entity_count",
    ),
    _EXCLUSIONS,
)

_FILTER = (
    *_whole("total_row_count", "kept_row_count", "dropped_row_count"),
    _largest("kept_row_summaries", "kept_row_summary_count", "value"),
    _EXCLUSIONS,
    *_heads("units", "unmatched_breakdown_values"),
)

_PAIRED = (
    *_whole("stat_var", "data_side"),
    *_SIDES,
    *_whole("unit", "left_resolved_unit", "right_resolved_unit"),
    *_heads("facet_selections", "left_facet_selections", "right_facet_selections"),
    _WARNINGS,
    *_window("left_periods", "right_periods", "intersected_periods"),
    *_whole("left_coverage_fraction", "right_coverage_fraction"),
    _largest("cells", "cell_count", "value"),
    _head("left_unmatched_keys", NAMED_CAP, "left_unmatched_key_count"),
    _head("right_unmatched_keys", NAMED_CAP, "right_unmatched_key_count"),
    _head("keys_without_shared_period", NAMED_CAP, "key_without_shared_period_count"),
    _pairs("left_only_periods", "left_only_key_count", None),
    _pairs("right_only_periods", "right_only_key_count", None),
    _EXCLUSIONS,
    _stated("member_count", "cells", "keys_without_shared_period"),
)

_RANK = (
    *_whole("resolved_unit"),
    _head("facet_selections"),
    _WARNINGS,
    *_whole("aggregation", "window_start", "window_end"),
    *_window("periods_in_window"),
    *_whole("expected_cell_count", "present_cell_count", "overall_coverage_fraction"),
    FieldBound(
        name="entity_ranks",
        rule="rank_blocks",
        count="entity_rank_count",
        cap=PERIOD_CAP * LIST_CAP,
        source=("per_period", "limit"),
    ),
    _stated("kept_rank_count", "entity_ranks"),
    _stated("rank_blocks", "entity_ranks", cap=PERIOD_CAP, count="rank_block_count"),
    *_whole("per_period", "limit"),
    _EXCLUSIONS,
    *_whole("window_period_count"),
    FieldBound(name="private_parties", rule="named_parties", source=("entity_ranks",)),
)

# Every field a bounded result states or leaves out, by summary kind (`summary_kind`).
SUMMARY_TABLE: Mapping[str, tuple[FieldBound, ...]] = {
    "aggregate": _AGGREGATE,
    "growth": _GROWTH,
    "compare": _COMPARE,
    "sum_of": _SUM_OF,
    "share_of": _SHARE_OF,
    "quotient_of": _QUOTIENT_OF,
    "join": _JOIN,
    "filter": _FILTER,
    "rank": _RANK,
    PAIRED: _PAIRED,
}

_PAIRED_VERBS = frozenset({"compare", "sum_of"})


def summary_kind(summary: Mapping[str, Any]) -> str:
    """The `SUMMARY_TABLE` kind `summary` is bounded under: `PAIRED` for a `compare`
    or `sum_of` whose parameters set `on`, else its verb."""
    verb = summary.get("verb")
    parameters = summary.get("parameters")
    if (
        verb in _PAIRED_VERBS
        and isinstance(parameters, Mapping)
        and parameters.get("on")
    ):
        return PAIRED
    return str(verb)


def is_bounded(summary: Mapping[str, Any]) -> bool:
    """Whether `summary` is bounded: it states `bounded`, or `detail_omitted` in its
    place."""
    return BOUNDED_MEMBER in summary or DETAIL_OMITTED_MEMBER in summary


def summary_bytes(summary: Mapping[str, Any]) -> int:
    """The length of `summary` as compact UTF-8 JSON, which `SUMMARY_MAX_BYTES`
    bounds."""
    text = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    return len(text.encode("utf-8"))


def period_window(count: int, cap: int = PERIOD_CAP) -> list[int]:
    """The positions a `period_window` cut keeps of `count` entries: every one when
    `count` is at most `cap`, else the first and the latest `cap - 1`."""
    if count <= cap:
        return list(range(count))
    return [0, *range(count - cap + 1, count)]


def preview_counts(sizes: Sequence[int], cap: int) -> list[int]:
    """How many of each partition's `sizes` entries a preview of `cap` shows: each
    partition's first entry in order while the cap allows, then each one's next, and so
    on, so every rank depth is shown across partitions before the next."""
    counts = [0] * len(sizes)
    left = cap
    while left:
        grown = False
        for index, size in enumerate(sizes):
            if left and counts[index] < size:
                counts[index] += 1
                left -= 1
                grown = True
        if not grown:
            break
    return counts


def bound_summary(summary: Mapping[str, Any]) -> dict[str, Any]:
    """`summary`, a verb call's summary, in its bounded form (see the module docstring).

    A bounded summary (`is_bounded`) is returned as given. A full one states its result
    under `result`, which the bounded form replaces with `bounded`, and carries
    `CAP_STAMPS`. Past `SUMMARY_MAX_BYTES` the bounded form is its header alone, and
    past it again its minimal header, so the summary returned never passes the
    ceiling.

    Raises:
        MalformedSummaryError: The summary names no kind `SUMMARY_TABLE` holds, its
            result is not an object, the result states a fact only a bounded result
            states, a field a cut reads is not of its type, or the minimal header's
            identity members alone pass `SUMMARY_MAX_BYTES`.
    """
    if is_bounded(summary):
        return dict(summary)
    kind = summary_kind(summary)
    table = SUMMARY_TABLE.get(kind)
    if table is None:
        raise MalformedSummaryError(("verb",), f"no bounded form for the kind {kind!r}")
    result = summary.get(FULL_MEMBER)
    if not isinstance(result, Mapping):
        raise MalformedSummaryError((FULL_MEMBER,), "the result is an object")
    if stated := [name for name in _bounded_only(table) if name in result]:
        raise MalformedSummaryError(
            (FULL_MEMBER, stated[0]), "a full result states a fact of a bounded one"
        )
    parameters = summary.get("parameters")
    partition_by = (
        _partition_by(parameters)
        if kind == "rank" and isinstance(parameters, Mapping)
        else ()
    )
    try:
        bounded = _bounded(result, table, partition_by=partition_by)
    except _MalformedError as exc:
        raise MalformedSummaryError((FULL_MEMBER, *exc.loc), exc.message) from None
    header = {name: value for name, value in summary.items() if name != FULL_MEMBER}
    stated = {**header, BOUNDED_MEMBER: bounded, **CAP_STAMPS}
    if summary_bytes(stated) <= SUMMARY_MAX_BYTES:
        return stated
    warnings = bounded.get("warnings", [])
    omitted = {
        **header,
        "warnings": warnings,
        DETAIL_OMITTED_MEMBER: {"code": OVER_BUDGET_CODE},
        **CAP_STAMPS,
    }
    if summary_bytes(omitted) <= SUMMARY_MAX_BYTES:
        return omitted
    minimal = _minimal_header(summary, warnings)
    if summary_bytes(minimal) > SUMMARY_MAX_BYTES:
        raise MalformedSummaryError((), "the minimal header passes SUMMARY_MAX_BYTES")
    return minimal


def _minimal_header(
    summary: Mapping[str, Any], warnings: Sequence[Any]
) -> dict[str, Any]:
    """The summary's minimal header: `MINIMAL_HEADER_MEMBERS` as given, the count of its
    role keys, its first `LIST_CAP` warnings cut to `WARNING_TEXT_CAP` characters, and
    its exclusions as rows per reason and side."""
    minimal = {
        name: summary[name] for name in MINIMAL_HEADER_MEMBERS if name in summary
    }
    role_keys = summary.get("role_keys")
    if _is_list(role_keys):
        minimal["role_key_count"] = len(role_keys)
    return {
        **minimal,
        "warnings": [
            str(warning)[:WARNING_TEXT_CAP] for warning in warnings[:LIST_CAP]
        ],
        "warning_count": len(warnings),
        "exclusion_counts": _exclusion_counts(summary.get("exclusions") or ()),
        DETAIL_OMITTED_MEMBER: {"code": OVER_BUDGET_CODE},
        **CAP_STAMPS,
    }


def _exclusion_counts(exclusions: object) -> list[dict[str, Any]]:
    """The rows `exclusions` leaves out per reason and side, in the order each pair
    first appears."""
    if not _is_list(exclusions):
        raise MalformedSummaryError(("exclusions",), "exclusions is a JSON array")
    rows: dict[tuple[object, object], int] = {}
    for position, exclusion in enumerate(exclusions):
        loc = ("exclusions", position)
        if not isinstance(exclusion, Mapping):
            raise MalformedSummaryError(loc, "an exclusion is an object")
        reason, side = exclusion.get("reason"), exclusion.get("side")
        if not isinstance(reason, str) or not (side is None or isinstance(side, str)):
            raise MalformedSummaryError(loc, "an exclusion names its reason and side")
        try:
            counted = _integer(exclusion.get("rows"), (*loc, "rows"))
        except _MalformedError as exc:
            raise MalformedSummaryError(exc.loc, exc.message) from None
        rows[reason, side] = rows.get((reason, side), 0) + counted
    return [
        {"reason": reason, "side": side, "rows": count}
        for (reason, side), count in rows.items()
    ]


def _bounded_only(table: Iterable[FieldBound]) -> list[str]:
    """The members only a bounded result states: each count and each stated fact."""
    names: list[str] = []
    for bound in table:
        if bound.rule in ("stated", "unmatched_periods"):
            names.append(bound.name)
        if bound.count is not None:
            names.append(bound.count)
    return names


def _partition_by(parameters: Mapping[str, Any]) -> tuple[str, ...]:
    partition_by = parameters.get("partition_by") or ()
    if not isinstance(partition_by, list | tuple) or not all(
        isinstance(column, str) for column in partition_by
    ):
        raise MalformedSummaryError(
            ("parameters", "partition_by"), "partition_by is a list of columns"
        )
    return tuple(partition_by)


class _MalformedError(Exception):
    """A full result whose bound cannot read the value at `loc`."""

    def __init__(self, loc: tuple[str | int, ...], message: str) -> None:
        self.loc = loc
        self.message = message
        super().__init__(message)


# --- reading the full result -------------------------------------------------------


def _plain(value: Any) -> Any:
    """`value` as plain JSON: a mapping a dict, a sequence other than text a list."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [_plain(item) for item in value]
    return value


def _is_list(value: object) -> TypeGuard[Sequence[Any]]:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _listed(result: Mapping[str, Any], name: str) -> Sequence[Any]:
    value = result[name]
    if not _is_list(value):
        raise _MalformedError((name,), "a list of a result is a JSON array")
    return value


def _entry(listed: Sequence[Any], name: str, position: int) -> Mapping[str, Any]:
    entry = listed[position]
    if not isinstance(entry, Mapping):
        raise _MalformedError(
            (name, position), "an entry of a result's list is an object"
        )
    return entry


def _number(value: object, loc: tuple[str | int, ...]) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _MalformedError(loc, "the value is a JSON number")
    return value


def _integer(value: object, loc: tuple[str | int, ...]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _MalformedError(loc, "the value is an integer")
    return value


def _text(value: object, loc: tuple[str | int, ...]) -> str:
    if not isinstance(value, str):
        raise _MalformedError(loc, "the value is a string")
    return value


def _field(listed: Sequence[Any], name: str, position: int, field_name: str) -> object:
    return _entry(listed, name, position).get(field_name)


def _numbers(listed: Sequence[Any], name: str, field_name: str) -> list[float]:
    return [
        _number(
            _field(listed, name, position, field_name), (name, position, field_name)
        )
        for position in range(len(listed))
    ]


def _pair(value: object, loc: tuple[str | int, ...]) -> tuple[str, str]:
    if not _is_list(value) or len(value) != 2:
        raise _MalformedError(loc, "a key pair is a [column, value] array")
    column, cell = value
    return _text(column, loc), _text(cell, loc)


def _key(value: object, loc: tuple[str | int, ...]) -> KeyPairs:
    if not _is_list(value):
        raise _MalformedError(loc, "a key is an array of [column, value] pairs")
    return tuple(_pair(pair, loc) for pair in value)


def _entry_key(
    listed: Sequence[Any], name: str, position: int, field_name: str
) -> KeyPairs:
    """The key `field_name` of `name`'s entry at `position`, `()` when absent."""
    entry = _entry(listed, name, position)
    return _key(entry.get(field_name, ()), (name, position, field_name))


def _period_list(result: Mapping[str, Any], name: str) -> list[str]:
    listed = _listed(result, name)
    return [_text(period, (name, position)) for position, period in enumerate(listed)]


def _largest_positions(sizes: Sequence[float], cap: int) -> list[int]:
    """The positions of the `cap` largest `sizes`, ties going to the earlier, in order.
    `heapq.nlargest` breaks ties as a stable descending sort does."""
    if len(sizes) <= cap:
        return list(range(len(sizes)))
    return sorted(heapq.nlargest(cap, range(len(sizes)), key=sizes.__getitem__))


def _key_json(key: KeyPairs) -> list[list[str]]:
    return [list(pair) for pair in key]


# --- the rules ---------------------------------------------------------------------


@dataclass(kw_only=True)
class _Context:
    """What one rule passes to a later one: the key pairs a rank's shown ranks and named
    partitions name, for `named_parties`."""

    partition_by: tuple[str, ...]
    named: set[tuple[str, str]] = field(default_factory=set)


def _bounded(
    result: Mapping[str, Any],
    table: Sequence[FieldBound],
    *,
    partition_by: tuple[str, ...],
) -> dict[str, Any]:
    context = _Context(partition_by=partition_by)
    bounded: dict[str, Any] = {}
    for bound in table:
        if bound.rule in ("stated", "unmatched_periods"):
            if all(name in result for name in bound.source):
                bounded |= _RULES[bound.rule](result, bound, context)
        elif bound.name in result:
            bounded |= _RULES[bound.rule](result, bound, context)
    return bounded


def _rule_whole(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    value = result[bound.name]
    if _is_list(value):
        raise _MalformedError((bound.name,), "the field is stated whole and is no list")
    return {bound.name: _plain(value)}


def _rule_every(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    return {bound.name: _plain(_listed(result, bound.name))}


def _rule_dropped(
    _result: Mapping[str, Any], _bound: FieldBound, _: _Context
) -> dict[str, Any]:
    return {}


def _kept(
    listed: Sequence[Any], bound: FieldBound, positions: Iterable[int]
) -> dict[str, Any]:
    assert bound.count is not None
    return {
        bound.name: [_plain(listed[position]) for position in positions],
        bound.count: len(listed),
    }


def _rule_head(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    listed = _listed(result, bound.name)
    assert bound.cap is not None
    return _kept(listed, bound, range(min(bound.cap, len(listed))))


def _rule_window(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    listed = _listed(result, bound.name)
    return _kept(listed, bound, period_window(len(listed)))


def _sizes(listed: Sequence[Any], name: str, measure: str) -> list[float]:
    if measure == "larger_side":
        lefts = _numbers(listed, name, "left_value")
        rights = _numbers(listed, name, "right_value")
        return [
            max(abs(left), abs(right))
            for left, right in zip(lefts, rights, strict=True)
        ]
    return [abs(value) for value in _numbers(listed, name, measure)]


def _rule_largest(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    listed = _listed(result, bound.name)
    assert bound.measure is not None
    kept = (
        range(len(listed))
        if len(listed) <= LIST_CAP
        else _largest_positions(_sizes(listed, bound.name, bound.measure), LIST_CAP)
    )
    return _kept(listed, bound, kept)


def _key_window(positions: Sequence[int], sizes: Sequence[float]) -> list[int]:
    """Of one key's shares at `positions`, those a `key_periods` cut keeps: every one up
    to `PERIOD_CAP`, else the first, the largest (the earliest of equal ones), and the
    latest up to `PERIOD_CAP`, in list order."""
    if len(positions) <= PERIOD_CAP:
        return list(positions)
    largest = max(range(len(positions)), key=lambda i: (sizes[positions[i]], -i))
    chosen = {0, largest}
    at = len(positions) - 1
    while len(chosen) < PERIOD_CAP:
        chosen.add(at)
        at -= 1
    return [positions[i] for i in sorted(chosen)]


def _rule_key_periods(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    name = bound.name
    shares = _listed(result, name)
    keys = [
        _entry_key(shares, name, position, "key") for position in range(len(shares))
    ]
    stated: dict[str, Any] = {"key_count": len(set(keys))}
    sizes = [abs(value) for value in _numbers(shares, name, "percent")]
    if not any(keys):
        kept = _largest_positions(sizes, LIST_CAP)
        if shares:
            stated |= {
                "first_share": _plain(shares[0]),
                "latest_share": _plain(shares[-1]),
            }
        return _kept(shares, bound, kept) | stated | {"key_share_counts": []}
    by_key: dict[KeyPairs, list[int]] = {}
    for position, key in enumerate(keys):
        by_key.setdefault(key, []).append(position)
    ordered = list(by_key)
    largest = [
        max(0.0, *(sizes[position] for position in by_key[key])) for key in ordered
    ]
    shown = [ordered[i] for i in _largest_positions(largest, LIST_CAP)]
    kept = sorted(
        position for key in shown for position in _key_window(by_key[key], sizes)
    )
    counts = [{"key": _key_json(key), "count": len(by_key[key])} for key in shown]
    return _kept(shares, bound, kept) | stated | {"key_share_counts": counts}


def _rule_pairs(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    """Each (key, periods) pair of `bound.name` as its facts, cut first to the periods
    `bound.source` reports when it names a list."""
    name = bound.name
    other = set(_period_list(result, bound.source[0])) if bound.source else None
    facts: list[dict[str, Any]] = []
    count = 0
    for position, pair in enumerate(_listed(result, name)):
        if not _is_list(pair) or len(pair) != 2:
            raise _MalformedError(
                (name, position), "a one-sided pair is a [key, periods] array"
            )
        key = _key(pair[0], (name, position, 0))
        if not _is_list(pair[1]):
            raise _MalformedError(
                (name, position, 1), "a one-sided pair's periods are an array"
            )
        periods = [
            _text(period, (name, position, 1, i)) for i, period in enumerate(pair[1])
        ]
        if other is not None:
            periods = [period for period in periods if period in other]
        if not periods:
            continue
        count += 1
        if len(facts) < NAMED_CAP:
            facts.append(
                {
                    "key": _key_json(key),
                    "period_count": len(periods),
                    "first": min(periods),
                    "last": max(periods),
                }
            )
    assert bound.count is not None
    return {name: facts, bound.count: count}


def _rule_unmatched(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    own, other = bound.source
    reported = set(_period_list(result, other))
    unmatched = [
        period for period in _period_list(result, own) if period not in reported
    ]
    assert bound.count is not None
    return {bound.name: unmatched[:NAMED_CAP], bound.count: len(unmatched)}


def _rule_object(
    result: Mapping[str, Any], bound: FieldBound, context: _Context
) -> dict[str, Any]:
    value = result[bound.name]
    if not isinstance(value, Mapping):
        raise _MalformedError((bound.name,), "the field is an object")
    try:
        inner = _bounded(value, bound.fields, partition_by=context.partition_by)
    except _MalformedError as exc:
        raise _MalformedError((bound.name, *exc.loc), exc.message) from None
    return {bound.name: inner}


def _rank_block(
    keys: Mapping[int, KeyPairs],
    positions: Sequence[int],
    *,
    period: str | None,
    within: frozenset[str],
) -> tuple[dict[str, Any], list[int], set[tuple[str, str]]]:
    """One rank block's facts as JSON, the positions of the ranks it shows, and the key
    pairs its named omitted partitions name. Unpartitioned, a block shows its first
    `LIST_CAP` ranks; partitioned, the ranks `preview_counts` shares across its
    partitions, and names the first `LIST_CAP` partitions it omits."""
    block: dict[str, Any] = {"time_period": period, "count": len(positions)}
    if not within:
        return block, list(positions[:LIST_CAP]), set()
    groups: dict[KeyPairs, list[int]] = {}
    for position in positions:
        key = tuple(pair for pair in keys[position] if pair[0] in within)
        groups.setdefault(key, []).append(position)
    counts = preview_counts([len(group) for group in groups.values()], LIST_CAP)
    shown: list[int] = []
    partitions: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    named: set[tuple[str, str]] = set()
    for (key, group), count in zip(groups.items(), counts, strict=True):
        if count:
            shown.extend(group[:count])
            partitions.append({"key": _key_json(key), "count": len(group)})
            continue
        if len(omitted) < LIST_CAP:
            named.update(key)
        omitted.append({"key": _key_json(key), "count": len(group)})
    block |= {
        "partition_count": len(groups),
        "partitions": partitions,
        "omitted_partitions": omitted[:LIST_CAP],
        "omitted_partition_count": len(omitted),
    }
    return block, shown, named


def _rule_rank_blocks(
    result: Mapping[str, Any], bound: FieldBound, context: _Context
) -> dict[str, Any]:
    """The ranks within `limit` in blocks, one per period under `per_period` and one
    otherwise; the first block and the latest `PERIOD_CAP - 1` by period are shown."""
    name = bound.name
    ranks = _listed(result, name)
    per_period = result.get("per_period")
    if not isinstance(per_period, bool):
        raise _MalformedError(("per_period",), "per_period is a boolean")
    limit = result.get("limit")
    if limit is None:
        kept = list(range(len(ranks)))
    else:
        limit = _integer(limit, ("limit",))
        kept = [
            position
            for position in range(len(ranks))
            if _integer(_field(ranks, name, position, "rank"), (name, position, "rank"))
            <= limit
        ]
    by_period: dict[str | None, list[int]] = {} if per_period else {None: []}
    for position in kept:
        period = (
            _text(
                _field(ranks, name, position, "time_period"),
                (name, position, "time_period"),
            )
            if per_period
            else None
        )
        by_period.setdefault(period, []).append(position)
    periods = list(by_period)
    order = sorted(range(len(periods)), key=lambda i: periods[i] or "")
    shown_blocks = {order[i] for i in period_window(len(order))}
    within = frozenset(context.partition_by)
    blocks: list[dict[str, Any]] = []
    shown: list[int] = []
    for index, period in enumerate(periods):
        if index not in shown_blocks:
            continue
        positions = by_period[period]
        keys = (
            {
                position: _entry_key(ranks, name, position, "entity_key")
                for position in positions
            }
            if within
            else {}
        )
        block, block_shown, named = _rank_block(
            keys, positions, period=period, within=within
        )
        blocks.append(block)
        shown.extend(block_shown)
        context.named |= named
    shown.sort()
    context.named |= {
        pair
        for position in shown
        for pair in _entry_key(ranks, name, position, "entity_key")
    }
    assert bound.count is not None
    return {
        name: [_plain(ranks[position]) for position in shown],
        bound.count: len(ranks),
        "kept_rank_count": len(kept),
        "rank_blocks": blocks,
        "rank_block_count": len(periods),
    }


def _rule_named_parties(
    result: Mapping[str, Any], bound: FieldBound, context: _Context
) -> dict[str, Any]:
    parties = _listed(result, bound.name)
    named = [
        _key_json((pair,))[0]
        for position, party in enumerate(parties)
        if (pair := _pair(party, (bound.name, position))) in context.named
    ]
    return {bound.name: named}


def _rule_stated(
    result: Mapping[str, Any], bound: FieldBound, _: _Context
) -> dict[str, Any]:
    """A stated fact with a reading of its own. The others are stated by the rule of
    the field they come from (`key_periods`, `rank_blocks`)."""
    reading = _STATED.get((bound.name, bound.source[0]))
    return {} if reading is None else reading(result)


def _member_count(result: Mapping[str, Any]) -> dict[str, Any]:
    cells = _listed(result, "cells")
    for position in range(len(cells)):
        if "key" not in _entry(cells, "cells", position):
            raise _MalformedError(
                ("cells", position, "key"), "a paired cell states its key"
            )
    keys = {
        _entry_key(cells, "cells", position, "key") for position in range(len(cells))
    }
    unshared = _listed(result, "keys_without_shared_period")
    return {"member_count": len(keys) + len(unshared)}


def _quotient_key_count(result: Mapping[str, Any]) -> dict[str, Any]:
    quotients = _listed(result, "period_quotients")
    keys = {
        _entry_key(quotients, "period_quotients", position, "key")
        for position in range(len(quotients))
    }
    return {"key_count": len(keys)}


def _zero_denominator_cells(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "zero_denominator_cell_count": len(_listed(result, "zero_denominator_cells"))
    }


def _zero_denominator_periods(result: Mapping[str, Any]) -> dict[str, Any]:
    name = "zero_denominator_cells"
    cells = _listed(result, name)
    periods = sorted(
        {
            _text(
                _field(cells, name, position, "time_period"),
                (name, position, "time_period"),
            )
            for position in range(len(cells))
        }
    )
    return {
        "zero_denominator_periods": periods[:NAMED_CAP],
        "zero_denominator_period_count": len(periods),
    }


_STATED: Mapping[tuple[str, str], Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    ("key_count", "period_quotients"): _quotient_key_count,
    ("member_count", "cells"): _member_count,
    ("zero_denominator_cell_count", "zero_denominator_cells"): _zero_denominator_cells,
    ("zero_denominator_periods", "zero_denominator_cells"): _zero_denominator_periods,
}


_RULES: Mapping[
    str, Callable[[Mapping[str, Any], FieldBound, _Context], dict[str, Any]]
] = {
    "whole": _rule_whole,
    "every": _rule_every,
    "dropped": _rule_dropped,
    "head": _rule_head,
    "largest": _rule_largest,
    "period_window": _rule_window,
    "key_periods": _rule_key_periods,
    "rank_blocks": _rule_rank_blocks,
    "pairs": _rule_pairs,
    "unmatched_periods": _rule_unmatched,
    "named_parties": _rule_named_parties,
    "object": _rule_object,
    "stated": _rule_stated,
}
