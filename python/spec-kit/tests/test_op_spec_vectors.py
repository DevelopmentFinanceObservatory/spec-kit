"""`dfo_spec_kit.op_spec_vectors`: the packaged op-spec hash vectors and their loader."""

from __future__ import annotations

import re
from pathlib import Path

from dfo_spec_kit.op_spec_vectors import load_op_spec_hash_vectors

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CANONICAL = _REPO_ROOT / "vectors" / "op-spec" / "hash-vectors.json"
_MIRROR = (
    _REPO_ROOT / "python/spec-kit/src/dfo_spec_kit/op_spec_vectors/hash-vectors.json"
)


def test_the_packaged_file_mirrors_the_canonical_one() -> None:
    assert _MIRROR.read_bytes() == _CANONICAL.read_bytes()


def test_the_suite_loads_every_vector_with_its_features() -> None:
    vectors = load_op_spec_hash_vectors()
    assert len(vectors) == 37
    needing_on = {v.name for v in vectors if v.requires == ("on",)}
    assert needing_on == {
        "compare-on-empty-matches-minimal",
        "compare-on-list-names-a-column-twice",
        "compare-on-mapping",
        "sum-of-on-list",
        "sum-of-on-list-matches-mapping",
        "sum-of-on-mapping",
        "sum-of-on-two-columns-to-one",
    }
    assert all(v.requires in ((), ("on",)) for v in vectors)


def test_a_positive_vector_carries_a_hash() -> None:
    for vector in load_op_spec_hash_vectors():
        if vector.classification == "positive":
            assert re.fullmatch(r"ops_[0-9a-f]{32}", vector.expected_op_spec_hash)
