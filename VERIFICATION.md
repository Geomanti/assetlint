# assetlint verification report

## Verdict

The assetlint implementation was exercised against the requested contracts after an adversarial
review. The final focused suite is **77 tests, OK (exit 0)**. The deterministic overlap suites agree
with an independently written, always-`Fraction`, pairwise clipping oracle with **zero missed and
zero false overlaps**. All eight fixtures classified as repairable pass a post-fix audit and are
byte-idempotent on a second `fix`.

This is evidence for the shipped deterministic generators and adversarial cases, not a claim that a
finite test run enumerates every possible floating-point mesh.

## Standalone publication check

The standalone repository root was exercised with
`python -B -m unittest discover -s tests -v`: **77 tests, OK in 42.864 s**. The same run measured
100,352 triangles in **15.40 s** and the generated 200 MB GLB parse in **0.20 s** on this host.

## Standard used for the CLI and repair evidence

`standards/prop.toml`: **prop v1**, 1024 px texture, 512 px/m budget ±5%, 8 px padding (mip 3),
2 px border. Character v1 and vehicle v1 are also parsed and listed by `assetlint standards`; the
vehicle standard's mirrored-UV warning behavior has a separate test.

## Exact overlap evidence

The production broad phase proposes pairs with a uniform grid. Bounded float orientation and
separating-axis arithmetic can reject a pair; every surviving pair is decided by rational
Sutherland–Hodgman clipping. Zero underflow, non-finite overflow, and near-zero orientation enter
the `Fraction` path. Shared edges, vertices, T-junctions and collinear contact have zero interior
area and are not reported as overlaps.

`python -B -m unittest tests.test_assetlint_engine.TestExactKernel -v` exercised:

| Generated/adversarial set | Pairwise comparisons | True overlaps | Missed | False |
|---|---:|---:|---:|---:|
| 120 snapped-grid meshes, 45 triangles each | 118,800 | 74,646 | 0 | 0 |
| 36 extreme-scale meshes, scales/offsets down to 2^-80 and up to 2^80 | 6,840 | measured by the oracle | 0 | 0 |
| Separate 200-mesh probe, scales from 2^-120 to 2^120 | 13,200 | measured by the oracle | 0 | 0 |
| Hand-written winding, contact, large-box, underflow, overflow and false-clipping cases | each pair plus its exact reference | asserted per case | 0 | 0 |

The independent oracle is `oracle_area2` / `oracle_pairs` in `tests/test_assetlint_engine.py`. It
normalizes both input windings and performs its own rational clipping; it does not call the
production predicate, production float filter, or production broad phase.

Defects reproduced before repair and retained as regressions include clockwise subject triangles,
large triangles omitted by the broad phase, a false positive from rounded float clipping, a false
separation on overflow, a nonzero triangle lost to underflow, a positive exact area reported as zero,
and self-overlap discarded merely
because both triangles belonged to one island.

## GLB and accessor evidence

Tests cover GLB alignment, required JSON-first order, truncated/trailing data, normalized signed and
unsigned integers, interleaved stride, sparse values (including aligned matrices and sparse-view
bounds), zero-initialized accessors, external-buffer
error reporting, bufferView bounds, matrix column alignment, and omitted padding after the final
matrix column.

Repair now gives each repaired primitive a private UV accessor, removes stale sparse overrides,
updates `buffer.byteLength`, preserves unrelated GLB chunks in order, and retains the entire
original BIN prefix. The geometry test compares POSITION values, the original position/index
accessor and view definitions, and every original binary byte; this also protects normals, tangents,
and indices when present in that unchanged prefix.

## Repair and idempotence evidence

`clean`, `overlap`, `density`, `tight-padding`, `border`, `single-density`, `touching`, and `sliver`
all have zero post-fix errors and zero overlapping island pairs. For every one, a second `fix`
reports `changed: false` and produces byte-identical output. Uniform per-island scale, translation,
and one global fit factor are the only UV transforms; no rotation or shear is used.

The sliver regression specifically covers a nominal 8 px gap that used to round below the standard
at float32 storage and fail the next audit. Packing now includes a 16-ULP storage guard, which
strengthens rather than relaxes the required gap.

Unrepairable findings remain failures. These include degenerate geometry, T-junctions, a mirrored
island under a standard that forbids it, distortion requiring a new unwrap, and intra-island
self-overlap that rigid island moves cannot remove. `fix` and `check` run the same topology audit,
and `fix` returns exit 1 when its post-audit still contains errors.

## CLI evidence

The real command-line run used `scripts/assetlint_cli.py` and produced:

| Command | Observed result | Exit |
|---|---|---:|
| `check clean.glb --class prop` | `result: PASS (0 error(s), 0 warning(s))` | 0 |
| `check overlap.glb --class prop` | `uv_overlap`, `texel_density`, `padding`; `result: FAIL` | 1 |
| `fix overlap.glb --out overlap.fixed.glb --class prop` | 0 overlap pairs, 500 px/m, 0 errors | 0 |
| `check overlap.fixed.glb --class prop` | `result: PASS` | 0 |
| second `fix` followed by `cmp -s` | no change; byte comparison passed | 0 |
| `check missing.glb` | actionable missing-file error | 2 |
| `report clean.glb --json` | valid JSON with `"ok": true` | 0 |

Both repaired files had SHA-256
`2a5c3905f708b39243b17f47c87cc55119a86e4ad826b3a0a2cf2007b010cd55`.

## Performance evidence

Measured on Windows 11 with an AMD64 Family 26 Model 96 processor and Python 3.13.17, using the
repository's single-threaded fixture and timing tests:

```text
$ python -B -m unittest discover -s tests -v
[perf] 100352 triangles audited in 15.40s
[perf] 200 MB GLB parsed in 0.20s
Ran 77 tests in 42.864s
OK
```

Both performance results are below their 30 s and 10 s budgets. Accessors decode lazily after the
container and JSON are read.

## Validation and failure paths

The standalone staged tree passed `git diff --cached --check`, and the credential-shaped token scan
returned no matches. The complete standalone test command returned:

```text
Ran 77 tests in 42.864s
OK
```

Failure-path tests prove that partially skipped meshes do not pass, non-finite geometry does not
crash the audit, truncated padding scans fail closed, NaN/infinite standard numbers and string-valued
boolean flags are rejected, repair padding below the audited requirement is rejected, and an
external-buffer repair is refused without creating an output file. T-junctions block as mesh defects,
and a directory supplied as `--standard` returns exit 2 with a diagnostic rather than a traceback.

## Public repository scope

The published tree is engine-only: no agent profile, skills, model configuration, provider-key
declarations or profile installer scripts. It contains the CLI, engine, standards, fixtures, tests,
CI evidence and the MIT license (`Copyright © 2026 Geomanti`). README provenance states that this is
Geomanti's original from-scratch project assembled from its existing project code, not a fork,
vendored engine or blank-page publication rewrite.

## Remaining limits

- The broad phase is a uniform grid, not a literal sweep-line. The exactness and measured performance
  contracts are tested; the requested algorithm name alone is not claimed.
- A GLB whose buffer 0 uses an external URI can be checked, but repair currently raises `GltfError`
  and writes nothing rather than risking a corrupt output.
- TRIANGLE_STRIP and TRIANGLE_FAN primitives are reported as unsupported, not guessed or re-cut.
- Mirrored UVs under a strict standard, degenerates, T-junctions, intra-island self-overlap, and
  distortion are reported but not all can be repaired by rigid packing.
