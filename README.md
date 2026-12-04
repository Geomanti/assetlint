# assetlint

Exact UV analysis and repair for game-ready glTF/GLB assets.

`assetlint` decodes GLB containers and glTF accessors, extracts UV islands, finds real overlaps with
a rational-arithmetic kernel, measures texel density, distortion, mirrored UVs and mip-bleed
padding against versioned TOML standards, and repacks repairable layouts without touching 3D
geometry.

- **Runtime:** Python 3.11+ — standard library only
- **License:** MIT
- **Input:** `.glb` and `.gltf`; GLB is the repair target
- **Status:** 77 tests passing on Python 3.11, 3.12 and 3.13

## Quickstart

```bash
git clone https://github.com/Geomanti/assetlint.git
cd assetlint
python scripts/assetlint_cli.py selftest
python -B -m unittest discover -s tests -v
```

No packages are installed, compiled or bundled.

Generate a deliberately broken fixture and drive the complete check → repair → recheck path:

```bash
python scripts/assetlint_cli.py generate overlap --out overlap.glb
python scripts/assetlint_cli.py check   overlap.glb --class prop        # exit 1
python scripts/assetlint_cli.py fix     overlap.glb --out overlap.fixed.glb
python scripts/assetlint_cli.py check   overlap.fixed.glb               # exit 0
python scripts/assetlint_cli.py report  overlap.fixed.glb --json
```

`check` exits `0` for pass, `1` for violations and `2` for unreadable inputs. That exit code is the
interface intended for CI and asset-import pipelines.

## Command-line walkthrough

Real transcript for the shipped overlap fixture (prop standard, 1024 px, 512 px/m):

```
$ python scripts/assetlint_cli.py check overlap.glb
overlap.glb
  standard prop v1 · 1024px · 512 px/m · padding 8px
  4 triangles · 2 islands · 8 vertices · 0.00s
  ERROR uv_overlap  [overlap] 1 island pair(s) share UV area; worst pair 0/1 overlaps by 142606.327 texel²
  ERROR texel_density  [overlap] 2 island(s) miss the 512 px/m budget by more than 5%; worst is island 0 at 409.6 px/m
  ERROR padding  [overlap] 1 island pair(s) are closer than the 8 px the mip chain needs (bleed through mip 3); tightest gap 0.00 px
  density  median 409.6 px/m · min 409.6 · max 409.6
  tightest island gap 0.00px
  result: FAIL (3 error(s), 0 warning(s))
exit 1

$ python scripts/assetlint_cli.py fix overlap.glb --out overlap.repaired.glb
  before: 4 triangles · 2 islands · 1 overlapping island pair(s)
  repacked islands and re-verified with the exact kernel
  repacked 1 primitive(s), 2 island(s), fit scale 0.9766
  after:  0 overlapping island pair(s) · 500 px/m · 0 error(s)
  wrote overlap.repaired.glb (1348 bytes)
exit 0
```

The fit scale is below 1 because two islands at 512 px/m need 1.02 tiles: the packer shrank both by
the same factor, which keeps them equally dense and leaves them at 500 px/m. The report says 500,
not 512, because 500 is what the file holds.

## What the checks are

| Check | Meaning |
|---|---|
| `uv_overlap` | two islands share interior area; area in texel² |
| `texel_density` | an island is off the standard's px/m budget beyond its tolerance |
| `island_distortion` | the densest triangle in an island is more than `max_island_distortion`× the thinnest |
| `padding` | two islands closer than `2^bleed_mip_limit` texels |
| `border_bleed` | an island closer to the tile edge than the standard allows |
| `mirrored_uv` | an island winds opposite the mesh — error or warning per `allow_mirrored_uv` |
| `degenerate_triangle` | zero area in UV or in 3D, or a repeated index |
| `t_junction` | a vertex sits inside another triangle's edge — a mesh crack |
| `padding_incomplete` | the padding scan hit its work budget before proving the atlas clean; this blocks a pass |
| `non_finite_uv`, `non_finite_position`, `uv_outside_tile` | NaN/infinite inputs, or UVs outside the 0..1 tile |

## The exact kernel, in one paragraph

Two triangles overlap when their interiors share positive area. A uniform-grid broad phase proposes
candidate pairs; bounded float orientation and separating-axis arithmetic can reject them, and every
surviving pair is clipped and decided in `Fraction`. Underflow, overflow and near-zero orientation
all take the rational path. The final verdict never relies on a float-clipped polygon: constructing
intersections introduces error that a final shoelace bound alone does not cover. A shared edge, a
shared vertex, a T-junction and collinear contact all produce zero clipped area and are therefore
not overlaps. The independent test oracle performs its own always-rational clipping: 120 generated
meshes, 118,800 triangle pairs and 74,646 true overlaps produced zero disagreements; 36 additional
extreme-scale meshes contributed 6,840 comparisons, also with zero disagreements.

## Repair contract

`fix` may apply only:

1. rigid translation of an island;
2. uniform scale of an island toward the standard's texel budget;
3. one global fit factor when the packed islands do not fit the tile.

It never rotates, shears or edits 3D geometry. Positions, normals, tangents and indices remain
unchanged; repaired UVs are written through private replacement accessors, stale sparse data is
removed, buffer lengths are updated and unrelated GLB chunks are preserved.

A repaired payload is re-audited with the same kernel before it is written. On all repairable shipped
fixtures, the repaired file passes and a second `fix` is byte-identical. Findings rigid packing cannot
fix—degenerate geometry, T-junctions, strict-standard mirrored UVs, distortion and intra-island
self-overlap—remain blocking and keep `fix` at exit 1.

## Measured performance

On one core of this build machine (AMD64 Family 26 Model 96), from
`python -B -m unittest discover -s tests -v`:

- 100,352 triangles, 50,176 islands — full audit in **15.40 s** during the standalone 77-test run
  (budget: 30 s).
- 200 MB GLB — container + JSON parsed in **0.20 s** during that run (budget: 10 s). Accessors decode
  lazily, so the buffer is not decoded to know it exists.

The stress fixture is a packed atlas of 50k separate islands, which is the expensive shape: every
island is a padding candidate for its neighbours.

## Standards

`standards/prop.toml`, `character.toml`, `vehicle.toml` — one per object class, `schema = 1`,
`version` bumped whenever a number changes. The standards differ on purpose: 512 px/m at 1K for a
prop, 1024 px/m at 2K for a character, 768 px/m at 2K for a vehicle, and only the vehicle allows
mirrored UVs (wheels and exhausts are authored once and flipped). Every finding in a report cites
the standard id and version it was graded against. Validation rejects non-finite numbers,
non-boolean flags, and enabled repair padding below the audited mip/minimum requirement instead of
letting those values disable a check or make repair non-idempotent.

`VERIFICATION.md` records the final commands, exit codes, oracle counts, performance measurements,
repair hash, and remaining limits from the adversarial verification pass.

## Project layout

```text
scripts/assetlint_cli.py     command-line entry point
scripts/assetlint/           GLB/accessors, kernel, checks, repair, CLI, fixtures
standards/                   prop, character and vehicle TOML standards
tests/                       77 standard-library tests and independent oracle
VERIFICATION.md              commands, exit codes and measured evidence
.github/workflows/tests.yml  CI for Python 3.11, 3.12 and 3.13
LICENSE                      MIT
```

## Authorship and project history

This is **Geomanti's original project, built from scratch**. It is not a fork, and it does not vendor
another UV, geometry or glTF engine.

The engine, standards, fixtures and initial tests were developed in earlier sessions of this same
project and already existed when the public repository was assembled. The public repository
therefore starts from that original project code; it is not a blank-page rewrite created for
publication. During publication the code was reviewed, corrected and extended: exact-kernel winding
and overflow/underflow handling, broad-phase completeness, GLB accessor bounds and matrix/sparse
decoding, repair idempotence, audit exit semantics, TOML validation, tests, CI and documentation.

The runtime and tests use the Python standard library only, with no third-party runtime dependency.
Geomanti owns the project and grants it under the MIT license.

## Verification

[`VERIFICATION.md`](VERIFICATION.md) records the commands, exit codes, independent-oracle counts,
repair hash, performance measurements and remaining limits.

Known limits:

- The broad phase is a uniform grid, not a literal sweep-line.
- GLBs whose buffer 0 uses an external URI can be checked, but repair refuses safely rather than
  writing a corrupt output.
- TRIANGLE_STRIP and TRIANGLE_FAN primitives are reported as unsupported rather than guessed.
- Some mesh and unwrap defects cannot be repaired by rigid island packing and remain failures.

## License

MIT © 2026 Geomanti. See [`LICENSE`](LICENSE).
