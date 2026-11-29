# Op-spec hash vectors

`hash-vectors.json` is the `ops1` conformance suite for the op-spec hash. Each vector holds an `op_spec` document and either the `ops_` hash it mints (`classification: "positive"`, with `expected_op_spec_hash`) or the fact that a validator must refuse it (`"negative"`).

`requires` lists the op-spec features a vector needs beyond the base shape. It is an empty array for a base vector. The only feature today is `on`, the member pairing of `compare` and `sum_of` (7 vectors). An implementation names the features it supports and lists, by vector name, each vector it skips; adding a vector that needs an unlisted feature then fails its test.

`python/spec-kit/src/dfo_spec_kit/op_spec_vectors/hash-vectors.json` mirrors this file byte for byte, and `dfo_spec_kit.op_spec_vectors.load_op_spec_hash_vectors` reads the mirror. Edit this file and copy it to the mirror.
