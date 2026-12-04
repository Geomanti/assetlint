"""Mirrored-UV detection.

A UV triangle is mirrored when its winding in UV space is opposite the winding
of the surface it maps. The practical test used by asset pipelines and measured
here: take the signed UV area of every triangle. In a consistent layout they all
carry the same sign; an island whose total signed area is opposite that of the
mesh has been flipped — the texture reads back-to-front on it, and normal maps
resolve to the wrong hemisphere.

A `det < 0` island is not automatically a defect: mirroring a UV shell is a
legitimate authoring choice for a symmetric prop. The standard decides whether
it blocks, and `allow_mirrored_uv` is where that decision lives.
"""
from __future__ import annotations

from .islands import Island


def mesh_handedness(islands: list[Island]) -> int:
    total = sum(island.signed_uv_area for island in islands)
    if total > 0:
        return 1
    if total < 0:
        return -1
    positives = sum(1 for island in islands if island.signed_uv_area > 0)
    negatives = sum(1 for island in islands if island.signed_uv_area < 0)
    return 1 if positives >= negatives else -1


def mirrored_islands(islands: list[Island]) -> list[dict]:
    """Islands whose UV winding is opposite the mesh's dominant winding."""
    if not islands:
        return []
    dominant = mesh_handedness(islands)
    findings = []
    for island in islands:
        if island.uv_area <= 0.0:
            continue
        sign = 1 if island.signed_uv_area > 0 else -1 if island.signed_uv_area < 0 else 0
        if sign == 0:
            continue
        if sign != dominant or island.mixed_winding:
            findings.append({
                "island": island.index,
                "signed_area": island.signed_uv_area,
                "orientation": "mirrored" if sign != dominant else "mixed",
                "triangles": len(island.triangles),
            })
    return findings
