# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "jsonschema>=4.23",
#     "rfc8785>=0.1.4",
# ]
# ///
"""Validate `vectors/op-spec/hash-vectors.json` against
`schemas/vectors/op-spec-hash-vectors.schema.json`.

Usage:
    uv run tools/validate_op_spec_vectors.py

Beyond schema conformance, this checks what the schema cannot express: no
object repeats a key and no number is `NaN`, `Infinity` or `-Infinity`;
names are unique; both classifications and every feature and failure kind
the schema names have a vector; an op-spec that uses a feature at one of the
grammar's paths for it (a top-level `on` or `rolling`, or
`predicates[*].rolling`) requires that feature; each stated
`expected_canonical` is UTF-8 text in JCS form whose `verb`, `frame_ref`,
and `identity_version` match the vector's; and its `expected_op_spec_hash`
is `ops_` plus the first 32 lowercase hex characters of its SHA-256. It also
checks that the packaged mirror under `python/spec-kit` is byte-identical.
It does not import `dfo_spec_kit` and does not canonicalise an op-spec, so
beyond `verb` and `frame_ref` it never checks an `expected_canonical`
against its `op_spec`; an op-spec implementation's own tests run the
vectors.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import jsonschema
import rfc8785

REPO_ROOT = Path(__file__).resolve().parent.parent
VECTORS_PATH = REPO_ROOT / "vectors" / "op-spec" / "hash-vectors.json"
MIRROR_PATH = (
    REPO_ROOT
    / "python"
    / "spec-kit"
    / "src"
    / "dfo_spec_kit"
    / "op_spec_vectors"
    / "hash-vectors.json"
)
SCHEMA_PATH = REPO_ROOT / "schemas" / "vectors" / "op-spec-hash-vectors.schema.json"

_HASH_PREFIX = "ops_"
_DIGEST_HEX_LENGTH = 32


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise ValueError(f"duplicate keys {duplicates}")
    return dict(pairs)


def _refuse_constant(constant: str) -> Any:
    raise ValueError(f"non-JSON number {constant}")


def _parse(text: str) -> Any:
    """`text` as JSON, refusing a repeated key and `NaN`, `Infinity` or
    `-Infinity`, which JSON does not define."""
    return json.loads(
        text, object_pairs_hook=_reject_duplicate_keys, parse_constant=_refuse_constant
    )


def load_json(path: Path) -> Any:
    return _parse(path.read_text(encoding="utf-8"))


def _carries(op_spec: dict[str, Any], feature: str) -> bool:
    """Whether `op_spec` uses `feature` at one of the grammar's paths for it: a
    top-level `on` or `rolling`, or the `rolling` of a threshold in
    `predicates`."""
    if feature in op_spec:
        return True
    predicates = op_spec.get("predicates")
    return (
        feature == "rolling"
        and isinstance(predicates, list)
        and any(isinstance(p, dict) and "rolling" in p for p in predicates)
    )


def _canonical_problems(vector: dict[str, Any], identity_version: str) -> list[str]:
    name, canonical = vector["name"], vector["expected_canonical"]
    try:
        preimage = _parse(canonical)
    except ValueError as exc:
        return [f"{name}: expected_canonical is not JSON: {exc}"]
    problems = []
    try:
        jcs = rfc8785.dumps(preimage).decode("utf-8")
    except (rfc8785.CanonicalizationError, UnicodeEncodeError) as exc:
        problems.append(f"{name}: expected_canonical has no JCS form: {exc}")
    else:
        if jcs != canonical:
            problems.append(f"{name}: expected_canonical is not in JCS form")
    if not isinstance(preimage, dict):
        return [*problems, f"{name}: expected_canonical is not a JSON object"]
    if preimage.get("identity_version") != identity_version:
        problems.append(f"{name}: expected_canonical names another identity_version")
    for member in ("verb", "frame_ref"):
        if preimage.get(member) != vector["op_spec"].get(member):
            problems.append(f"{name}: expected_canonical names another {member}")
    try:
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    except UnicodeEncodeError as exc:
        return [*problems, f"{name}: expected_canonical is not UTF-8 text: {exc}"]
    if (
        vector["expected_op_spec_hash"]
        != f"{_HASH_PREFIX}{digest[:_DIGEST_HEX_LENGTH]}"
    ):
        problems.append(
            f"{name}: expected_op_spec_hash is not the hash of expected_canonical"
        )
    return problems


def check_suite(suite: Any, schema: dict[str, Any]) -> list[str]:
    """Every problem in `suite`: schema errors first, then the cross-vector rules."""
    validator = jsonschema.Draft202012Validator(schema)
    problems = [
        f"schema: {'/'.join(str(p) for p in error.absolute_path) or '<root>'}: "
        f"{error.message}"
        for error in sorted(
            validator.iter_errors(suite), key=lambda e: list(e.absolute_path)
        )
    ]
    if problems:
        return problems

    vectors = suite["vectors"]
    names = [vector["name"] for vector in vectors]
    problems += [
        f"duplicate name {n!r}"
        for n in sorted({n for n in names if names.count(n) > 1})
    ]
    vector_schema = schema["$defs"]["vector"]
    branches = {
        branch["properties"]["classification"]["const"]: branch
        for branch in vector_schema["oneOf"]
    }
    features = vector_schema["properties"]["requires"]["items"]["enum"]
    failure_kinds = branches["negative"]["properties"]["expected_failure_kind"]["enum"]
    seen_classifications = {vector["classification"] for vector in vectors}
    seen_features = {feature for vector in vectors for feature in vector["requires"]}
    seen_kinds = {vector.get("expected_failure_kind") for vector in vectors}
    problems += [f"no {c} vector" for c in branches if c not in seen_classifications]
    problems += [
        f"no vector requires {f!r}" for f in features if f not in seen_features
    ]
    problems += [
        f"no vector for failure kind {k!r}"
        for k in failure_kinds
        if k not in seen_kinds
    ]

    for vector in vectors:
        unstated = [
            feature
            for feature in features
            if _carries(vector["op_spec"], feature)
            and feature not in vector["requires"]
        ]
        if unstated:
            problems.append(
                f"{vector['name']}: uses {unstated} but does not require it"
            )
        if "expected_canonical" in vector:
            problems += _canonical_problems(vector, suite["identity_version"])
    return problems


def validate() -> list[str]:
    try:
        schema = load_json(SCHEMA_PATH)
        jsonschema.Draft202012Validator.check_schema(schema)
    except (OSError, ValueError, jsonschema.exceptions.SchemaError) as exc:
        return [f"{SCHEMA_PATH.name}: not a usable schema: {exc}"]
    try:
        suite = load_json(VECTORS_PATH)
    except (OSError, ValueError) as exc:
        return [f"{VECTORS_PATH.name}: not readable JSON: {exc}"]
    problems = check_suite(suite, schema)
    if not MIRROR_PATH.is_file():
        problems.append(f"{MIRROR_PATH} is missing")
    elif MIRROR_PATH.read_bytes() != VECTORS_PATH.read_bytes():
        problems.append(f"{MIRROR_PATH} is not a byte-identical copy of {VECTORS_PATH}")
    return problems


def main() -> int:
    problems = validate()
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"{len(problems)} problem(s) in {VECTORS_PATH}", file=sys.stderr)
        return 1
    count = len(load_json(VECTORS_PATH)["vectors"])
    print(f"OK: {count} op-spec hash vectors validated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
