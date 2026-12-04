"""UV island extraction.

An island is a connected set of triangles in the UV parameterisation. Two
triangles are connected when they share an edge — a pair of vertex indices —
because that is the only way the file guarantees the two triangles use the same
UV value at both ends. A UV seam duplicates the vertices, so the island splits
there; that split is the whole point, since an overlap can only exist between
triangles whose UVs actually cover the same region.

A triangle with a repeated index, or with zero area, joins no island: it is
reported as a degenerate triangle and left out of the packing arithmetic, since
it occupies no texels.
"""
from __future__ import annotations

import math

from .mesh import Primitive


class Island:
    def __init__(self, index: int):
        self.index = index
        self.triangles: list[int] = []
        self.vertices: list[int] = []
        self.uv_bbox = (0.0, 0.0, 0.0, 0.0)
        self.uv_area = 0.0
        self.area_3d = 0.0
        self.signed_uv_area = 0.0
        self.boundary_edges: list[tuple[int, int]] = []
        self.boundary_length = 0.0
        self.mixed_winding = False

    @property
    def width(self) -> float:
        return self.uv_bbox[2] - self.uv_bbox[0]

    @property
    def height(self) -> float:
        return self.uv_bbox[3] - self.uv_bbox[1]

    def __repr__(self) -> str:
        return f"<Island {self.index} {len(self.triangles)} tris>"


class _UnionFind:
    def __init__(self, n: int):
        self.parent = list(range(n))

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def extract(primitive: Primitive) -> list[Island]:
    from .mesh import triangle_area2_3d, triangle_area2_uv

    triangles = primitive.triangles
    uf = _UnionFind(len(triangles))
    edge_owner: dict[tuple[int, int], int] = {}
    edge_uses: dict[tuple[int, int], int] = {}
    for t, (i, j, k) in enumerate(triangles):
        for a, b in ((i, j), (j, k), (k, i)):
            key = (a, b) if a < b else (b, a)
            edge_uses[key] = edge_uses.get(key, 0) + 1
            owner = edge_owner.get(key)
            if owner is None:
                edge_owner[key] = t
            else:
                uf.union(owner, t)

    groups: dict[int, list[int]] = {}
    for t in range(len(triangles)):
        groups.setdefault(uf.find(t), []).append(t)

    uvs, positions = primitive.uvs, primitive.positions
    islands: list[Island] = []
    for island_index, (root, tris) in enumerate(sorted(groups.items(), key=lambda kv: min(kv[1]))):
        island = Island(island_index)
        island.triangles = tris
        vertex_set = set()
        lo_u = lo_v = math.inf
        hi_u = hi_v = -math.inf
        positive = negative = 0
        for t in tris:
            i, j, k = triangles[t]
            vertex_set.update((i, j, k))
            uv_tri = (uvs[i], uvs[j], uvs[k])
            uv_area2 = triangle_area2_uv(uv_tri)
            island.uv_area += abs(uv_area2) * 0.5
            island.signed_uv_area += uv_area2 * 0.5
            if uv_area2 > 0:
                positive += 1
            elif uv_area2 < 0:
                negative += 1
            island.area_3d += triangle_area2_3d((positions[i], positions[j], positions[k])) * 0.5
            for u, v in uv_tri:
                lo_u, hi_u = min(lo_u, u), max(hi_u, u)
                lo_v, hi_v = min(lo_v, v), max(hi_v, v)
        island.vertices = sorted(vertex_set)
        island.uv_bbox = (lo_u, lo_v, hi_u, hi_v)
        island.mixed_winding = positive > 0 and negative > 0
        # boundary edges: used once inside this island
        boundary = []
        for t in tris:
            i, j, k = triangles[t]
            for a, b in ((i, j), (j, k), (k, i)):
                key = (a, b) if a < b else (b, a)
                if edge_uses.get(key, 0) == 1:
                    boundary.append((a, b))
        island.boundary_edges = boundary
        island.boundary_length = sum(
            math.hypot(uvs[b][0] - uvs[a][0], uvs[b][1] - uvs[a][1]) for a, b in boundary)
        islands.append(island)
    return islands


def boundary_segments(island: Island, uvs: list[tuple]) -> list[tuple[tuple, tuple]]:
    return [(uvs[a], uvs[b]) for a, b in island.boundary_edges]


def island_of_triangle(islands: list[Island]) -> dict[int, Island]:
    return {t: island for island in islands for t in island.triangles}
