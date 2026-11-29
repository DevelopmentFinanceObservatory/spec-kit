"""Tests for tools/validate_op_spec_vectors.py: each mutation of the committed
suite is one rule the schema or the cross-vector checks must refuse.

Run with: uv run --with jsonschema --with pyarrow --with pytest --with rfc8785 pytest tools/tests -q
"""

from __future__ import annotations

import copy
import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

_MODULE_PATH = Path(__file__).resolve().parent.parent / "validate_op_spec_vectors.py"
_spec = importlib.util.spec_from_file_location("validate_op_spec_vectors", _MODULE_PATH)
validate_op_spec_vectors = importlib.util.module_from_spec(_spec)
sys.modules["validate_op_spec_vectors"] = validate_op_spec_vectors
_spec.loader.exec_module(validate_op_spec_vectors)

_SCHEMA = validate_op_spec_vectors.load_json(validate_op_spec_vectors.SCHEMA_PATH)
_SUITE = validate_op_spec_vectors.load_json(validate_op_spec_vectors.VECTORS_PATH)


def _index(predicate: Callable[[dict[str, Any]], bool]) -> int:
    return next(i for i, v in enumerate(_SUITE["vectors"]) if predicate(v))


_POSITIVE = _index(lambda v: v["classification"] == "positive")
_NEGATIVE = _index(lambda v: v["classification"] == "negative")
_CANONICAL = _index(lambda v: "expected_canonical" in v)
_ON = _index(lambda v: "on" in v["op_spec"])


def _vector(index: int, **changes: object) -> Callable[[dict[str, Any]], None]:
    return lambda suite: suite["vectors"][index].update(changes)


def _drop(index: int, member: str) -> Callable[[dict[str, Any]], None]:
    return lambda suite: suite["vectors"][index].pop(member)


def _without(
    predicate: Callable[[dict[str, Any]], bool],
) -> Callable[[dict[str, Any]], None]:
    def mutate(suite: dict[str, Any]) -> None:
        suite["vectors"] = [v for v in suite["vectors"] if not predicate(v)]

    return mutate


def test_committed_suite_is_valid() -> None:
    assert validate_op_spec_vectors.validate() == []


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda s: s.update(format_version=2), id="format-version"),
        pytest.param(
            lambda s: s.update(identity_version="ops2"), id="identity-version"
        ),
        pytest.param(_vector(_POSITIVE, classification="skip"), id="classification"),
        pytest.param(_drop(_POSITIVE, "expected_op_spec_hash"), id="positive-no-hash"),
        pytest.param(
            _vector(_POSITIVE, expected_failure_kind="schema_violation"),
            id="positive-with-failure-kind",
        ),
        pytest.param(_drop(_NEGATIVE, "expected_failure_kind"), id="negative-no-kind"),
        pytest.param(
            _vector(_NEGATIVE, expected_failure_kind="refused"),
            id="unknown-failure-kind",
        ),
        pytest.param(
            _vector(_NEGATIVE, expected_op_spec_hash="ops_" + "0" * 32),
            id="negative-with-hash",
        ),
        pytest.param(_vector(_POSITIVE, requires=["window"]), id="unknown-feature"),
        pytest.param(_vector(_ON, requires=[]), id="feature-used-not-required"),
        pytest.param(
            lambda s: s["vectors"].append(copy.deepcopy(s["vectors"][0])),
            id="repeated-name",
        ),
        pytest.param(
            _without(lambda v: "rolling" in v["requires"]), id="feature-without-vector"
        ),
        pytest.param(
            _without(lambda v: v.get("expected_failure_kind") == "duplicate_member"),
            id="failure-kind-without-vector",
        ),
        pytest.param(
            _vector(_CANONICAL, expected_op_spec_hash="ops_" + "0" * 32),
            id="hash-not-of-canonical",
        ),
        pytest.param(
            lambda s: s["vectors"][_CANONICAL].update(
                expected_canonical=s["vectors"][_CANONICAL]["expected_canonical"] + " "
            ),
            id="canonical-not-jcs",
        ),
    ],
)
def test_refuses(mutate: Callable[[dict[str, Any]], None]) -> None:
    suite = copy.deepcopy(_SUITE)
    mutate(suite)
    assert validate_op_spec_vectors.check_suite(suite, _SCHEMA)
