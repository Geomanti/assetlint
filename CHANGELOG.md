# Changelog

All notable changes to assetlint. Newest first.

## [0.1.1] — 2026-12-04

- Published as an engine-only public repository. Removed non-engine packaging, configuration and
  runtime scaffolding.
- Added the MIT license (`Copyright © 2026 Geomanti`).
- Added explicit authorship and project-history documentation: assetlint is Geomanti's original
  from-scratch project; the public repository was assembled from existing project code, not a
  blank-page rewrite.
- Added CI for Python 3.11, 3.12 and 3.13.
- Reworked the README and installation documentation for direct standalone CLI use.

## [0.1.0] — 2026-12-04

First release of the game-asset UV engine, built around an exact kernel rather than a tolerance.

- `scripts/assetlint/glb.py` — GLB container and glTF 2.0 accessor decoding from the spec:
  chunk alignment, `byteStride`, normalized integers, sparse accessors, data-URI and external
  buffers. Accessors decode lazily, so a 200 MB asset parses without decoding its buffer (0.20 s
  measured in the final standalone performance test).
- `scripts/assetlint/exact.py` — bounded float orientation/separating-axis filters with an exact
  `Fraction` fallback, followed by rational clipped-area overlap for every surviving pair. Shared
  edges, T-junctions and collinear contact return zero area and are not overlaps; underflow and
  overflow cannot invent a degeneracy or a separation.
- `scripts/assetlint/overlap.py` — uniform grid broad phase, separating-axis fast reject, exact
  kernel for the answer, plus an independently written always-rational pairwise oracle in the tests.
  120 generated meshes / 118,800 pairs / 74,646 true overlaps, plus 36 extreme-scale meshes /
  6,840 pairs: zero disagreements.
- `scripts/assetlint/islands.py`, `mesh.py` — UV islands split at seams, degenerate triangles,
  T-junction detection (grid-accelerated: 4.3 s on 100k triangles).
- `scripts/assetlint/density.py`, `mirrors.py`, `padding.py` — texel density and distortion,
  mirrored-winding islands, mip-bleed padding derived as `2^bleed_mip_limit`, border contact.
- `scripts/assetlint/repair.py` — per-island uniform scale to the budget, shelf packing with the
  standard's padding plus a float32 storage guard, one global fit factor when the tile is too small,
  re-verification of the written payload with the same kernel, and a no-op on a layout that already
  passes. UV accessors are private to the repaired primitive, stale sparse data is removed, the
  buffer length is updated, unknown GLB chunks are preserved, and a second run is byte-idempotent.
- `scripts/assetlint/fixtures.py` — sixteen deterministic fixtures including a shared edge, a
  T-junction, a degenerate triangle, a 1/4096 sliver, a mirrored island, a one-texel gap,
  intra-island self-overlap, non-finite input and a 100,352-triangle stress atlas.
- `standards/prop.toml`, `character.toml`, `vehicle.toml` — `schema = 1`, versioned, with the reason
  for each number beside it and `allow_mirrored_uv` stated explicitly. Validation rejects
  non-finite numbers, non-boolean flags, and repair padding below the audited requirement.
- `VERIFICATION.md` — the final 77-test run, independent-oracle counts, real CLI exits and hashes,
  measured performance, adversarial regressions, and remaining limits.

Known limits, stated rather than hidden:

- A TRIANGLE_STRIP or TRIANGLE_FAN primitive is reported as unsupported, not re-cut: a wrong cut
  would produce overlaps that belong to the decoder.
- Mirrored UVs are detected but not flipped by `fix`; flipping changes the art, and the standard's
  `allow_mirrored_uv` decides whether it blocks.
- Distortion is measured, not repaired: fixing it needs a new unwrap, which is a different tool.
- Intra-island self-overlap and 3D T-junctions are reported exactly but cannot be removed by rigid
  island moves; the repaired file keeps the finding and `fix` exits 1 rather than claiming success.
- A GLB whose buffer 0 uses an external URI can be checked, but repair raises `GltfError` and writes
  no output. Supporting it requires repacking external storage or constructing a new BIN-backed
  buffer without corrupting existing buffer indices.
