"""The op-spec hash conformance vectors.

`vectors/op-spec/hash-vectors.json` (canonical; `hash-vectors.json` beside this module
is a byte-identical mirror, checked by a test) holds the `ops1` golden vectors for the
op-spec hash: each pairs an op-spec with the `ops_` hash it must mint, or marks it
`negative` when the op-spec must be refused.

Every vector's `requires` names the op-spec features it uses beyond the base shape. An
implementation lists the features it supports and treats a vector that requires any other
as out of scope; a test that lists those vectors by name fails when the suite grows a vector
the implementation neither supports nor lists. Today the one feature is `on`, the member
pairing of the `compare` and `sum_of` verbs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import Any, Literal

IDENTITY_VERSION = "ops1"

type VectorClassification = Literal["positive", "negative"]


@dataclass(frozen=True, slots=True)
class OpSpecHashVector:
    """One golden op-spec hash vector.

    `op_spec` is the op-spec document as a consumer's validator reads it.
    `expected_op_spec_hash` is the hash a positive vector mints, `None` on a negative one. `requires` lists the
    op-spec features the vector needs, empty for the base shape.
    """

    name: str
    description: str
    classification: VectorClassification
    requires: tuple[str, ...]
    op_spec: dict[str, Any]
    expected_op_spec_hash: str | None


def load_op_spec_hash_vectors() -> tuple[OpSpecHashVector, ...]:
    """Every vector in the packaged suite, in file order.

    Raises:
        ValueError: The file's `identity_version` is not `ops1`, or a vector name repeats.
    """
    raw = json.loads(
        resources.files("dfo_spec_kit.op_spec_vectors")
        .joinpath("hash-vectors.json")
        .read_text(encoding="utf-8")
    )
    if raw["identity_version"] != IDENTITY_VERSION:
        raise ValueError(f"unknown identity_version {raw['identity_version']!r}")
    vectors = tuple(
        OpSpecHashVector(
            name=item["name"],
            description=item["description"],
            classification=item["classification"],
            requires=tuple(item["requires"]),
            op_spec=item["op_spec"],
            expected_op_spec_hash=item.get("expected_op_spec_hash"),
        )
        for item in raw["vectors"]
    )
    names = [vector.name for vector in vectors]
    if len(set(names)) != len(names):
        raise ValueError("an op-spec hash vector name repeats")
    return vectors
