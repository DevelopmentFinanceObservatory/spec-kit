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
populations they follow. A vector whose op-spec carries a feature's member at any depth
requires that feature. The fixed-window twins of the rolling vectors (`growth-fixed-window`,
`rank-fixed-window`, and `filter-fixed-predicates`) require `rolling` too, though their
op-specs carry no `rolling` member: they pin that a fixed window keeps its hash beside the
rolling forms, so an implementation that skips `rolling` skips them with it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib import resources
from types import MappingProxyType
from typing import Any, Literal, cast, get_args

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

    `op_spec` is the op-spec document as a consumer's validator reads it, behind a
    read-only mapping (`MappingProxyType`) that hashing leaves out, so a vector is
    hashable and its fields cannot be reassigned. The proxy is shallow: the nested values
    are the parsed JSON, so a consumer that edits one copies it first.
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
    op_spec: Mapping[str, Any] = field(hash=False)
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
            required member; a vector is not an object, its `requires` is not a list of
            strings, or its `op_spec` is not an object; or a vector name repeats, named in
            the message. A member stated as null counts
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
    if not isinstance(raw["vectors"], list):
        raise ValueError("the op-spec hash suite's vectors is not a list")
    vectors = tuple(_vector(index, item) for index, item in enumerate(raw["vectors"]))
    names = [vector.name for vector in vectors]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"op-spec hash vector names repeat: {', '.join(repeated)}")
    return vectors


def _vector(index: int, raw_item: object) -> OpSpecHashVector:
    if not isinstance(raw_item, dict):
        raise ValueError(f"vector {index} is not an object")
    item = cast("dict[str, Any]", raw_item)
    # A member stated as null counts as absent.
    present = {member for member, value in item.items() if value is not None}
    label = f"vector {item['name']!r}" if "name" in present else f"vector {index}"
    if missing := [member for member in _VECTOR_MEMBERS if member not in present]:
        raise ValueError(f"{label} has no {', '.join(missing)}")
    requires = item["requires"]
    if not isinstance(requires, list) or not all(isinstance(f, str) for f in requires):
        raise ValueError(f"{label}: requires is not a list of strings")
    if not isinstance(item["op_spec"], dict):
        raise ValueError(f"{label}: op_spec is not an object")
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
        requires=tuple(requires),
        op_spec=MappingProxyType(item["op_spec"]),
        expected_op_spec_hash=item.get("expected_op_spec_hash"),
        expected_canonical=item.get("expected_canonical"),
        expected_failure_kind=item.get(_NEGATIVE_ONLY),
    )
