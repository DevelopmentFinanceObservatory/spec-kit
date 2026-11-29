"""`dfo_spec_kit.op_spec_vectors`: the packaged op-spec hash vectors and their loader."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dfo_spec_kit import op_spec_vectors
from dfo_spec_kit.op_spec_vectors import load_op_spec_hash_vectors

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CANONICAL = _REPO_ROOT / "vectors" / "op-spec" / "hash-vectors.json"
_MIRROR = (
    _REPO_ROOT / "python/spec-kit/src/dfo_spec_kit/op_spec_vectors/hash-vectors.json"
)
_RAW = json.loads(_CANONICAL.read_text(encoding="utf-8"))


def _first(classification: str) -> int:
    return next(
        i
        for i, item in enumerate(_RAW["vectors"])
        if item["classification"] == classification
    )


_POSITIVE = _first("positive")
_NEGATIVE = _first("negative")


def test_the_packaged_file_mirrors_the_canonical_one() -> None:
    assert _MIRROR.read_bytes() == _CANONICAL.read_bytes()


def test_the_loader_returns_every_vector_in_file_order() -> None:
    names = [vector.name for vector in load_op_spec_hash_vectors()]
    assert names == [item["name"] for item in _RAW["vectors"]]


def test_a_vector_requires_each_feature_its_op_spec_uses() -> None:
    # A feature is the op-spec member of that name. A vector whose op-spec carries the
    # member requires the feature; a fixed twin of a rolling vector requires it too.
    vectors = load_op_spec_hash_vectors()
    features = {feature for vector in vectors for feature in vector.requires}
    for feature in features:
        assert any(feature in vector.op_spec for vector in vectors), feature
    for vector in vectors:
        assert features & vector.op_spec.keys() <= set(vector.requires), vector.name


def test_each_classification_carries_its_own_expectation() -> None:
    for vector in load_op_spec_hash_vectors():
        if vector.classification == "positive":
            assert vector.expected_op_spec_hash is not None
            assert re.fullmatch(r"ops_[0-9a-f]{32}", vector.expected_op_spec_hash)
            assert vector.expected_failure_kind is None
        else:
            assert vector.expected_failure_kind
            assert vector.expected_op_spec_hash is None
            assert vector.expected_canonical is None


def test_a_stated_canonical_text_mints_the_expected_hash() -> None:
    stated = [
        v for v in load_op_spec_hash_vectors() if v.expected_canonical is not None
    ]
    assert stated
    for vector in stated:
        assert vector.expected_canonical is not None
        digest = hashlib.sha256(vector.expected_canonical.encode()).hexdigest()
        assert vector.expected_op_spec_hash == f"ops_{digest[:32]}", vector.name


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
    ],
)
def test_the_loader_refuses_a_malformed_suite(
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    raw = copy.deepcopy(_RAW)
    mutate(raw)
    with pytest.raises(ValueError):
        op_spec_vectors._vectors(raw)
