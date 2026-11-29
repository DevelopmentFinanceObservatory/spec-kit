"""The op-spec hash conformance vectors.

`vectors/op-spec/hash-vectors.json` (canonical; `hash-vectors.json` beside this module
is a byte-identical mirror, checked by a test) holds the `ops1` golden vectors for the
op-spec hash: each pairs an op-spec with the `ops_` hash it must mint, or marks it
`negative` with the failure kind an implementation refuses it with.

Every vector's `requires` names the op-spec features it uses beyond the base shape. An
implementation lists the features it supports and treats a vector that requires any other
as out of scope; a test that lists those vectors by name fails when the suite grows a vector
the implementation neither supports nor lists. The features are `on`, the member pairing of
the `compare` and `sum_of` verbs, and `rolling`, the rolling window bounds and the
populations they follow.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal, get_args

FORMAT_VERSION = 1
IDENTITY_VERSION = "ops1"

type VectorClassification = Literal["positive", "negative"]

_CLASSIFICATIONS = frozenset(get_args(VectorClassification.__value__))
# The members only a positive vector carries, and the one only a negative vector carries.
_POSITIVE_ONLY = ("expected_op_spec_hash", "expected_canonical")
_NEGATIVE_ONLY = "expected_failure_kind"
_SUITE_MEMBERS = ("format_version", "identity_version", "vectors")
_VECTOR_MEMBERS = ("name", "description", "classification", "requires", "op_spec")


@dataclass(frozen=True, slots=True)
class OpSpecHashVector:
    """One golden op-spec hash vector.

    `op_spec` is the op-spec document as a consumer's validator reads it.
    `expected_op_spec_hash` is the hash a positive vector mints, `None` on a negative one.
    `expected_canonical` is the canonical JCS text a positive vector's hash is taken over,
    where the vector states it, else `None`. `expected_failure_kind` is the failure kind a
    negative vector is refused with (`schema_violation` or `duplicate_member`), `None` on a
    positive one. `requires` lists the op-spec features the vector needs, empty for the
    base shape.
    """

    name: str
    description: str
    classification: VectorClassification
    requires: tuple[str, ...]
    op_spec: dict[str, Any]
    expected_op_spec_hash: str | None
    expected_canonical: str | None
    expected_failure_kind: str | None


def load_op_spec_hash_vectors() -> tuple[OpSpecHashVector, ...]:
    """Every vector in the packaged suite, in file order.

    Raises:
        ValueError: The file's `format_version` is not `1` or its `identity_version` is not
            `ops1`; a vector's classification is neither `positive` nor `negative`; a
            positive vector has no `expected_op_spec_hash` or carries an
            `expected_failure_kind`; a negative vector has no `expected_failure_kind` or
            carries an expected hash or canonical text; the file or a vector lacks a
            required member; or a vector name repeats. A member stated as null counts
            as absent, and each message names the vector.
    """
    raw = json.loads(
        resources.files("dfo_spec_kit.op_spec_vectors")
        .joinpath("hash-vectors.json")
        .read_text(encoding="utf-8")
    )
    return _vectors(raw)


def _vectors(raw: dict[str, Any]) -> tuple[OpSpecHashVector, ...]:
    if missing := [member for member in _SUITE_MEMBERS if member not in raw]:
        raise ValueError(f"the op-spec hash suite has no {', '.join(missing)}")
    if raw["format_version"] != FORMAT_VERSION:
        raise ValueError(f"unknown format_version {raw['format_version']!r}")
    if raw["identity_version"] != IDENTITY_VERSION:
        raise ValueError(f"unknown identity_version {raw['identity_version']!r}")
    vectors = tuple(_vector(index, item) for index, item in enumerate(raw["vectors"]))
    names = [vector.name for vector in vectors]
    if len(set(names)) != len(names):
        raise ValueError("an op-spec hash vector name repeats")
    return vectors


def _vector(index: int, item: dict[str, Any]) -> OpSpecHashVector:
    # A member stated as null counts as absent.
    present = {member for member, value in item.items() if value is not None}
    label = f"vector {item['name']!r}" if "name" in present else f"vector {index}"
    if missing := [member for member in _VECTOR_MEMBERS if member not in present]:
        raise ValueError(f"{label} has no {', '.join(missing)}")
    classification = item["classification"]
    if classification not in _CLASSIFICATIONS:
        raise ValueError(f"{label}: unknown classification {classification!r}")
    if classification == "positive":
        if "expected_op_spec_hash" not in present:
            raise ValueError(f"positive {label} has no expected_op_spec_hash")
        if _NEGATIVE_ONLY in present:
            raise ValueError(f"positive {label} carries {_NEGATIVE_ONLY}")
    else:
        if _NEGATIVE_ONLY not in present:
            raise ValueError(f"negative {label} has no {_NEGATIVE_ONLY}")
        if carried := [member for member in _POSITIVE_ONLY if member in present]:
            raise ValueError(f"negative {label} carries {', '.join(carried)}")
    return OpSpecHashVector(
        name=item["name"],
        description=item["description"],
        classification=classification,
        requires=tuple(item["requires"]),
        op_spec=item["op_spec"],
        expected_op_spec_hash=item.get("expected_op_spec_hash"),
        expected_canonical=item.get("expected_canonical"),
        expected_failure_kind=item.get(_NEGATIVE_ONLY),
    )
