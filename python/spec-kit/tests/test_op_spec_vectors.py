"""`dfo_spec_kit.op_spec_vectors`: the packaged op-spec hash vectors and their loader."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, get_args

import pytest

from dfo_spec_kit import op_spec_vectors
from dfo_spec_kit.op_spec_vectors import (
    FailureKind,
    OpSpecFeature,
    load_op_spec_hash_vectors,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CANONICAL = _REPO_ROOT / "vectors" / "op-spec" / "hash-vectors.json"
_SCHEMA = _REPO_ROOT / "schemas" / "vectors" / "op-spec-hash-vectors.schema.json"
_RAW = json.loads(_CANONICAL.read_text(encoding="utf-8"))


def _first(classification: str) -> int:
    return next(
        i
        for i, item in enumerate(_RAW["vectors"])
        if item["classification"] == classification
    )


_POSITIVE = _first("positive")
_NEGATIVE = _first("negative")


def test_the_loader_returns_every_vector_in_file_order() -> None:
    names = [vector.name for vector in load_op_spec_hash_vectors()]
    assert names == [item["name"] for item in _RAW["vectors"]]


def _carries(op_spec: Mapping[str, Any], feature: str) -> bool:
    # The grammar's paths for a feature: a top-level `on` or `rolling`, and the
    # `rolling` of a threshold in `predicates`.
    if feature in op_spec:
        return True
    predicates = op_spec.get("predicates")
    return (
        feature == "rolling"
        and isinstance(predicates, list)
        and any(isinstance(p, Mapping) and "rolling" in p for p in predicates)
    )


def test_a_vector_requires_each_feature_its_op_spec_uses() -> None:
    # A vector whose op-spec carries a feature at one of its paths requires it; a
    # fixed twin of a rolling vector requires `rolling` too.
    vectors = load_op_spec_hash_vectors()
    features = {feature for vector in vectors for feature in vector.requires}
    for feature in features:
        assert any(_carries(vector.op_spec, feature) for vector in vectors), feature
    for vector in vectors:
        used = {feature for feature in features if _carries(vector.op_spec, feature)}
        assert used <= set(vector.requires), vector.name


def test_the_loader_closes_the_sets_the_schema_closes() -> None:
    schema = json.loads(_SCHEMA.read_text(encoding="utf-8"))
    vector = schema["$defs"]["vector"]
    negative = next(
        b
        for b in vector["oneOf"]
        if b["properties"]["classification"] == {"const": "negative"}
    )
    assert set(get_args(OpSpecFeature.__value__)) == set(
        vector["properties"]["requires"]["items"]["enum"]
    )
    assert set(get_args(FailureKind.__value__)) == set(
        negative["properties"]["expected_failure_kind"]["enum"]
    )


def _drop(index: int, member: str) -> Callable[[dict[str, Any]], None]:
    return lambda raw: raw["vectors"][index].pop(member)


def _set(index: int, member: str, value: object) -> Callable[[dict[str, Any]], None]:
    return lambda raw: raw["vectors"][index].update({member: value})


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda raw: raw.update(format_version=2), id="format-version"),
        pytest.param(lambda raw: raw.update(identity_version="ops2"), id="identity"),
        pytest.param(_set(_POSITIVE, "classification", "skip"), id="classification"),
        pytest.param(_drop(_POSITIVE, "expected_op_spec_hash"), id="positive-no-hash"),
        pytest.param(
            _set(_POSITIVE, "expected_failure_kind", "schema_violation"),
            id="positive-with-failure-kind",
        ),
        pytest.param(
            _drop(_NEGATIVE, "expected_failure_kind"), id="negative-no-failure-kind"
        ),
        pytest.param(
            _set(_NEGATIVE, "expected_op_spec_hash", "ops_" + "0" * 32),
            id="negative-with-hash",
        ),
        pytest.param(
            _set(_NEGATIVE, "expected_canonical", "{}"), id="negative-with-canonical"
        ),
        pytest.param(
            lambda raw: raw["vectors"].append(copy.deepcopy(raw["vectors"][0])),
            id="repeated-name",
        ),
        pytest.param(
            _set(_POSITIVE, "expected_op_spec_hash", None), id="positive-null-hash"
        ),
        pytest.param(
            _set(_NEGATIVE, "expected_failure_kind", None), id="negative-null-kind"
        ),
        pytest.param(_drop(_POSITIVE, "op_spec"), id="vector-no-op-spec"),
        pytest.param(_drop(_POSITIVE, "name"), id="vector-no-name"),
        pytest.param(_set(_NEGATIVE, "requires", None), id="vector-null-requires"),
        pytest.param(lambda raw: raw.pop("vectors"), id="suite-no-vectors"),
        pytest.param(lambda raw: raw.update(vectors={}), id="vectors-not-a-list"),
        pytest.param(lambda raw: raw["vectors"].append([]), id="vector-not-an-object"),
        pytest.param(_set(_POSITIVE, "requires", "on"), id="requires-a-string"),
        pytest.param(_set(_POSITIVE, "requires", [1]), id="requires-not-strings"),
        pytest.param(_set(_POSITIVE, "op_spec", []), id="op-spec-not-an-object"),
        pytest.param(lambda raw: raw.update(format_version=True), id="version-bool"),
        pytest.param(lambda raw: raw.update(format_version="1"), id="version-string"),
        pytest.param(_set(_POSITIVE, "classification", ["positive"]), id="class-list"),
        pytest.param(_set(_POSITIVE, "name", 7), id="name-not-a-string"),
        pytest.param(_set(_POSITIVE, "expected_op_spec_hash", 7), id="hash-number"),
        pytest.param(_set(_NEGATIVE, "expected_failure_kind", "refused"), id="kind"),
        pytest.param(_set(_POSITIVE, "requires", ["window"]), id="unknown-feature"),
        pytest.param(_set(_POSITIVE, "requires", ["on", "on"]), id="feature-twice"),
    ],
)
def test_the_loader_refuses_a_malformed_suite(
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    raw = copy.deepcopy(_RAW)
    mutate(raw)
    with pytest.raises(ValueError):
        op_spec_vectors._vectors(raw)


def test_a_refusal_names_the_vector_it_refuses() -> None:
    raw = copy.deepcopy(_RAW)
    vector = raw["vectors"][_NEGATIVE]
    del vector["op_spec"]
    with pytest.raises(ValueError, match=re.escape(repr(vector["name"]))):
        op_spec_vectors._vectors(raw)


def test_a_member_stated_as_null_reads_as_absent() -> None:
    raw = copy.deepcopy(_RAW)
    raw["vectors"][_POSITIVE]["expected_failure_kind"] = None
    raw["vectors"][_NEGATIVE]["expected_op_spec_hash"] = None
    vectors = op_spec_vectors._vectors(raw)
    assert vectors[_POSITIVE].expected_failure_kind is None
    assert vectors[_NEGATIVE].expected_op_spec_hash is None


def test_the_repeated_names_are_named() -> None:
    raw = copy.deepcopy(_RAW)
    raw["vectors"].append(copy.deepcopy(raw["vectors"][0]))
    with pytest.raises(ValueError, match=re.escape(raw["vectors"][0]["name"])):
        op_spec_vectors._vectors(raw)


def test_a_vector_is_hashable_and_its_op_spec_read_only() -> None:
    vectors = load_op_spec_hash_vectors()
    assert len(set(vectors)) == len(vectors)
    with pytest.raises(TypeError):
        vectors[0].op_spec["verb"] = "rank"


def test_the_loader_refuses_a_non_json_number(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _CANONICAL.read_text(encoding="utf-8").replace(
        '"format_version": 1', '"format_version": NaN', 1
    )

    assert "NaN" in text

    class _File:
        def joinpath(self, _name: str) -> _File:
            return self

        def read_text(self, *, encoding: str) -> str:
            return text

    monkeypatch.setattr(op_spec_vectors.resources, "files", lambda _package: _File())
    with pytest.raises(ValueError):
        load_op_spec_hash_vectors()
