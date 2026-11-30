"""Grammar-aware Arrow kernels for frame construction and columnar consumers.

`Frame.build` and `build_frame_from_arrow` sort, deduplicate, and read the
`unit` column through these functions, so a consumer computing on
`Frame.table` that uses them orders rows and identifies units exactly as
frame construction does.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import pyarrow as pa
import pyarrow.compute as pc
from dfo_spec_kit.identity import canonicalize
from dfo_spec_kit.place_type import NOT_WHOLE_CELL, TYPED_ROLES, UNTYPED, WHOLE_CELL

from dfo_frame_grammar import grammar
from dfo_frame_grammar._unit_codec import (
    _canonical_unit_from_mapping,
    _unit_type,
    _without_nulls,
)
from dfo_frame_grammar.grammar import FrameError

__all__ = [
    "UnitCodes",
    "array_kernel",
    "call_kernel",
    "collation_keys",
    "collation_sort_keys",
    "fill_empty_enrichment",
    "map_units",
    "scalar_kernel",
    "unit_cells",
    "unit_codes",
    "unit_column_cells",
]

_UNIT_TYPES = (_unit_type(recipe=False), _unit_type(recipe=True))
_SAME_WIDTH_INT = {16: pa.int16(), 32: pa.int32(), 64: pa.int64()}


def call_kernel(name: str, *args: object, **kwargs: object) -> object:
    """Call the `pyarrow.compute` function `name`, including those PyArrow's
    type stubs omit, and return its result untyped."""
    return cast("Callable[..., object]", getattr(pc, name))(*args, **kwargs)


def array_kernel(name: str, *args: object, **kwargs: object) -> pa.Array:
    """`call_kernel` for a function that returns one `pa.Array`.

    Raises:
        AssertionError: the function returned anything else, such as a
            `pa.ChunkedArray` for a chunked argument.
    """
    result = call_kernel(name, *args, **kwargs)
    assert isinstance(result, pa.Array)
    return result


def scalar_kernel(name: str, *args: object, **kwargs: object) -> pa.Scalar:
    """`call_kernel` for a function that returns one `pa.Scalar`."""
    result = call_kernel(name, *args, **kwargs)
    assert isinstance(result, pa.Scalar)
    return result


def _combined(values: pa.Array | pa.ChunkedArray) -> pa.Array:
    return values.combine_chunks() if isinstance(values, pa.ChunkedArray) else values


def _is_text_type(data_type: pa.DataType) -> bool:
    """Whether a column of `data_type` holds text, the type a role column
    takes: string, large string, string view, or a dictionary of them."""
    if pa.types.is_dictionary(data_type):
        return _is_text_type(data_type.value_type)
    return (
        pa.types.is_string(data_type)
        or pa.types.is_large_string(data_type)
        or pa.types.is_string_view(data_type)
    )


def _normalize_schema_names(table: pa.Table) -> dict[str, str]:
    """Return NFC-normalised source names, refusing collisions."""
    raw_by_norm: dict[str, str] = {}
    for raw_name in table.schema.names:
        norm = (
            raw_name
            if unicodedata.is_normalized("NFC", raw_name)
            else unicodedata.normalize("NFC", raw_name)
        )
        if norm in raw_by_norm and raw_by_norm[norm] != raw_name:
            raise FrameError(
                "schema_violation",
                f"column names {raw_name!r} and {raw_by_norm[norm]!r} "
                "collide after NFC normalisation",
            )
        if norm in raw_by_norm:
            raise FrameError("schema_violation", f"duplicate column name {raw_name!r}")
        raw_by_norm[norm] = raw_name
    return raw_by_norm


def _enrichment_parts(column: str) -> tuple[str, str]:
    """The role and the suffix of the enrichment column `column`."""
    for suffix in grammar.ENRICHMENT_SUFFIXES:
        role = column.removesuffix(suffix)
        if role and role != column:
            return role, suffix
    raise FrameError(
        "schema_violation",
        f"column {column!r} ends in none of the enrichment suffixes "
        f"{grammar.ENRICHMENT_SUFFIXES!r}",
    )


def _text_column(
    table: pa.Table, raw_by_norm: Mapping[str, str], name: str, *, what: str
) -> pa.ChunkedArray:
    """The column of `table` whose NFC-normalised name is `name`
    (`raw_by_norm` maps each normalised name to the raw one), refused unless
    it holds text or only nulls. `what` names the column's part in the
    refusal: "enrichment column" or "role column"."""
    if name not in raw_by_norm:
        raise FrameError("schema_violation", f"table has no {what} {name!r}")
    values = table.column(raw_by_norm[name])
    if not (_is_text_type(values.type) or pa.types.is_null(values.type)):
        raise FrameError(
            "schema_violation",
            f"{what} {name!r} must be a string, got arrow type {values.type!r}",
        )
    return values


def _empty(values: pa.Array | pa.ChunkedArray) -> pa.Array | pa.ChunkedArray:
    """Whether each cell of the text `values` is null or the empty string."""
    result = call_kernel(
        "or_kleene",
        call_kernel("is_null", values),
        call_kernel("equal", values, pa.scalar("", values.type)),
    )
    assert isinstance(result, pa.Array | pa.ChunkedArray)
    return result


def _any(values: pa.Array | pa.ChunkedArray) -> bool:
    return bool(scalar_kernel("any", values).as_py())


def fill_empty_enrichment(
    table: pa.Table,
    *,
    columns: Iterable[str],
    place_roles: Collection[str] = TYPED_ROLES,
) -> pa.Table:
    """`table` with each null or empty cell of the enrichment `columns`
    filled, so that `build_frame_from_arrow` can take them as role keys.

    Each column is named `<role><suffix>` (`grammar.ENRICHMENT_SUFFIXES`).
    An empty `<role>_type`, `<role>_party_kind`, `<role>_party_class`,
    `<role>_iso2` or `<role>_iso3` cell reads `dfo_spec_kit.place_type.UNTYPED`,
    and an empty `<role>_party_whole` cell reads
    `dfo_spec_kit.place_type.NOT_WHOLE_CELL` (`false`), since that column
    holds `true` and `false` and nothing else; a non-empty whole cell holding
    anything else is refused. An ISO column holds codes, and a place with no
    code has none to give it, so the empty cells of several places share one
    `UNTYPED` group: a group-by over the ISO column merges them. dfo-apis
    refuses such a group-by with `role_ambiguous`, so the label column, which
    keeps the places apart, is the one to group by.

    An empty `<role>_label` cell reads the same row's `<role>` cell wherever
    that cell holds a value, for any role: a place's own ref, as the graph
    names a node with no display name by its dcid, or a lender's own code. A
    label takes the role cell because it names its members: two lenders, or
    two places, with no label stay two groups in a step over the column.
    Where the role cell is null or empty too, `place_roles` decides (by
    default `dfo_spec_kit.place_type.TYPED_ROLES`, NFC-normalised on entry):
    the row of a role in it is refused, since every place has a ref, and the
    row of any other role, a null facet such as `measurementMethod`, reads
    `UNTYPED`.

    Column names resolve NFC-normalised, as `build_frame_from_arrow` resolves
    them, so a name in `columns` finds the table's column in either form.

    Each column is filled on its own, from the role columns of the `table`
    passed in, so any order of `columns` gives the same result. A
    filled column keeps its position, field name and chunks. A string or
    large string column keeps its type, and one with no null or empty cell
    comes back as the same Arrow array; a table whose columns are all such
    comes back as `table` itself. A dictionary, string view or null-typed
    column always comes back as a string column, whether or not it held an
    empty cell.

    A column of any other type is refused, as `build_frame_from_arrow`
    refuses it as a role column, whether or not it holds an empty cell.

    Raises:
        TypeError: `columns` or `place_roles` is a bare `str`, which would
            read as its characters.
        FrameError: `schema_violation` for a column `table` lacks, column
            names that repeat after NFC normalisation, a name with no
            enrichment suffix, a label column whose role column `table` lacks,
            a column or role column that holds neither text nor only nulls,
            a label cell to fill whose place role cell is null or empty, or a
            `_party_whole` cell other than `true`, `false` or an empty one.
    """
    if isinstance(columns, str):
        raise TypeError("columns must be an iterable of column names, not a str")
    if isinstance(place_roles, str):
        raise TypeError("place_roles must be a collection of role names, not a str")
    place_roles = frozenset(unicodedata.normalize("NFC", r) for r in place_roles)
    source = table
    raw_by_norm = _normalize_schema_names(source)
    for name in dict.fromkeys(unicodedata.normalize("NFC", c) for c in columns):
        role, suffix = _enrichment_parts(name)
        values = _text_column(source, raw_by_norm, name, what="enrichment column")
        recast = not (
            pa.types.is_string(values.type) or pa.types.is_large_string(values.type)
        )
        if recast:
            values = values.cast(pa.string())
        empties = [_empty(chunk) for chunk in values.chunks]
        raw_name = raw_by_norm[name]
        if suffix == grammar.ENRICHMENT_WHOLE_SUFFIX:
            _refuse_other_whole_cells(name, values, empties)
        if not any(_any(empty) for empty in empties):
            if recast:
                table = _set_column(table, raw_name, values)
            continue
        if suffix == grammar.ENRICHMENT_WHOLE_SUFFIX:
            constant = pa.scalar(NOT_WHOLE_CELL, values.type)
        else:
            constant = pa.scalar(UNTYPED, values.type)
        # A label reads its role column only once it has a cell to fill.
        ref = (
            _text_column(source, raw_by_norm, role, what="role column")
            if suffix == grammar.ENRICHMENT_LABEL_SUFFIX
            else None
        )
        filled = []
        offset = 0
        for chunk, empty in zip(values.chunks, empties, strict=True):
            fill: pa.Array | pa.Scalar = constant
            if ref is not None:
                refs = _combined(ref.slice(offset, len(chunk))).cast(values.type)
                no_ref = _empty(refs)
                if role not in place_roles:
                    fill = array_kernel("if_else", no_ref, constant, refs)
                elif _any(call_kernel("and_kleene", empty, no_ref)):
                    raise FrameError(
                        "schema_violation",
                        f"enrichment column {name!r} has an empty cell on a row "
                        f"whose place role column {role!r} is empty, so no ref "
                        "fills it",
                    )
                else:
                    fill = refs
            filled.append(array_kernel("if_else", empty, fill, chunk))
            offset += len(chunk)
        table = _set_column(table, raw_name, pa.chunked_array(filled, type=values.type))
    return table


def _refuse_other_whole_cells(
    name: str, values: pa.ChunkedArray, empties: list[pa.Array | pa.ChunkedArray]
) -> None:
    """Refuse a `_party_whole` cell that is neither empty, `WHOLE_CELL` nor
    `NOT_WHOLE_CELL`."""
    allowed = pa.array([WHOLE_CELL, NOT_WHOLE_CELL], values.type)
    for chunk, empty in zip(values.chunks, empties, strict=True):
        known = call_kernel("is_in", chunk, value_set=allowed)
        if _any(call_kernel("invert", call_kernel("or_kleene", empty, known))):
            raise FrameError(
                "schema_violation",
                f"enrichment column {name!r} holds a cell other than "
                f"{WHOLE_CELL!r}, {NOT_WHOLE_CELL!r} or an empty one",
            )


def _set_column(
    table: pa.Table, name: str, values: pa.Array | pa.ChunkedArray
) -> pa.Table:
    index = table.schema.get_field_index(name)
    field = table.schema.field(index).with_type(values.type)
    return table.set_column(index, field, values)


@dataclass(frozen=True, slots=True)
class UnitCodes:
    """One dense integer code per row: rows that share a code hold
    identical values.

    Attributes:
        codes: `int64`, one per row. Codes run from 0 to `count - 1` in order
            of each value's first occurrence.
        first_rows: `int64`, one per code: the row index of that code's
            first occurrence, ascending.
    """

    codes: pa.Array
    first_rows: pa.Array

    @property
    def count(self) -> int:
        """The number of distinct values."""
        return len(self.first_rows)


def _dense(key: pa.Array) -> pa.Array:
    encoded = array_kernel("dictionary_encode", key, null_encoding="encode")
    assert isinstance(encoded, pa.DictionaryArray)
    return array_kernel("cast", encoded.indices, pa.int64())


def _leaf_codes(values: pa.Array) -> pa.Array:
    """Dense codes for one non-struct array, null its own code.

    Floats are coded by bit pattern, so `-0.0` and `0.0` stay distinct as
    they are in `to_pylist`. A type outside the hashed set gets one code per
    row: never merging two rows keeps the codes exact at the cost of
    deduplication.
    """
    data_type = values.type
    if not _is_hashed(data_type):
        return pa.array(range(len(values)), type=pa.int64())
    if pa.types.is_floating(data_type):
        return _dense(values.view(_SAME_WIDTH_INT[data_type.bit_width]))
    return _dense(values)


def _is_hashed(data_type: pa.DataType) -> bool:
    """Whether equal rows of `data_type` share a code: a leaf type in the
    hashed set, or a struct or dictionary of nothing else."""
    if isinstance(data_type, pa.StructType):
        return all(_is_hashed(field.type) for field in data_type)
    if isinstance(data_type, pa.DictionaryType):
        return _is_hashed(data_type.value_type)
    return (
        pa.types.is_null(data_type)
        or pa.types.is_boolean(data_type)
        or pa.types.is_integer(data_type)
        or pa.types.is_floating(data_type)
        or pa.types.is_string(data_type)
        or pa.types.is_large_string(data_type)
        or pa.types.is_binary(data_type)
        or pa.types.is_large_binary(data_type)
    )


def _combine_codes(left: pa.Array, right: pa.Array) -> pa.Array:
    """Dense codes for the pair of two dense code arrays.

    Re-encoding after each pair keeps every intermediate key below
    ``rows * (rows + 1)``, so any number of leaves combines without int64
    overflow.
    """
    if not len(right):
        return right
    width = cast(int, scalar_kernel("max", right).as_py()) + 1
    key = array_kernel(
        "add", array_kernel("multiply", left, pa.scalar(width, pa.int64())), right
    )
    return _dense(key)


def _row_codes(values: pa.Array) -> pa.Array:
    if isinstance(values, pa.DictionaryArray):
        # `take` decodes any value type; Arrow has no cast from a
        # dictionary of structs or lists to its value type.
        return _row_codes(array_kernel("take", values.dictionary, values.indices))
    if not pa.types.is_struct(values.type):
        return _leaf_codes(values)
    assert isinstance(values, pa.StructArray)
    # `flatten` carries the struct's own nulls into each child, and the
    # validity code separates a null struct from one whose children are
    # all null.
    codes = _dense(array_kernel("is_valid", values))
    for child in values.flatten():
        # An all-null child of a hashed type gives every row one code, so
        # the rows partition the same without it.
        if child.null_count == len(child) and _is_hashed(child.type):
            continue
        codes = _combine_codes(codes, _row_codes(child))
    return codes


def unit_codes(unit: pa.Array | pa.ChunkedArray) -> UnitCodes:
    """Code each row of `unit` by value, reading the struct's leaf columns.

    PyArrow cannot `dictionary_encode`, `unique`, or `group_by` a struct
    column, so this combines the dictionary codes of every leaf column, and
    each struct level's validity, into one key per row. Two rows share a
    code exactly when every leaf holds the same value and the same nulls.
    Float leaves compare by bit pattern: `-0.0` and `0.0` get separate
    codes, and NaNs with the same bits share one. A leaf of a type outside
    the hashed set (null, boolean, integer, floating, string, binary) gets
    a fresh code on every row, which keeps the codes exact at the cost of
    deduplication. The canonical `unit` struct has only string and integer
    leaves.

    Accepts any Arrow array. Engines use the codes to test unit membership
    and heterogeneity without reading rows: `count` distinct units, and
    `unit_cells` for their values.
    """
    values = _combined(unit)
    codes = _row_codes(values)
    grouped = (
        pa.table({"code": codes, "row": pa.array(range(len(codes)), pa.int64())})
        .group_by("code", use_threads=False)
        .aggregate([("row", "min")])
        .sort_by("code")
    )
    return UnitCodes(codes=codes, first_rows=grouped.column("row_min").combine_chunks())


def map_units(
    unit: pa.Array | pa.ChunkedArray,
    function: Callable[[object], object],
    *,
    result_type: pa.DataType,
) -> pa.Array:
    """Apply `function` once per distinct value of `unit` and take the
    results back to one per row.

    `function` receives each distinct value as `to_pylist` reads it, in
    order of first occurrence, so the first value it refuses belongs to the
    earliest refused row.
    """
    values = _combined(unit)
    codes = unit_codes(values)
    distinct = array_kernel("take", values, codes.first_rows).to_pylist()
    mapped = pa.array([function(value) for value in distinct], type=result_type)
    return array_kernel("take", mapped, codes.codes)


def unit_cells(
    unit: pa.Array | pa.ChunkedArray, codes: UnitCodes
) -> list[grammar.UnitCell | None]:
    """The distinct cells of a canonical `unit` column, indexed by code.

    Each cell has the form `Frame.rows` gives it: a ref string, a
    `grammar.UnitRequest`, a `grammar.ComposedUnit`, or `None`.
    """
    distinct = array_kernel("take", _combined(unit), codes.first_rows).to_pylist()
    return [_canonical_unit_from_mapping(value) for value in distinct]


def unit_column_cells(
    unit: pa.Array | pa.ChunkedArray, *, json_form: bool = False
) -> list[object]:
    """Each row's cell of a canonical `unit` column, read through
    `unit_cells`, so each distinct struct value is validated once and the
    rows that share it share one object.

    A cell has the form `Frame.rows` gives it, or with `json_form` its JSON
    form as `json.loads` parses its JCS text: a ref string, a mapping with
    sorted keys, or `None`.

    Raises:
        FrameError: For a stored value outside the `unit` cell's forms
            (`unit_cells`).
    """
    codes = unit_codes(unit)
    distinct: list[object] = list(unit_cells(unit, codes))
    if json_form:
        distinct = [
            _parsed_json_form(cast("grammar.UnitCell | None", cell))
            for cell in distinct
        ]
    return [distinct[code] for code in codes.codes.to_pylist()]


def _parsed_json_form(cell: grammar.UnitCell | None) -> object:
    """`cell`'s JSON form as `json.loads` parses its JCS text."""
    if cell is None or isinstance(cell, str):
        return cell
    return json.loads(canonicalize(cell.as_json()))


def _request_payload_of(value: object) -> bytes | None:
    if value is None:
        return None
    request = cast("Mapping[str, object]", value)
    return canonicalize(
        grammar.unit_request_from_json(_without_nulls(request)).as_json()
    )


def _unit_payload(unit: pa.Array) -> pa.Array:
    """Binary payload per row: UTF-8 of the ref, JCS of the request or the
    composed unit, or empty for a null unit. Within one rank, byte order is
    the grammar's code-point order.

    The `composed` member already holds the JCS text, so only request rows
    reach Python, once per distinct request."""
    refs, requests, composed = (
        array_kernel("struct_field", unit, member)
        for member in ("ref", "request", "composed")
    )
    payload = array_kernel(
        "cast", array_kernel("coalesce", refs, composed), pa.binary()
    )
    if scalar_kernel("any", array_kernel("is_valid", requests)).as_py():
        payload = array_kernel(
            "coalesce",
            payload,
            map_units(requests, _request_payload_of, result_type=pa.binary()),
        )
    return array_kernel("fill_null", payload, b"")


def _rank(*conditions: pa.Array) -> pa.Array:
    """`int8` rank: the index of the first true condition, else their count."""
    rank: pa.Array | pa.Scalar = pa.scalar(len(conditions), pa.int8())
    for position in reversed(range(len(conditions))):
        rank = array_kernel(
            "if_else", conditions[position], pa.scalar(position, pa.int8()), rank
        )
    assert isinstance(rank, pa.Array)
    return rank


def collation_keys(values: pa.Array | pa.ChunkedArray) -> tuple[pa.Array, pa.Array]:
    """Rank and payload arrays whose ascending lexicographic order is the
    grammar's `cell_sort_key` order over `values`.

    A string column ranks null (0) before any string (1), with the payload
    the string itself or `""` for null; Arrow compares strings by UTF-8
    bytes, which is code-point order. A canonical `unit` column ranks null
    (0), then a ref (1), then a unit request (2), then a composed unit
    (3), with the payload its UTF-8 ref or the JCS bytes of the request or
    composed unit. Two rows are equal under the grammar exactly when both
    arrays are equal.

    Raises:
        TypeError: `values` is neither a string column nor the canonical
            `unit` struct.
    """
    array = _combined(values)
    if pa.types.is_string(array.type):
        is_null = array_kernel("is_null", array)
        return _rank(is_null), array_kernel("fill_null", array, "")
    if array.type in _UNIT_TYPES:
        is_null = array_kernel("is_null", array)
        has_ref, has_request = (
            array_kernel("is_valid", array_kernel("struct_field", array, member))
            for member in ("ref", "request")
        )
        return _rank(is_null, has_ref, has_request), _unit_payload(array)
    raise TypeError(f"no grammar collation for arrow type {array.type!r}")


def collation_sort_keys(table: pa.Table, columns: Sequence[str]) -> pa.Table:
    """A table of `collation_keys` for each of `columns`, in order.

    Sorting ascending by every column of the result, in order, orders rows
    as `grammar.row_sort_key` does when `columns` is the grain (every column
    except `value`, `status` and `reporting_organisation`). To reverse one column, sort both of its
    arrays descending. The result has as many rows as `table`, and no
    columns when `columns` is empty.
    """
    keys = table.select([])
    for position, column in enumerate(columns):
        rank, payload = collation_keys(table.column(column))
        keys = keys.append_column(f"__collate_{position}_rank", rank)
        keys = keys.append_column(f"__collate_{position}_payload", payload)
    return keys


def _grain_columns(columns: Sequence[str]) -> list[str]:
    """The grain: every column of `columns` except `value`, `status` and
    `reporting_organisation`, the columns `grammar.row_sort_key` keys."""
    return [column for column in columns if column not in grammar._NON_GRAIN_COLUMNS]


def _sort_and_check(table: pa.Table, *, columns: Sequence[str]) -> pa.Table:
    """`table` sorted by `collation_sort_keys` over its grain, the order
    `grammar.row_sort_key` gives, for both frame builders.

    Raises:
        FrameError: `duplicate_row_key` when two rows share a grain.
    """
    keys = collation_sort_keys(table, _grain_columns(columns))
    indices = array_kernel(
        "sort_indices",
        keys,
        sort_keys=[(name, "ascending") for name in keys.column_names],
    )
    sorted_table = table.take(indices)
    if sorted_table.num_rows < 2:
        return sorted_table
    duplicate: pa.Array | None = None
    for key in keys.take(indices).columns:
        value = _combined(key)
        equal = array_kernel("equal", value.slice(1), value.slice(0, len(value) - 1))
        duplicate = (
            equal if duplicate is None else array_kernel("and_kleene", duplicate, equal)
        )
    assert duplicate is not None
    if scalar_kernel("any", duplicate).as_py():
        raise FrameError(
            "duplicate_row_key",
            "two rows share the same grain (every cell except value, status and "
            "reporting_organisation)",
        )
    return sorted_table
