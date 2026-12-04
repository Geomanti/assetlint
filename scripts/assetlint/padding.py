"""Padding, mip bleed and border contact.

Two islands need a gap between them, measured in texels, because filtering at a
lower mip level samples a box wider than one texel: at mip k a texel covers
2^k texels of mip 0, so a gap of `g` texels is still separate while
`g / 2^k >= 1`, and merges at the first level where it is not. Bleeding at mip k
is therefore a gap of `2^k` texels or less, and the standard names the deepest
mip the asset must survive.

Distance is measured between island boundaries, not bounding boxes: two L-shapes
can have overlapping boxes and a metre of clear space between their polygons.
"""
from __future__ import annotations

import math

from . import exact
from .islands import Island


def required_padding_px(min_padding_px: float, bleed_mip_limit: int) -> float:
    """The larger of the standard's artistic minimum and what the mip chain needs."""
    return max(float(min_padding_px), float(2 ** max(0, bleed_mip_limit)))


class IslandEdges:
    """Boundary segments of one island, each with its bounding box precomputed."""

    __slots__ = ("segments",)

    def __init__(self, island: Island, uvs: list[tuple]):
        self.segments = []
        for a, b in island.boundary_edges:
            a0, a1 = uvs[a], uvs[b]
            self.segments.append((a0, a1,
                                  min(a0[0], a1[0]), max(a0[0], a1[0]),
                                  min(a0[1], a1[1]), max(a0[1], a1[1])))


def edge_cache(islands: list[Island], uvs: list[tuple]) -> list[IslandEdges]:
    return [IslandEdges(island, uvs) for island in islands]


def _min_segment_distance2(a_edges: IslandEdges, b_edges: IslandEdges, cutoff: float,
                           stop_below: float | None):
    best2 = cutoff * cutoff
    for a0, a1, aminx, amaxx, aminy, amaxy in a_edges.segments:
        for b0, b1, bminx, bmaxx, bminy, bmaxy in b_edges.segments:
            if (bmaxx < aminx - cutoff or bminx > amaxx + cutoff
                    or bmaxy < aminy - cutoff or bminy > amaxy + cutoff):
                continue
            d2 = exact.segment_distance2(a0, a1, b0, b1)
            if d2 < best2:
                best2 = d2
                if best2 == 0.0 or (stop_below is not None and best2 < stop_below):
                    return best2
    return best2


def island_gap_px(island_a: Island, island_b: Island, uvs: list[tuple], texture_size: int,
                  cutoff_px: float, stop_below_px: float | None = None,
                  a_edges: IslandEdges | None = None, b_edges: IslandEdges | None = None) -> float:
    """Smallest boundary-to-boundary distance between two islands, in texels.

    With `stop_below_px` the result is an upper bound: the scan stops at the first
    pair closer than that bound, which is all a pass/fail check needs. Reporting
    calls without it and pays for the full minimum.
    """
    cutoff_uv = cutoff_px / float(texture_size)
    a_edges = a_edges or IslandEdges(island_a, uvs)
    b_edges = b_edges or IslandEdges(island_b, uvs)
    if not a_edges.segments or not b_edges.segments:
        return cutoff_px
    stop2 = None if stop_below_px is None else (stop_below_px / float(texture_size)) ** 2
    best2 = _min_segment_distance2(a_edges, b_edges, cutoff_uv, stop2)
    # a float result within 1% of the threshold is decided exactly: the check
    # compares against a hard number, and a rounding error there is a false pass
    if abs(best2 - cutoff_uv * cutoff_uv) <= (cutoff_uv * cutoff_uv) * 0.01:
        exact_best = None
        for a0, a1, aminx, amaxx, aminy, amaxy in a_edges.segments:
            for b0, b1, bminx, bmaxx, bminy, bmaxy in b_edges.segments:
                if (bmaxx < aminx - cutoff_uv or bminx > amaxx + cutoff_uv
                        or bmaxy < aminy - cutoff_uv or bminy > amaxy + cutoff_uv):
                    continue
                candidate = exact.segment_distance2_exact(a0, a1, b0, b1)
                if exact_best is None or candidate < exact_best:
                    exact_best = candidate
        if exact_best is not None:
            return math.sqrt(float(exact_best)) * texture_size
    return math.sqrt(best2) * texture_size


def border_violations(islands: list[Island], texture_size: int, border_px: float) -> list[dict]:
    margin = border_px / float(texture_size)
    findings = []
    for island in islands:
        u0, v0, u1, v1 = island.uv_bbox
        closest = min(u0, v0, 1.0 - u1, 1.0 - v1)
        if closest < margin:
            findings.append({"island": island.index, "gap_px": closest * texture_size,
                             "required_px": border_px, "bbox": island.uv_bbox})
    return findings


def _rect_gap_px(a: Island, b: Island, texture_size: int) -> float:
    """Gap between the two UV bounding boxes — a lower bound on the polygon gap."""
    ax0, ay0, ax1, ay1 = a.uv_bbox
    bx0, by0, bx1, by1 = b.uv_bbox
    dx = max(bx0 - ax1, ax0 - bx1, 0.0)
    dy = max(by0 - ay1, ay0 - by1, 0.0)
    return math.hypot(dx, dy) * texture_size


class PaddingScan:
    """The pairs that are too close, plus how the scan went.

    `count` is the number of violating pairs found; `truncated` says the scan hit
    its budget before visiting every candidate, so a caller must phrase the total
    as "at least".
    """

    def __init__(self, pairs, count, scanned, truncated):
        self.pairs = pairs
        self.count = count
        self.scanned = scanned
        self.truncated = truncated

    def __len__(self):
        return len(self.pairs)

    def __iter__(self):
        return iter(self.pairs)

    @property
    def worst(self):
        return self.pairs[0] if self.pairs else None


def tight_pairs(islands: list[Island], uvs: list[tuple], texture_size: int,
                required_px: float, limit: int = 64, report: int = 16,
                max_pairs: int = 400000) -> PaddingScan:
    """Pairs of islands closer than `required_px`, worst first.

    The bounding-box gap filters most pairs without touching a segment: it is
    never larger than the polygon gap, so a box gap at or above the requirement
    settles the pair. `max_pairs` bounds the work on a pathological atlas; when
    the scan stops early the audit says "at least", because a proven presence is
    still a proven presence and a fabricated total would not be.
    """
    n = len(islands)
    if n < 2:
        return PaddingScan([], 0, 0, False)
    req_uv = required_px / float(texture_size)
    cell = max(req_uv, 1e-9)
    edges = edge_cache(islands, uvs)

    grid: dict[tuple[int, int], list[int]] = {}
    for island in islands:
        u0, v0, u1, v1 = island.uv_bbox
        cx0, cy0 = math.floor((u0 - req_uv) / cell), math.floor((v0 - req_uv) / cell)
        cx1, cy1 = math.floor((u1 + req_uv) / cell), math.floor((v1 + req_uv) / cell)
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                grid.setdefault((cx, cy), []).append(island.index)

    checked: set[tuple[int, int]] = set()
    violations: list[tuple[int, int]] = []
    scanned = 0
    truncated = False
    for members in grid.values():
        if truncated:
            break
        if len(members) < 2:
            continue
        for i in range(len(members)):
            if truncated:
                break
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                key = (a, b) if a < b else (b, a)
                if key in checked:
                    continue
                checked.add(key)
                scanned += 1
                if scanned > max_pairs:
                    truncated = True
                    break
                ia, ib = islands[a], islands[b]
                if _rect_gap_px(ia, ib, texture_size) >= required_px:
                    continue
                gap = island_gap_px(ia, ib, uvs, texture_size, required_px,
                                    stop_below_px=required_px,
                                    a_edges=edges[a], b_edges=edges[b])
                if gap < required_px:
                    violations.append(key)
    findings = []
    for a, b in violations[:max(report, limit)]:
        gap = island_gap_px(islands[a], islands[b], uvs, texture_size, required_px * 1.5,
                            a_edges=edges[a], b_edges=edges[b])
        findings.append({"islands": (a, b), "gap_px": gap, "required_px": required_px})
    findings.sort(key=lambda row: row["gap_px"])
    return PaddingScan(findings[:limit], len(violations), scanned, truncated)
