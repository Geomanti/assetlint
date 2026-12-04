"""Exact UV overlap detection: a uniform grid for candidates, rational predicates for answers.

Broad phase only proposes pairs; it never decides. A pair proposed and rejected
by the kernel costs time, a pair never proposed is a missed overlap that no
later stage can detect — so the grid inserts every triangle whose bounding box
touches a cell, and inflates nothing. Bounding boxes that touch are candidates,
because a shared edge is exactly the case where the boxes touch.
"""
from __future__ import annotations

import math
import time
from statistics import median

from . import exact


def triangles_of(primitive, limit: int | None = None) -> list[tuple[tuple, tuple, tuple]]:
    uvs = primitive.uvs
    out = []
    for n, (i, j, k) in enumerate(primitive.triangles):
        if limit is not None and n >= limit:
            break
        out.append((uvs[i], uvs[j], uvs[k]))
    return out


def _bbox(triangle):
    (ax, ay), (bx, by), (cx, cy) = triangle
    return (min(ax, bx, cx), min(ay, by, cy), max(ax, bx, cx), max(ay, by, cy))


def _has_area(triangle) -> bool:
    """Exact area sign with a conservative float filter."""
    (ax, ay), (bx, by), (cx, cy) = triangle
    return exact.orient_sign(ax, ay, bx, by, cx, cy) != 0


def find_overlaps(triangles: list[tuple]) -> dict[tuple[int, int], float]:
    """Map of (triangle index, triangle index) -> twice the overlap area.

    Both indices are ordered low to high. Triangles with no area are skipped:
    they cover no texels, and the degenerate-triangle check reports them.
    """
    n = len(triangles)
    boxes = []
    widths = []
    has_area = []
    for triangle in triangles:
        box = _bbox(triangle)
        boxes.append(box)
        widths.append(max(box[2] - box[0], box[3] - box[1]))
        has_area.append(_has_area(triangle))
    if n < 2:
        return {}
    positive = [w for w in widths if w > 0.0]
    cell = median(positive) if positive else 1.0
    if cell <= 0.0 or not math.isfinite(cell):
        cell = 1.0

    def cell_bounds(box):
        ratios = (box[0] / cell, box[1] / cell, box[2] / cell, box[3] / cell)
        if not all(math.isfinite(v) for v in ratios):
            return None
        return tuple(math.floor(v) for v in ratios)

    grid: dict[tuple[int, int], list[int]] = {}
    large: list[int] = []
    for t, (x0, y0, x1, y1) in enumerate(boxes):
        bounds = cell_bounds((x0, y0, x1, y1))
        if bounds is None:
            large.append(t)
            continue
        cx0, cy0, cx1, cy1 = bounds
        if (cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 4096:
            large.append(t)
            continue
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                grid.setdefault((cx, cy), []).append(t)

    tested: set[tuple[int, int]] = set()
    overlaps: dict[tuple[int, int], float] = {}

    def consider(a: int, b: int) -> None:
        if a > b:
            a, b = b, a
        key = (a, b)
        if key in tested:
            return
        tested.add(key)
        ba, bb = boxes[a], boxes[b]
        if ba[2] < bb[0] or bb[2] < ba[0] or ba[3] < bb[1] or bb[3] < ba[1]:
            return
        if not has_area[a] or not has_area[b]:
            return
        if exact.separated_fast(triangles[a], triangles[b]):
            return
        area2 = exact.exact_overlap_area2(triangles[a], triangles[b])
        if area2 > 0:
            overlaps[key] = exact.area2_to_float(area2)

    for members in grid.values():
        if len(members) < 2:
            continue
        for i in range(len(members)):
            a = members[i]
            for j in range(i + 1, len(members)):
                consider(a, members[j])
    # Deferred boxes may span billions (or an overflowed number) of cells.
    # Compare them directly with every ordinary triangle instead of iterating
    # that coordinate range; this is complete and bounded by the triangle count.
    large_set = set(large)
    ordinary = [t for t in range(n) if t not in large_set]
    for a in large:
        for b in ordinary:
            consider(a, b)
    # Large boxes are not present in `grid`; compare the deferred set itself too.
    for i, a in enumerate(large):
        for b in large[i + 1:]:
            consider(a, b)
    return overlaps


def brute_force_overlaps(triangles: list[tuple], skip_zero_area: bool = True) -> dict[tuple[int, int], object]:
    """The reference: every pair, always rational, no grid, no filter.

    Only usable on small meshes — it is the oracle in the tests, not the
    production path.
    """
    overlaps = {}
    for a in range(len(triangles)):
        if skip_zero_area and not _has_area(triangles[a]):
            continue
        for b in range(a + 1, len(triangles)):
            if skip_zero_area and not _has_area(triangles[b]):
                continue
            area2 = exact.exact_overlap_area2(triangles[a], triangles[b])
            if area2 > 0:
                overlaps[(a, b)] = area2
    return overlaps


def pair_islands(overlaps: dict[tuple[int, int], float], islands, triangles_per_island: dict[int, int]):
    """Group triangle overlaps by the island pair they belong to."""
    island_of: dict[int, int] = {}
    for island in islands:
        for t in island.triangles:
            island_of[t] = island.index
    grouped: dict[tuple[int, int], dict] = {}
    for (a, b), area2 in overlaps.items():
        ia, ib = island_of.get(a, -1), island_of.get(b, -1)
        if ia < 0 or ib < 0:
            continue
        # (i, i) is a folded/self-overlapping island.  It is a real UV overlap
        # and must not disappear merely because rigid island packing cannot fix it.
        key = (ia, ib) if ia <= ib else (ib, ia)
        row = grouped.setdefault(key, {"islands": key, "triangles": 0, "area": 0.0})
        row["triangles"] += 1
        row["area"] += area2 * 0.5
    return grouped


def timed_find(triangles: list[tuple]) -> tuple[dict[tuple[int, int], float], float]:
    start = time.perf_counter()
    result = find_overlaps(triangles)
    return result, time.perf_counter() - start
