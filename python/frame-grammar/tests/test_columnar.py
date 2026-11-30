"""`Frame.from_table`, `Frame.num_rows`, `Frame.__hash__`, and the kernels in
`dfo_frame_grammar.columnar`: unit codes, distinct-unit mapping, and the
grammar collation sort keys, each checked against the row-at-a-time
behaviour it replaces."""

from __future__ import annotations

import random

import pyarrow as pa
import pytest
from dfo_spec_kit import place_type

from dfo_frame_grammar import arrow as arrow_module
from dfo_frame_grammar import columnar, grammar
from dfo_frame_grammar.arrow import build_frame_from_arrow
from dfo_frame_grammar.columnar import (
    array_kernel,
    collation_keys,
    collation_sort_keys,
    fill_empty_enrichment,
    map_units,
    unit_cells,
    unit_codes,
)
from dfo_frame_grammar.frame import (
    Frame,
    canonical_frame_bytes,
    canonical_frame_schema,
    unit_cell_array,
    widen_frame_table,
)
from dfo_frame_grammar.grammar import FrameError

_NFC_ROLE = "Caf\u00e9"  # codespell:ignore
_NFD_ROLE = "Cafe\u0301"

_UNIT_REQUEST_TYPE = pa.struct(
    [
        ("currency", pa.string()),
        ("prices", pa.string()),
        ("base_year", pa.int64()),
    ]
)


def _row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "stat_var": "dcid:X",
        "provider": "country/FRA",
        "time_period": "2015",
        "value": 1.0,
    }
    row.update(overrides)
    return row


def _mixed_unit_frame() -> Frame:
    units = [
        None,
        "ZZZ",
        "AAA",
        {"currency": "USD", "prices": "constant", "base_year": 2},
        {"currency": "USD", "prices": "constant", "base_year": 10},
        {"currency": "EUR", "prices": "current"},
        {"numerator": "ZZZ", "denominator": {"stat_var": "dcid:A"}},
        {"numerator": "AAA", "denominator": {"stat_var": "dcid:Z"}},
        {
            "numerator": {"currency": "USD", "prices": "constant", "base_year": 10},
            "denominator": "AAA",
        },
    ]
    rows = [
        _row(unit=unit, time_period=str(2000 + year))
        for unit in units
        for year in range(3)
    ]
    return Frame.build(role_keys=["provider"], rows=rows)


class TestFromTable:
    def test_wraps_a_canonical_table(self) -> None:
        built = _mixed_unit_frame()
        wrapped = Frame.from_table(columns=built.columns, table=built.table)
        assert wrapped == built

    def test_refuses_a_table_whose_schema_differs(self) -> None:
        built = _mixed_unit_frame()
        value_index = built.columns.index(grammar.VALUE_COLUMN)
        loose = built.table.set_column(
            value_index,
            grammar.VALUE_COLUMN,
            built.table.column(value_index).cast(pa.float32()),
        )
        with pytest.raises(FrameError) as excinfo:
            Frame.from_table(columns=built.columns, table=loose)
        assert excinfo.value.category == "schema_violation"

    @pytest.mark.parametrize(
        "columns",
        [
            ("provider", "stat_var", "time_period", "value", "unit"),
            (
                "stat_var",
                "recipient",
                "provider",
                "time_period",
                "value",
                "unit",
                "measurementMethod",
                "provenance",
                "status",
            ),
            ("stat_var", "time_period", "value", "unit", "status"),
        ],
        ids=["reserved-out-of-order", "roles-unsorted", "facets-missing"],
    )
    def test_refuses_columns_that_are_not_a_derived_order(
        self, columns: tuple[str, ...]
    ) -> None:
        schema = canonical_frame_schema(columns)
        with pytest.raises(FrameError) as excinfo:
            Frame.from_table(columns=columns, table=schema.empty_table())
        assert excinfo.value.category == "schema_violation"


class TestNumRowsAndHash:
    def test_neither_reads_rows(self, monkeypatch: pytest.MonkeyPatch) -> None:
        frame = _mixed_unit_frame()

        def fail(_self: Frame) -> object:
            raise AssertionError("read Frame.rows")

        monkeypatch.setattr(Frame, "rows", property(fail))
        assert frame.num_rows == 27
        hash(frame)

    def test_equal_frames_with_different_chunking_hash_equal(self) -> None:
        frame = _mixed_unit_frame()
        rechunked = Frame.from_table(
            columns=frame.columns,
            table=pa.concat_tables([frame.table.slice(0, 5), frame.table.slice(5)]),
        )
        assert rechunked == frame
        assert hash(rechunked) == hash(frame)

    def test_equal_frames_rebuilt_from_batches_hash_equal(self) -> None:
        frame = _mixed_unit_frame()
        batched = Frame.from_table(
            columns=frame.columns,
            table=pa.Table.from_batches(frame.table.to_batches(max_chunksize=4)),
        )
        assert batched.table.column(0).num_chunks > 1
        assert batched == frame
        assert hash(batched) == hash(frame)

    def test_distinct_one_row_frames_of_one_shape_hash_apart(self) -> None:
        frames = [
            Frame.build(role_keys=["provider"], rows=[_row(value=float(index))])
            for index in range(2000)
        ]
        assert len({hash(frame) for frame in frames}) == len(frames)

    def test_unit_cells_hash_by_content(self) -> None:
        units = [
            None,
            "USD",
            {"currency": "USD", "prices": "constant", "base_year": 2015},
            {"currency": "USD", "prices": "constant", "base_year": 2020},
        ]
        frames = [
            Frame.build(role_keys=["provider"], rows=[_row(unit=unit)])
            for unit in units
        ]
        assert len({hash(frame) for frame in frames}) == len(frames)

    def test_an_empty_frame_hashes(self) -> None:
        frame = Frame.build(role_keys=["provider"], rows=[])
        assert hash(frame) == hash(Frame.build(role_keys=["provider"], rows=[]))


def _random_unit_request_array(rng: random.Random, size: int) -> pa.Array:
    """A unit-request struct with top-level nulls, null leaves, and stale
    child values under a null parent."""
    currencies = [rng.choice(["USD", "EUR", None]) for _ in range(size)]
    prices = [rng.choice(["current", "constant", None]) for _ in range(size)]
    years = [rng.choice([2, 10, None]) for _ in range(size)]
    mask = pa.array([rng.random() < 0.2 for _ in range(size)])
    return pa.StructArray.from_arrays(
        [
            pa.array(currencies, pa.string()),
            pa.array(prices, pa.string()),
            pa.array(years, pa.int64()),
        ],
        fields=list(_UNIT_REQUEST_TYPE),
        mask=mask,
    )


class TestUnitCodes:
    @pytest.mark.parametrize("seed", range(20))
    def test_codes_agree_with_to_pylist(self, seed: int) -> None:
        rng = random.Random(seed)
        values = _random_unit_request_array(rng, rng.randint(0, 80))
        codes = unit_codes(values)
        python = values.to_pylist()
        code_list = codes.codes.to_pylist()

        first_seen: dict[object, int] = {}
        for index, value in enumerate(python):
            first_seen.setdefault(repr(value), index)
        assert codes.count == len(first_seen)
        assert codes.first_rows.to_pylist() == sorted(first_seen.values())
        for index, value in enumerate(python):
            assert code_list[index] == code_list[first_seen[repr(value)]]
        assert list(dict.fromkeys(code_list)) == list(range(codes.count))

    def test_canonical_unit_column(self) -> None:
        frame = _mixed_unit_frame()
        unit = frame.table.column(grammar.UNIT_COLUMN)
        codes = unit_codes(unit)
        assert codes.count == 9
        cells = unit_cells(unit, codes)
        rows = [row[frame.columns.index(grammar.UNIT_COLUMN)] for row in frame.rows]
        assert [cells[code] for code in codes.codes.to_pylist()] == rows

    def test_composed_units_code_by_value(self) -> None:
        person = grammar.StatVarPart("dcid:Count_Person")
        cells = [
            grammar.ComposedUnit("USDollar", person),
            grammar.ComposedUnit("USDollar", "dcid:Count_Person"),
            grammar.ComposedUnit("USDollar", person),
            grammar.ComposedUnit(person, "USDollar"),
            grammar.ComposedUnit(grammar.UnitRequest("USD", "current"), person),
            "USDollar",
            grammar.ComposedUnit("USDollar", person),
        ]
        unit = pa.concat_arrays([unit_cell_array(cell, 1) for cell in cells])
        codes = unit_codes(unit)
        assert codes.codes.to_pylist() == [0, 1, 0, 2, 3, 4, 0]
        assert unit_cells(unit, codes) == list(dict.fromkeys(cells))

    @pytest.mark.parametrize(
        ("stored", "category"),
        [
            pytest.param(
                {"ref": None, "request": None, "composed": None},
                "schema_violation",
                id="no-member",
            ),
            pytest.param(
                {"ref": "USDollar", "composed": '{"numerator":"a","denominator":"b"}'},
                "schema_violation",
                id="two-members",
            ),
            pytest.param({"ref": ""}, "schema_violation", id="empty-ref"),
            pytest.param(
                {"request": {"currency": "usd", "prices": "current"}},
                "invalid_unit",
                id="request-outside-its-form",
            ),
            pytest.param(
                {"request": {"currency": "USD", "prices": "constant"}},
                "invalid_unit",
                id="constant-without-base-year",
            ),
            pytest.param({"composed": "not json"}, "invalid_unit", id="not-json"),
            pytest.param({"composed": "[" * 100_000}, "invalid_unit", id="too-deep"),
            pytest.param(
                {"composed": '{"numerator":' + "9" * 5000 + ',"denominator":"b"}'},
                "invalid_unit",
                id="integer-past-the-digit-limit",
            ),
            pytest.param(
                {"composed": '{"numerator":"a","numerator":"c","denominator":"b"}'},
                "invalid_unit",
                id="repeated-member",
            ),
            pytest.param({"composed": '"USDollar"'}, "invalid_unit", id="a-ref"),
            pytest.param(
                {"composed": '{"numerator":"a"}'}, "invalid_unit", id="one-side"
            ),
            pytest.param(
                {"composed": '{"numerator":"a","denominator":{"stat_var":3}}'},
                "invalid_unit",
                id="stat-var-not-text",
            ),
        ],
    )
    def test_unit_cells_refuses_a_stored_cell_outside_its_forms(
        self, stored: dict[str, object], category: str
    ) -> None:
        unit_type = canonical_frame_schema(("unit",)).field("unit").type
        unit = pa.array([stored, {"ref": "USDollar"}], unit_type)
        with pytest.raises(FrameError) as excinfo:
            unit_cells(unit, unit_codes(unit))
        assert excinfo.value.category == category

    def test_unit_cells_reads_each_distinct_cell_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        read: list[object] = []
        original = columnar._canonical_unit_from_mapping

        def counting(value: object) -> object:
            read.append(value)
            return original(value)

        monkeypatch.setattr(columnar, "_canonical_unit_from_mapping", counting)
        unit = unit_cell_array("USDollar", 1000)
        unit_cells(unit, unit_codes(unit))
        assert len(read) == 1

    def test_an_all_null_child_keeps_null_structs_distinct(self) -> None:
        inner = pa.struct([("x", pa.string())])
        values = pa.array(
            [
                None,
                {"a": None, "inner": None},
                {"a": None, "inner": {"x": None}},
                {"a": None, "inner": None},
                {"a": None, "inner": {"x": None}},
                None,
            ],
            pa.struct([("a", pa.string()), ("inner", inner)]),
        )
        assert unit_codes(values).codes.to_pylist() == [0, 1, 2, 1, 2, 0]
        all_null = pa.array([None, {"a": None, "inner": None}, None], values.type)
        assert unit_codes(all_null).codes.to_pylist() == [0, 1, 0]
        seen: list[object] = []
        map_units(values, seen.append, result_type=pa.null())
        assert seen == values.to_pylist()[:3]

    def test_an_all_null_unhashed_child_gets_one_code_per_row(self) -> None:
        values = pa.array(
            [{"a": "x", "items": None}, {"a": "x", "items": None}],
            pa.struct([("a", pa.string()), ("items", pa.list_(pa.int64()))]),
        )
        assert unit_codes(values).codes.to_pylist() == [0, 1]

    def test_signed_zero_floats_stay_distinct(self) -> None:
        codes = unit_codes(pa.array([0.0, -0.0, 0.0, None]))
        assert codes.codes.to_pylist() == [0, 1, 0, 2]

    def test_an_unhashed_leaf_type_gets_one_code_per_row(self) -> None:
        values = pa.array([[1], [1], None], pa.list_(pa.int64()))
        assert unit_codes(values).codes.to_pylist() == [0, 1, 2]

    def test_a_dictionary_column_codes_by_value(self) -> None:
        values = pa.array(["b", "a", "b", None]).dictionary_encode()
        assert unit_codes(values).codes.to_pylist() == [0, 1, 0, 2]

    def test_empty(self) -> None:
        codes = unit_codes(pa.array([], _UNIT_REQUEST_TYPE))
        assert codes.count == 0
        assert len(codes.codes) == 0

    def test_map_units_calls_once_per_distinct_value(self) -> None:
        values = pa.array(["a", "b", "a", None, "b"] * 100)
        seen: list[object] = []

        def upper(value: object) -> object:
            seen.append(value)
            return None if value is None else str(value).upper()

        mapped = map_units(values, upper, result_type=pa.string())
        assert seen == ["a", "b", None]
        assert mapped.to_pylist() == ["A", "B", "A", None, "B"] * 100


class TestUnitCellArray:
    @pytest.mark.parametrize(
        "cell",
        [
            None,
            "USDollar",
            grammar.UnitRequest("EUR", "constant", 2020),
            grammar.UnitRequest("USD", "current"),
            grammar.ComposedUnit(
                grammar.UnitRequest("EUR", "constant", 2020),
                grammar.StatVarPart("dcid:Count_Person"),
            ),
            grammar.ComposedUnit("USDollar", "Euro"),
        ],
    )
    @pytest.mark.parametrize("length", [0, 3])
    def test_matches_the_column_frame_build_gives_the_cell(
        self, cell: grammar.UnitCell | None, length: int
    ) -> None:
        frame = Frame.build(
            role_keys=["provider"],
            rows=[
                _row(unit=grammar.unit_cell_to_json(cell), time_period=str(2000 + year))
                for year in range(length)
            ],
        )
        array = unit_cell_array(cell, length)
        assert array.type == canonical_frame_schema(("unit",)).field("unit").type
        assert array.equals(frame.table.column("unit").combine_chunks())

    @pytest.mark.parametrize(
        "cell",
        [
            pytest.param(
                grammar.ComposedUnit(grammar.ComposedUnit("a", "b"), "c"),
                id="composed-side",
            ),
            pytest.param(grammar.StatVarPart("dcid:X"), id="top-level-stat-var-part"),
            pytest.param(
                grammar.ComposedUnit(grammar.StatVarPart("Count_Person"), "c"),
                id="stat-var-without-prefix",
            ),
            pytest.param(grammar.ComposedUnit("", "c"), id="empty-ref-side"),
            pytest.param(grammar.ComposedUnit("a", None), id="null-side"),
            pytest.param(grammar.ComposedUnit(7, "Euro"), id="int-side"),
            pytest.param(
                grammar.ComposedUnit({"currency": "USD", "prices": "current"}, "Euro"),
                id="json-form-side",
            ),
            pytest.param(grammar.ComposedUnit("Euro", ["USDollar"]), id="list-side"),
            pytest.param(
                grammar.ComposedUnit(grammar.StatVarPart(7), "Euro"),
                id="stat-var-not-a-string",
            ),
            pytest.param(grammar.UnitRequest(7, "current"), id="currency-not-a-string"),
            pytest.param(
                grammar.UnitRequest("USD", "constant", "2020"), id="base-year-a-string"
            ),
            pytest.param(grammar.UnitRequest("usd", "current"), id="invalid-request"),
            pytest.param("", id="empty-ref"),
            pytest.param("unit/e\u0301", id="non-nfc-ref"),
            pytest.param({"currency": "USD", "prices": "current"}, id="json-form"),
        ],
    )
    def test_refuses_a_cell_validation_would_not_return(self, cell: object) -> None:
        with pytest.raises(FrameError) as excinfo:
            unit_cell_array(cell, 1)  # ty: ignore[invalid-argument-type]
        assert excinfo.value.category == "invalid_unit"


class TestUnitColumnBytes:
    def test_ref_rows_cost_within_5_bytes_a_row_of_the_two_member_layout(
        self,
    ) -> None:
        # The difference pins the layout; absolute `nbytes` depends on
        # builder choices. `pa.array` gives every row its own buffers, and
        # the null `composed` member costs its 4-byte offset a row. The
        # default layout has no `recipe` child to pay for.
        rows = [{"ref": "USDollar"}] * 10_000
        two_member = pa.struct([("ref", pa.string()), ("request", _UNIT_REQUEST_TYPE)])
        canonical = canonical_frame_schema(("unit",)).field("unit").type
        extra = pa.array(rows, canonical).nbytes - pa.array(rows, two_member).nbytes
        assert extra <= 5 * len(rows)


_RECIPE_REQUEST = {"currency": "USD", "prices": "current", "recipe": "recipe/usd"}
_BASIS_REQUEST = {
    "currency": "NGN",
    "prices": "constant",
    "base_year": 2024,
    "deflation_basis": "donor",
}


class TestWidenFrameTable:
    """A table in each layout of the `unit` struct a release stored, rebuilt
    here from plain values, against the frame the same rows build. The two
    earlier layouts carry a `request` without `recipe`."""

    _TWO_MEMBER = pa.struct([("ref", pa.string()), ("request", _UNIT_REQUEST_TYPE)])
    _THREE_MEMBER = canonical_frame_schema(("unit",)).field("unit").type
    _RECIPE = canonical_frame_schema(("unit",), recipe=True).field("unit").type
    # The frame grammar 1.1.0 recipe layout: `request` carries `recipe` alone.
    _RECIPE_ONLY = pa.struct(
        [
            ("ref", pa.string()),
            ("request", pa.struct([*_UNIT_REQUEST_TYPE, ("recipe", pa.string())])),
            ("composed", pa.string()),
        ]
    )

    _UNITS = (
        None,
        "USDollar",
        {"currency": "EUR", "prices": "constant", "base_year": 2020},
        {"currency": "USD", "prices": "current"},
    )

    def _frame(self, units: tuple[object, ...] = _UNITS) -> Frame:
        return Frame.build(
            role_keys=["provider"],
            rows=[
                _row(unit=unit, time_period=str(2000 + year))
                for year, unit in enumerate(units)
            ],
        )

    def _stored(
        self,
        frame: Frame,
        layout: pa.DataType = _TWO_MEMBER,
        units: tuple[object, ...] = _UNITS,
    ) -> pa.Table:
        position = frame.columns.index(grammar.UNIT_COLUMN)
        tagged = pa.array(
            [
                None
                if unit is None
                else {"ref": unit}
                if isinstance(unit, str)
                else {"request": unit}
                for unit in units
            ],
            type=layout,
        )
        return frame.table.set_column(position, grammar.UNIT_COLUMN, tagged)

    @pytest.mark.parametrize(
        "layout", [_TWO_MEMBER, _THREE_MEMBER, _RECIPE_ONLY, _RECIPE]
    )
    @pytest.mark.parametrize("offset", [0, 1])
    def test_stored_table_wraps_as_the_frame_built_from_rows(
        self, offset: int, layout: pa.DataType
    ) -> None:
        frame = self._frame()
        stored = self._stored(frame, layout).slice(offset)
        expected = Frame.from_table(
            columns=frame.columns, table=frame.table.slice(offset)
        )
        wrapped = Frame.from_table(columns=frame.columns, table=stored)
        assert wrapped.table.schema == canonical_frame_schema(frame.columns)
        assert wrapped == expected
        assert canonical_frame_bytes(wrapped) == canonical_frame_bytes(expected)
        assert widen_frame_table(stored).schema == wrapped.table.schema

    @pytest.mark.parametrize(
        "layout", [_TWO_MEMBER, _THREE_MEMBER, _RECIPE_ONLY, _RECIPE]
    )
    def test_recipe_argument_widens_to_the_recipe_layout(
        self, layout: pa.DataType
    ) -> None:
        frame = self._frame()
        widened = widen_frame_table(self._stored(frame, layout), recipe=True)
        assert widened.schema == canonical_frame_schema(frame.columns, recipe=True)
        assert Frame.from_table(columns=frame.columns, table=widened) == frame

    @pytest.mark.parametrize(
        ("request_cell", "layout"),
        [
            (_RECIPE_REQUEST, _RECIPE_ONLY),
            (_RECIPE_REQUEST, _RECIPE),
            (_BASIS_REQUEST, _RECIPE),
        ],
    )
    def test_a_conversion_member_keeps_the_recipe_layout(
        self, request_cell: dict[str, object], layout: pa.DataType
    ) -> None:
        units = (*self._UNITS[:3], request_cell)
        frame = self._frame(units)
        recipe_schema = canonical_frame_schema(frame.columns, recipe=True)
        assert frame.table.schema == recipe_schema
        stored = self._stored(frame, layout, units)
        assert widen_frame_table(stored).schema == recipe_schema
        assert Frame.from_table(columns=frame.columns, table=stored) == frame

    def test_current_schema_is_returned_unchanged(self) -> None:
        table = _mixed_unit_frame().table
        assert widen_frame_table(table) is table

    def test_any_other_schema_refuses(self) -> None:
        stored = self._stored(self._frame())
        # The recipe `request` in the two-member struct: no release stored it.
        two_member_recipe = pa.struct(
            [("ref", pa.string()), ("request", self._RECIPE.field("request").type)]
        )
        for table in (
            stored.drop_columns(["status"]),
            stored.drop_columns(["unit"]),
            self._stored(self._frame(), two_member_recipe),
            stored.set_column(
                stored.schema.get_field_index("value"),
                "value",
                pa.array([1, 2, 3, 4], pa.int64()),
            ),
            stored.set_column(
                stored.schema.get_field_index("unit"),
                "unit",
                pa.array(["USDollar"] * 4),
            ),
        ):
            with pytest.raises(FrameError) as excinfo:
                widen_frame_table(table)
            assert excinfo.value.category == "schema_violation"
            with pytest.raises(FrameError) as excinfo:
                Frame.from_table(columns=self._frame().columns, table=table)
            assert excinfo.value.category == "schema_violation"


class TestDictionaryEncodedNestedUnitRequest:
    def test_builds_as_the_decoded_column_does(self) -> None:
        requests = pa.array(
            [
                {"currency": "USD", "prices": "constant", "base_year": 2020},
                {"currency": "EUR", "prices": "current", "base_year": None},
            ],
            _UNIT_REQUEST_TYPE,
        )
        indices = pa.array([0, 1, 0], pa.int32())
        encoded = pa.DictionaryArray.from_arrays(indices, requests)
        refs = pa.nulls(3, pa.string())

        def unit_column(request: pa.Array) -> pa.StructArray:
            return pa.StructArray.from_arrays([refs, request], names=["ref", "request"])

        def table(unit: pa.Array) -> pa.Table:
            return pa.table(
                {
                    "stat_var": ["dcid:X"] * 3,
                    "provider": ["country/A", "country/B", "country/C"],
                    "time_period": ["2015"] * 3,
                    "value": [1.0, 2.0, 3.0],
                    "unit": unit,
                }
            )

        decoded = requests.take(indices)
        got = build_frame_from_arrow(
            table(unit_column(encoded)), role_keys=["provider"]
        )
        expected = build_frame_from_arrow(
            table(unit_column(decoded)), role_keys=["provider"]
        )
        assert got == expected
        assert unit_codes(unit_column(encoded)).codes.to_pylist() == [0, 1, 0]


class TestBuilderNormalisesEachDistinctUnitOnce:
    def test_unit_request_normaliser_runs_per_distinct_value(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requests = [
            {"currency": "USD", "prices": "constant", "base_year": 2020},
            {"currency": "EUR", "prices": "current", "base_year": None},
            None,
        ]
        table = pa.table(
            {
                "stat_var": ["dcid:X"] * 300,
                "provider": [f"country/{i:03d}" for i in range(300)],
                "time_period": ["2015"] * 300,
                "value": [1.0] * 300,
                "unit": pa.array(
                    [requests[i % 3] for i in range(300)], _UNIT_REQUEST_TYPE
                ),
            }
        )
        calls = 0
        original = arrow_module._unit_request_from_mapping

        def counting(raw: object) -> grammar.UnitRequest | None:
            nonlocal calls
            calls += 1
            return original(raw)

        monkeypatch.setattr(arrow_module, "_unit_request_from_mapping", counting)
        frame = build_frame_from_arrow(table, role_keys=["provider"])
        assert calls == 3
        monkeypatch.undo()
        rows = table.to_pylist()
        for row in rows:
            if row["unit"] is not None:
                row["unit"] = {k: v for k, v in row["unit"].items() if v is not None}
        assert frame == Frame.build(role_keys=["provider"], rows=rows)

    def test_first_invalid_row_is_the_one_refused(self) -> None:
        table = pa.table(
            {
                "stat_var": ["dcid:X"] * 3,
                "provider": ["country/A", "country/B", "country/C"],
                "time_period": ["2015"] * 3,
                "value": [1.0] * 3,
                "unit": pa.array(
                    [
                        {"currency": "USD", "prices": "current", "base_year": None},
                        {"currency": "usd", "prices": "current", "base_year": None},
                        {"currency": "USD", "prices": "bogus", "base_year": None},
                    ],
                    _UNIT_REQUEST_TYPE,
                ),
            }
        )
        with pytest.raises(FrameError, match="ISO 4217"):
            build_frame_from_arrow(table, role_keys=["provider"])


class TestCollationSortKeys:
    @pytest.mark.parametrize("seed", range(20))
    def test_sorting_by_the_keys_matches_row_sort_key(self, seed: int) -> None:
        rng = random.Random(seed)
        frame = _mixed_unit_frame()
        table = frame.table.take(
            pa.array(rng.sample(range(frame.num_rows), frame.num_rows))
        )
        grain = [
            column
            for column in frame.columns
            if column not in (grammar.VALUE_COLUMN, grammar.STATUS_COLUMN)
        ]
        keys = collation_sort_keys(table, grain)
        indices = array_kernel(
            "sort_indices",
            keys,
            sort_keys=[(name, "ascending") for name in keys.column_names],
        )
        shuffled = Frame.from_table(columns=frame.columns, table=table)
        expected = sorted(
            range(table.num_rows),
            key=lambda i: grammar.row_sort_key(frame.columns, shuffled.rows[i]),
        )
        assert indices.to_pylist() == expected

    def test_string_nulls_sort_first_and_by_code_point(self) -> None:
        values = pa.array(["é", None, "z", "", "e"])
        rank, payload = collation_keys(values)
        table = pa.table({"rank": rank, "payload": payload})
        order = array_kernel(
            "sort_indices",
            table,
            sort_keys=[("rank", "ascending"), ("payload", "ascending")],
        )
        cells = values.to_pylist()
        expected = sorted(
            range(len(cells)), key=lambda i: grammar.cell_sort_key(cells[i])
        )
        assert order.to_pylist() == expected

    def test_unit_forms_rank_null_ref_request_composed(self) -> None:
        cells = [
            grammar.ComposedUnit("USDollar", grammar.StatVarPart("dcid:Count_Person")),
            grammar.UnitRequest("USD", "current"),
            "USDollar",
            None,
        ]
        unit = pa.concat_arrays([unit_cell_array(cell, 1) for cell in cells])
        rank, payload = collation_keys(unit)
        assert rank.to_pylist() == [3, 2, 1, 0]
        assert payload.to_pylist() == [
            b'{"denominator":{"stat_var":"dcid:Count_Person"},"numerator":"USDollar"}',
            b'{"currency":"USD","prices":"current"}',
            b"USDollar",
            b"",
        ]

    def test_no_columns_keeps_the_row_count(self) -> None:
        frame = _mixed_unit_frame()
        keys = collation_sort_keys(frame.table, [])
        assert keys.num_rows == frame.num_rows
        assert keys.num_columns == 0

    def test_refuses_a_type_without_a_grammar_collation(self) -> None:
        with pytest.raises(TypeError):
            collation_keys(pa.array([1.0]))


_PLACES = pa.array(["country/FRA", "country/DEU", "country/GHA"], pa.string())


def _enrichment_table(name: str, cells: pa.Array) -> pa.Table:
    return pa.table(
        {
            "stat_var": ["dcid:Count_Person"] * 3,
            "observationAbout": _PLACES,
            name: cells,
            "time_period": ["2020"] * 3,
            "value": [1, 2, 3],
        }
    )


def _buffer_addresses(column: pa.ChunkedArray) -> list[int | None]:
    return [
        None if buffer is None else buffer.address
        for chunk in column.chunks
        for buffer in chunk.buffers()
    ]


class TestFillEmptyEnrichment:
    @pytest.mark.parametrize(
        ("suffix", "fills"),
        [
            *(
                (suffix, ["untyped"] * 2)
                for suffix in grammar.ENRICHMENT_CATEGORY_SUFFIXES
            ),
            ("_party_whole", ["false", "false"]),
            *((suffix, ["untyped"] * 2) for suffix in grammar.ENRICHMENT_CODE_SUFFIXES),
            (grammar.ENRICHMENT_LABEL_SUFFIX, ["country/DEU", "country/GHA"]),
        ],
    )
    def test_fills_null_and_empty_cells_by_suffix(
        self, suffix: str, fills: list[str]
    ) -> None:
        name = f"observationAbout{suffix}"
        kept = "true" if suffix == grammar.ENRICHMENT_WHOLE_SUFFIX else "kept"
        table = _enrichment_table(name, pa.array([kept, None, ""], pa.string()))
        filled = fill_empty_enrichment(table, columns=[name])
        assert filled.column(name).to_pylist() == [kept, *fills]
        assert filled.schema.names == table.schema.names

    @pytest.mark.parametrize(
        "cells",
        [["true", "yes"], ["false", "True"], ["untyped", None]],
        ids=["other-word", "other-case", "untyped-beside-an-empty-cell"],
    )
    def test_refuses_a_whole_cell_neither_true_nor_false(
        self, cells: list[str | None]
    ) -> None:
        table = pa.table(
            {"lender": ["a", "b"], "lender_party_whole": pa.array(cells, pa.string())}
        )
        with pytest.raises(FrameError) as raised:
            fill_empty_enrichment(table, columns=["lender_party_whole"])
        assert raised.value.category == "schema_violation"

    def test_a_full_label_column_needs_no_role_column(self) -> None:
        table = pa.table({"lender_label": ["A", "B"]})
        assert fill_empty_enrichment(table, columns=["lender_label"]) is table

    def test_a_column_with_no_empty_cell_keeps_its_buffers(self) -> None:
        table = pa.table(
            {
                "observationAbout": _PLACES,
                "observationAbout_type": ["Country"] * 3,
                "observationAbout_label": ["France", "", "Ghana"],
            }
        )
        untouched = fill_empty_enrichment(table, columns=["observationAbout_type"])
        assert untouched is table
        filled = fill_empty_enrichment(
            table, columns=["observationAbout_type", "observationAbout_label"]
        )
        assert _buffer_addresses(filled.column("observationAbout_type")) == (
            _buffer_addresses(table.column("observationAbout_type"))
        )
        assert filled.column("observationAbout_label").to_pylist() == [
            "France",
            "country/DEU",
            "Ghana",
        ]

    @pytest.mark.parametrize("name", ["observationAbout_type", "observationAbout_iso3"])
    def test_refuses_a_non_string_column_with_or_without_an_empty_cell(
        self, name: str
    ) -> None:
        for cells in (pa.array([1, 2, 3]), pa.array([1, None, 3])):
            with pytest.raises(FrameError) as raised:
                fill_empty_enrichment(_enrichment_table(name, cells), columns=[name])
            assert raised.value.category == "schema_violation"

    def test_refuses_a_non_string_role_column_for_a_place_ref_column(self) -> None:
        table = pa.table(
            {"financingProvider": [1, 2], "financingProvider_label": ["", "Two"]}
        )
        with pytest.raises(FrameError) as raised:
            fill_empty_enrichment(table, columns=["financingProvider_label"])
        assert raised.value.category == "schema_violation"

    @pytest.mark.parametrize(
        ("table", "column"),
        [
            (pa.table({"financingProvider_label": [""]}), "financingProvider_label"),
            (pa.table({"financingProvider_name": ["x"]}), "financingProvider_name"),
            (pa.table({"financingProvider": ["x"]}), "financingProvider_type"),
            (
                pa.Table.from_arrays(
                    [pa.array(["x"]), pa.array(["T"]), pa.array(["U"])],
                    names=[
                        "financingProvider",
                        "financingProvider_type",
                        "financingProvider_type",
                    ],
                ),
                "financingProvider_type",
            ),
            (
                pa.Table.from_arrays(
                    [pa.array(["x"]), pa.array(["y"]), pa.array([""])],
                    names=[
                        "financingProvider",
                        "financingProvider",
                        "financingProvider_label",
                    ],
                ),
                "financingProvider_label",
            ),
            (
                pa.table(
                    {
                        "financingProvider": ["", "b"],
                        "financingProvider_label": [None, "B"],
                    }
                ),
                "financingProvider_label",
            ),
            (
                pa.table(
                    {
                        "financingProvider": [None, "b"],
                        "financingProvider_label": ["", "B"],
                    }
                ),
                "financingProvider_label",
            ),
        ],
        ids=[
            "role-column-absent",
            "no-enrichment-suffix",
            "column-absent",
            "column-repeated",
            "role-column-repeated",
            "ref-fill-from-empty-role-cell",
            "ref-fill-from-null-role-cell",
        ],
    )
    def test_refuses_a_column_it_cannot_read(
        self, table: pa.Table, column: str
    ) -> None:
        with pytest.raises(FrameError) as raised:
            fill_empty_enrichment(table, columns=[column])
        assert raised.value.category == "schema_violation"

    def test_null_typed_column_reads_its_fill_and_a_zero_row_one_stays(
        self,
    ) -> None:
        filled = fill_empty_enrichment(
            _enrichment_table("observationAbout_party_kind", pa.nulls(3)),
            columns=["observationAbout_party_kind"],
        )
        column = filled.column("observationAbout_party_kind")
        assert column.type == pa.string()
        assert column.to_pylist() == ["untyped"] * 3
        empty = pa.table({"observationAbout_type": pa.nulls(0)})
        filled = fill_empty_enrichment(empty, columns=["observationAbout_type"])
        assert filled.schema == pa.schema([("observationAbout_type", pa.string())])
        assert filled.num_rows == 0

    @pytest.mark.parametrize(
        ("cells", "result_type", "result"),
        [
            (
                pa.array(["Country", ""], pa.large_string()),
                pa.large_string(),
                ["Country", "untyped"],
            ),
            (
                pa.array(["Country", ""]).dictionary_encode(),
                pa.string(),
                ["Country", "untyped"],
            ),
            (
                pa.array(["Country", ""], pa.string_view()),
                pa.string(),
                ["Country", "untyped"],
            ),
            (
                pa.array(["Country", "City"]).dictionary_encode(),
                pa.string(),
                ["Country", "City"],
            ),
            (
                pa.array(["Country", "City"], pa.string_view()),
                pa.string(),
                ["Country", "City"],
            ),
        ],
        ids=[
            "large_string",
            "dictionary",
            "string_view",
            "dictionary-no-empty-cell",
            "string_view-no-empty-cell",
        ],
    )
    def test_text_encodings(
        self, cells: pa.Array, result_type: pa.DataType, result: list[str]
    ) -> None:
        table = pa.table(
            {"financingProvider": ["dcid:a", "dcid:b"], "financingProvider_type": cells}
        )
        filled = fill_empty_enrichment(table, columns=["financingProvider_type"])
        assert filled.schema.field("financingProvider_type").type == result_type
        assert filled.column("financingProvider_type").to_pylist() == result

    def test_refuses_a_bare_str_as_columns(self) -> None:
        table = pa.table(
            {"financingProvider": ["dcid:a"], "financingProvider_type": [""]}
        )
        with pytest.raises(TypeError):
            fill_empty_enrichment(table, columns="financingProvider_type")

    def test_an_empty_role_cell_on_a_row_with_a_ref_cell_is_left_alone(self) -> None:
        table = pa.table(
            {"financingProvider": ["", "dcid:b"], "financingProvider_label": ["A", ""]}
        )
        filled = fill_empty_enrichment(table, columns=["financingProvider_label"])
        assert filled.column("financingProvider_label").to_pylist() == ["A", "dcid:b"]

    def test_the_suffixes_name_every_enrichment_column_spec_kit_names(self) -> None:
        role = "financingProvider"
        named = {
            f"{role}{suffix}"
            for suffix in (
                *grammar.ENRICHMENT_CATEGORY_SUFFIXES,
                grammar.ENRICHMENT_WHOLE_SUFFIX,
            )
        }
        assert named == set(place_type.enrichment_columns(role))

    @pytest.mark.parametrize(
        "role_chunks",
        [[["dcid:a"], ["dcid:b", "dcid:c"]], [["dcid:a", "dcid:b"], ["dcid:c"]]],
        ids=["aligned", "misaligned"],
    )
    def test_reads_a_place_ref_row_by_row_and_keeps_the_chunks(
        self, role_chunks: list[list[str]]
    ) -> None:
        table = pa.table(
            {
                "financingProvider": pa.chunked_array(role_chunks),
                "financingProvider_label": pa.chunked_array(
                    [pa.array([None], pa.string()), pa.array(["", "C"])]
                ),
            }
        )
        filled = fill_empty_enrichment(table, columns=["financingProvider_label"])
        column = filled.column("financingProvider_label")
        assert column.to_pylist() == ["dcid:a", "dcid:b", "C"]
        assert [len(chunk) for chunk in column.chunks] == [1, 2]

    def test_a_category_fill_keeps_the_chunks(self) -> None:
        table = pa.table(
            {"financingProvider_type": pa.chunked_array([["Country", ""], [None]])}
        )
        filled = fill_empty_enrichment(table, columns=["financingProvider_type"])
        column = filled.column("financingProvider_type")
        assert column.to_pylist() == ["Country", "untyped", "untyped"]
        assert [len(chunk) for chunk in column.chunks] == [2, 1]

    @pytest.mark.parametrize(
        ("role", "role_cells", "label_cells", "fills"),
        [
            ("lender", ["dcid:a", "dcid:b"], [None, ""], ["dcid:a", "dcid:b"]),
            ("measurementMethod", [None, "m"], [None, "M"], ["untyped", "M"]),
            ("financingProvider", ["dcid:a", "b"], [None, "M"], ["dcid:a", "M"]),
        ],
        ids=["two-lenders-stay-apart", "null-facet-untyped", "place-label-ref"],
    )
    def test_an_empty_ref_cell_reads_its_role_cell_for_any_role(
        self,
        role: str,
        role_cells: list[str | None],
        label_cells: list[str | None],
        fills: list[str],
    ) -> None:
        name = f"{role}_label"
        table = pa.table(
            {
                role: pa.array(role_cells, pa.string()),
                name: pa.array(label_cells, pa.string()),
            }
        )
        filled = fill_empty_enrichment(table, columns=[name])
        assert filled.column(name).to_pylist() == fills

    @pytest.mark.parametrize(
        ("place_roles", "refused"),
        [((_NFC_ROLE,), True), ((_NFD_ROLE,), True), ((), False)],
        ids=["place-role-refuses", "place-role-nfd-refuses", "other-role-untyped"],
    )
    def test_place_roles_decide_a_row_whose_role_cell_is_empty(
        self, place_roles: tuple[str, ...], refused: bool
    ) -> None:
        role, name = _NFC_ROLE, f"{_NFC_ROLE}_label"
        table = pa.table({role: [None, "dcid:b"], name: ["", ""]})
        if refused:
            with pytest.raises(FrameError) as raised:
                fill_empty_enrichment(table, columns=[name], place_roles=place_roles)
            assert raised.value.category == "schema_violation"
            return
        filled = fill_empty_enrichment(table, columns=[name], place_roles=place_roles)
        assert filled.column(name).to_pylist() == ["untyped", "dcid:b"]

    def test_refuses_a_bare_str_as_place_roles(self) -> None:
        table = pa.table({"lender": ["dcid:a"], "lender_label": [""]})
        with pytest.raises(TypeError):
            fill_empty_enrichment(table, columns=["lender_label"], place_roles="lender")

    @pytest.mark.parametrize(
        ("table_role", "asked_role"),
        [("Cafe\u0301", "Caf\u00e9"), ("Caf\u00e9", "Cafe\u0301")],  # codespell:ignore
        ids=["table-nfd", "asked-nfd"],
    )
    def test_resolves_names_nfc_normalised(
        self, table_role: str, asked_role: str
    ) -> None:
        table = pa.table(
            {
                table_role: ["dcid:a"],
                f"{table_role}_type": pa.array([None], pa.string()),
            }
        )
        filled = fill_empty_enrichment(table, columns=[f"{asked_role}_type"])
        assert filled.schema.names == table.schema.names
        assert filled.column(f"{table_role}_type").to_pylist() == ["untyped"]

    @pytest.mark.parametrize(
        "columns",
        [["x_type", "x_type_label"], ["x_type_label", "x_type"]],
        ids=["role-first", "label-first"],
    )
    def test_a_ref_fill_reads_the_role_cells_passed_in(
        self, columns: list[str]
    ) -> None:
        # `x_type` is both a role and the type column of `x`; filling it first must
        # not hand its `untyped` fill to the label as a ref.
        table = pa.table(
            {"x": ["p", "q"], "x_type": ["", "b"], "x_type_label": ["", "B"]}
        )
        with pytest.raises(FrameError) as raised:
            fill_empty_enrichment(table, columns=columns, place_roles=("x_type",))
        assert raised.value.category == "schema_violation"

    def test_a_filled_table_builds_a_frame(self) -> None:
        names = ["observationAbout_type", "observationAbout_label"]
        table = _enrichment_table(names[0], pa.array(["Country", None, ""]))
        table = table.append_column(names[1], pa.array(["France", "", None]))
        with pytest.raises(FrameError):
            build_frame_from_arrow(table, role_keys=["observationAbout", *names])
        frame = build_frame_from_arrow(
            fill_empty_enrichment(table, columns=names),
            role_keys=["observationAbout", *names],
        )
        assert sorted(frame.table.column(names[1]).to_pylist()) == [
            "France",
            "country/DEU",
            "country/GHA",
        ]
