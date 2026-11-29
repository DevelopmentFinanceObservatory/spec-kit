"""The op-spec hash conformance vectors.

`vectors/op-spec/hash-vectors.json` (canonical; `hash-vectors.json` beside this module
is a byte-identical mirror, checked by `tools/validate_op_spec_vectors.py`) holds the `ops1` golden vectors for the
op-spec hash: each pairs an op-spec with the `ops_` hash it must mint, or marks it
`negative` with the failure kind an implementation refuses it with.

Every vector's `requires` names the op-spec features it uses beyond the base shape. An
implementation lists the features it supports and treats a vector that requires any other
as out of scope; a test that lists those vectors by name fails when the suite grows a vector
the implementation neither supports nor lists. The features are `on`, the member pairing of
the `compare` and `sum_of` verbs, and `rolling`, the rolling window bounds and the
populations they follow. A vector whose op-spec uses a feature at one of the grammar's paths
for it, a top-level `on` or `rolling` or the `rolling` of a threshold in `predicates`,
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
# The op-spec features a vector can require, and the kinds a negative vector is refused
# with. `schemas/vectors/op-spec-hash-vectors.schema.json` closes the same two sets.
type OpSpecFeature = Literal["on", "rolling"]
type FailureKind = Literal["schema_violation", "duplicate_member"]

_CLASSIFICATIONS = frozenset(get_args(VectorClassification.__value__))
_FEATURES = frozenset(get_args(OpSpecFeature.__value__))
_FAILURE_KINDS = frozenset(get_args(FailureKind.__value__))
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
    requires: tuple[OpSpecFeature, ...]
    op_spec: Mapping[str, Any] = field(hash=False)
    expected_op_spec_hash: str | None
    expected_canonical: str | None
    expected_failure_kind: FailureKind | None


def load_op_spec_hash_vectors() -> tuple[OpSpecHashVector, ...]:
    """Every vector in the packaged suite, in file order.

    Raises:
        ValueError: The file is not an object, lacks a member, has a `format_version`
            other than the integer `1` or an `identity_version` other than `ops1`, has a
            `vectors` that is not a list, or repeats a vector name (the message lists the
            repeated names), or a vector is refused. A vector is refused when it is not an
            object; lacks a required member; has a `name`, `description`,
            `classification`, hash, canonical text, or failure kind that is not a
            string; has a classification other than `positive` or `negative`; has a
            `requires` that is not a list of distinct known features or an `op_spec` that
            is not an object; is positive with no `expected_op_spec_hash` or with an
            `expected_failure_kind`; or is negative with no known `expected_failure_kind`
            or with an expected hash or canonical text. A member stated as null counts as
            absent. A per-vector refusal names the vector, by name or by its index when
            the name is unusable. The file's text is refused as JSON when it holds `NaN`,
            `Infinity`, or `-Infinity`.
    """
    raw = json.loads(
        resources.files("dfo_spec_kit.op_spec_vectors")
        .joinpath("hash-vectors.json")
        .read_text(encoding="utf-8"),
        parse_constant=_refuse_constant,
    )
    return _vectors(raw)


def _refuse_constant(constant: str) -> object:
    raise ValueError(f"the op-spec hash suite holds the non-JSON number {constant}")


def _vectors(raw: object) -> tuple[OpSpecHashVector, ...]:
    if not isinstance(raw, dict):
        raise ValueError("the op-spec hash suite is not an object")
    suite = cast("dict[str, Any]", raw)
    if missing := [member for member in _SUITE_MEMBERS if member not in suite]:
        raise ValueError(f"the op-spec hash suite has no {', '.join(missing)}")
    version = suite["format_version"]
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f"unknown format_version {version!r}")
    if suite["identity_version"] != IDENTITY_VERSION:
        raise ValueError(f"unknown identity_version {suite['identity_version']!r}")
    if not isinstance(suite["vectors"], list):
        raise ValueError("the op-spec hash suite's vectors is not a list")
    vectors = tuple(_vector(index, item) for index, item in enumerate(suite["vectors"]))
    names = [vector.name for vector in vectors]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"op-spec hash vector names repeat: {', '.join(repeated)}")
    return vectors


_STRING_MEMBERS = (
    "name",
    "description",
    "classification",
    "expected_op_spec_hash",
    "expected_canonical",
    _NEGATIVE_ONLY,
)


def _vector(index: int, raw_item: object) -> OpSpecHashVector:
    if not isinstance(raw_item, dict):
        raise ValueError(f"vector {index} is not an object")
    item = cast("dict[str, Any]", raw_item)
    # A member stated as null counts as absent.
    present = {member for member, value in item.items() if value is not None}
    named = "name" in present and isinstance(item["name"], str)
    label = f"vector {item['name']!r}" if named else f"vector {index}"
    if missing := [member for member in _VECTOR_MEMBERS if member not in present]:
        raise ValueError(f"{label} has no {', '.join(missing)}")
    if not_text := [
        m for m in _STRING_MEMBERS if m in present and not isinstance(item[m], str)
    ]:
        raise ValueError(f"{label}: {', '.join(not_text)} is not a string")
    raw_requires = item["requires"]
    if not isinstance(raw_requires, list) or not all(
        isinstance(f, str) for f in raw_requires
    ):
        raise ValueError(f"{label}: requires is not a list of strings")
    requires = cast("list[str]", raw_requires)
    if unknown := sorted(set(requires) - _FEATURES):
        raise ValueError(f"{label}: requires names unknown features {unknown}")
    if len(set(requires)) != len(requires):
        raise ValueError(f"{label}: requires names a feature twice")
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
        if item[_NEGATIVE_ONLY] not in _FAILURE_KINDS:
            raise ValueError(
                f"negative {label}: unknown failure kind {item[_NEGATIVE_ONLY]!r}"
            )
        if carried := [member for member in _POSITIVE_ONLY if member in present]:
            raise ValueError(f"negative {label} carries {', '.join(carried)}")
    return OpSpecHashVector(
        name=item["name"],
        description=item["description"],
        classification=classification,
        requires=cast("tuple[OpSpecFeature, ...]", tuple(requires)),
        op_spec=MappingProxyType(item["op_spec"]),
        expected_op_spec_hash=item.get("expected_op_spec_hash"),
        expected_canonical=item.get("expected_canonical"),
        expected_failure_kind=item.get(_NEGATIVE_ONLY),
    )
