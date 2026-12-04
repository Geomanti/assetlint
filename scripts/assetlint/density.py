"""Texel density and island distortion.

Density is texels per metre: the number of texture pixels an island spends on
one square metre of the asset's surface. `sqrt(uv_metres² * W * H / m²)` is the
linear figure artists quote, and it is comparable across islands only when both
the UV area and the 3D area are computed the same way — both are sums of
triangle areas, so a mesh with uneven triangulation still reports the island's
own average.

Distortion is the spread inside one island: the ratio between the densest and
the thinnest triangle. A single triangle cannot be distorted by this measure,
which is honest — it is the islands that carry the problem.
"""
from __future__ import annotations

import math

from .islands import Island
from .mesh import Primitive, triangle_area2_3d, triangle_area2_uv


def island_density(island: Island, texture_size: int) -> float:
    if island.area_3d <= 0.0 or island.uv_area <= 0.0:
        return 0.0
    return math.sqrt(island.uv_area * texture_size * texture_size / island.area_3d)


def triangle_densities(primitive: Primitive, island: Island, texture_size: int) -> list[tuple[int, float]]:
    out = []
    uvs, positions = primitive.uvs, primitive.positions
    for t in island.triangles:
        i, j, k = primitive.triangles[t]
        uv2 = abs(triangle_area2_uv((uvs[i], uvs[j], uvs[k]))) * 0.5
        area3 = triangle_area2_3d((positions[i], positions[j], positions[k])) * 0.5
        if area3 <= 0.0 or uv2 <= 0.0:
            continue
        out.append((t, math.sqrt(uv2 * texture_size * texture_size / area3)))
    return out


def island_distortion(primitive: Primitive, island: Island, texture_size: int) -> float:
    values = sorted(d for _t, d in triangle_densities(primitive, island, texture_size))
    if len(values) < 2 or values[0] <= 0.0:
        return 1.0
    # the 5th/95th percentile ratio: one sliver triangle should not define the island
    low = values[max(0, int(len(values) * 0.05))]
    high = values[min(len(values) - 1, int(len(values) * 0.95))]
    return high / low if low > 0 else 1.0


def budget_status(density: float, budget: float, tolerance: float) -> str:
    if budget <= 0:
        return "unset"
    if density <= 0:
        return "empty"
    ratio = density / budget
    if abs(ratio - 1.0) <= tolerance:
        return "ok"
    return "low" if ratio < 1.0 else "high"
