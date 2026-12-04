"""Turn decoded glTF geometry into triangles, and find the topology defects.

A primitive is only usable here when it is TRIANGLES (mode 4, the default) and
carries POSITION and TEXCOORD_0. Everything else is reported, not guessed: a
TRIANGLE_STRIP is not silently re-cut, because a wrong cut produces overlaps
that belong to the decoder rather than to the asset.

Vertex identity is the glTF index within a primitive. Two vertices with the same
position but different indices are two vertices — that is how a UV seam is
stored — and treating them as one would merge islands that the artist split.
"""
from __future__ import annotations

import math
from fractions import Fraction

from . import exact
from .glb import Gltf, GltfError, normalize_component

TRIANGLES_MODE = 4
MODE_NAMES = {0: "POINTS", 1: "LINES", 2: "LINE_LOOP", 3: "LINE_STRIP", 4: "TRIANGLES",
              5: "TRIANGLE_STRIP", 6: "TRIANGLE_FAN"}


class Primitive:
    def __init__(self, mesh_index: int, primitive_index: int, name: str):
        self.mesh_index = mesh_index
        self.primitive_index = primitive_index
        self.name = name
        self.positions: list[tuple] = []
        self.uvs: list[tuple] = []
        self.triangles: list[tuple] = []
        self.mode = TRIANGLES_MODE
        self.material = None
        self.problem: str | None = None
        self.uv_accessor: int | None = None
        self.position_accessor: int | None = None

    @property
    def label(self) -> str:
        return f"{self.name}[{self.primitive_index}]" if self.primitive_index else self.name

    def __repr__(self) -> str:
        return f"<Primitive {self.label} {len(self.triangles)} tris>"


class Scene:
    def __init__(self, doc: Gltf):
        self.doc = doc
        self.primitives: list[Primitive] = []
        self.skipped: list[tuple[str, str]] = []

    def triangles(self, primitive: Primitive):
        """(uv triangles, 3D triangles) — the same triangles in both spaces."""
        uv, p3 = [], []
        uvs, positions = primitive.uvs, primitive.positions
        for i, j, k in primitive.triangles:
            uv.append((uvs[i], uvs[j], uvs[k]))
            p3.append((positions[i], positions[j], positions[k]))
        return uv, p3


def _decode_vec(accessor, component_count: int, normalized: bool) -> list[tuple]:
    flat = accessor.values()
    if not normalized:
        return [tuple(flat[i * component_count:(i + 1) * component_count]) for i in range(accessor.count)]
    return [tuple(normalize_component(v, accessor.component_type)
                  for v in flat[i * component_count:(i + 1) * component_count])
            for i in range(accessor.count)]


def load(doc: Gltf) -> Scene:
    scene = Scene(doc)
    meshes = doc.json.get("meshes") or []
    for mesh_index, mesh in enumerate(meshes):
        mesh_name = str(mesh.get("name") or f"mesh{mesh_index}")
        for primitive_index, spec in enumerate(mesh.get("primitives") or []):
            prim = Primitive(mesh_index, primitive_index, mesh_name)
            prim.material = spec.get("material")
            mode = int(spec.get("mode", TRIANGLES_MODE))
            prim.mode = mode
            if mode != TRIANGLES_MODE:
                prim.problem = f"mode {mode} ({MODE_NAMES.get(mode, '?')}) is not TRIANGLES"
                scene.skipped.append((prim.label, prim.problem))
                continue
            attributes = spec.get("attributes") or {}
            if "POSITION" not in attributes:
                prim.problem = "no POSITION attribute"
                scene.skipped.append((prim.label, prim.problem))
                continue
            if "TEXCOORD_0" not in attributes:
                prim.problem = "no TEXCOORD_0 attribute — there is no UV layout to audit"
                scene.skipped.append((prim.label, prim.problem))
                continue
            try:
                pos_acc = doc.accessor(int(attributes["POSITION"]))
                uv_acc = doc.accessor(int(attributes["TEXCOORD_0"]))
                prim.uv_accessor = int(attributes["TEXCOORD_0"])
                prim.position_accessor = int(attributes["POSITION"])
                prim.positions = _decode_vec(pos_acc, 3, pos_acc.normalized)
                prim.uvs = _decode_vec(uv_acc, 2, uv_acc.normalized)
                count = pos_acc.count
                if uv_acc.count != count:
                    raise GltfError(
                        f"POSITION has {count} vertices, TEXCOORD_0 has {uv_acc.count}")
                indices = list(range(count))
                if "indices" in spec:
                    idx_acc = doc.accessor(int(spec["indices"]))
                    if idx_acc.type != "SCALAR":
                        raise GltfError(f"index accessor type is {idx_acc.type}, expected SCALAR")
                    indices = [int(v) for v in idx_acc.values()]
                if len(indices) % 3:
                    raise GltfError(f"{len(indices)} indices is not a multiple of 3")
                bad = [i for i in indices if not (0 <= i < count)]
                if bad:
                    raise GltfError(f"index {bad[0]} outside the {count} vertices")
                prim.triangles = [(indices[t], indices[t + 1], indices[t + 2])
                                  for t in range(0, len(indices), 3)]
            except GltfError as exc:
                prim.problem = str(exc)
                scene.skipped.append((prim.label, prim.problem))
                continue
            scene.primitives.append(prim)
    return scene


# -- degeneracy -----------------------------------------------------------

def _cross3(a, b, c):
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    return (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)


def triangle_area2_3d(triangle) -> float:
    cx, cy, cz = _cross3(*triangle)
    return math.sqrt(cx * cx + cy * cy + cz * cz)


def triangle_area2_uv(triangle) -> float:
    (ax, ay), (bx, by), (cx, cy) = triangle
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def area2_3d_exact_is_zero(triangle) -> bool:
    """Exact: the three points are collinear in 3D (every cross component is zero)."""
    a, b, c = triangle
    mag = max(1.0, abs(a[0]), abs(a[1]), abs(a[2]), abs(b[0]), abs(b[1]), abs(b[2]),
              abs(c[0]), abs(c[1]), abs(c[2]))
    cx, cy, cz = _cross3(a, b, c)
    if max(abs(cx), abs(cy), abs(cz)) > 1e-12 * mag * mag:
        return False
    fa = [Fraction(v) for v in a]
    fb = [Fraction(v) for v in b]
    fc = [Fraction(v) for v in c]
    ux, uy, uz = fb[0] - fa[0], fb[1] - fa[1], fb[2] - fa[2]
    vx, vy, vz = fc[0] - fa[0], fc[1] - fa[1], fc[2] - fa[2]
    return (uy * vz - uz * vy) == 0 and (uz * vx - ux * vz) == 0 and (ux * vy - uy * vx) == 0


def degenerate_triangles(primitive: Primitive) -> list[dict]:
    """Triangles with no area in UV space or in 3D, and triangles with a repeated index."""
    uv_tris, p3_tris = [], []
    uvs, positions = primitive.uvs, primitive.positions
    degenerate = []
    for t, (i, j, k) in enumerate(primitive.triangles):
        reasons = []
        if i == j or j == k or i == k:
            reasons.append("repeated_index")
        uv_tri = (uvs[i], uvs[j], uvs[k])
        if exact.orient_sign(*uv_tri[0], *uv_tri[1], *uv_tri[2]) == 0:
            reasons.append("zero_area_uv")
        p3 = (positions[i], positions[j], positions[k])
        if area2_3d_exact_is_zero(p3):
            reasons.append("zero_area_3d")
        if reasons:
            degenerate.append({"triangle": t, "vertices": [i, j, k], "reasons": reasons,
                               "uv": uv_tri})
        uv_tris.append(uv_tri)
        p3_tris.append(p3)
    return degenerate


def non_finite_uvs(primitive: Primitive) -> list[int]:
    return [i for i, (u, v) in enumerate(primitive.uvs)
            if not (math.isfinite(u) and math.isfinite(v))]


def out_of_range_uvs(primitive: Primitive, slack: float = 1e-6) -> int:
    return sum(1 for u, v in primitive.uvs
               if u < -slack or u > 1 + slack or v < -slack or v > 1 + slack)


# -- T-junctions ----------------------------------------------------------

def _weld_positions(positions: list[tuple]) -> list[int]:
    seen: dict[tuple, int] = {}
    out = []
    for p in positions:
        key = (float(p[0]), float(p[1]), float(p[2]))
        out.append(seen.setdefault(key, len(seen)))
    return out


def t_junctions(primitive: Primitive, limit: int = 32) -> list[dict]:
    """Vertices that sit strictly inside another triangle's edge.

    A T-junction is a crack: the long edge is one segment, the two short edges
    meet it at a point that never got welded. Nothing in the UV layout can repair
    it, so it is reported as a mesh defect with the vertex and the edge.
    """
    positions = primitive.positions
    if not positions:
        return []
    weld = _weld_positions(positions)
    unique: dict[int, tuple] = {}
    for index, canonical in enumerate(weld):
        unique.setdefault(canonical, positions[index])
    points = list(unique.items())          # (canonical id, position)

    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]
    span = max(max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs), 1e-9)
    cell = span / 64.0
    origin = (min(xs), min(ys), min(zs))

    def cell_of(p):
        return (int((p[0] - origin[0]) // cell), int((p[1] - origin[1]) // cell),
                int((p[2] - origin[2]) // cell))

    buckets: dict[tuple, list[tuple]] = {}
    for canonical, p in points:
        buckets.setdefault(cell_of(p), []).append((canonical, p))

    def cells_for_edge(a, b):
        lo = cell_of((min(a[0], b[0]), min(a[1], b[1]), min(a[2], b[2])))
        hi = cell_of((max(a[0], b[0]), max(a[1], b[1]), max(a[2], b[2])))
        if (hi[0] - lo[0] + 1) * (hi[1] - lo[1] + 1) * (hi[2] - lo[2] + 1) > 4096:
            return None
        for ix in range(lo[0], hi[0] + 1):
            for iy in range(lo[1], hi[1] + 1):
                for iz in range(lo[2], hi[2] + 1):
                    yield (ix, iy, iz)

    findings = []
    seen_edges = set()
    for i, j, k in primitive.triangles:
        # a zero-area triangle's own edge contains its third vertex: that is a
        # degenerate triangle, already reported, not a T-junction in the mesh
        if area2_3d_exact_is_zero((positions[i], positions[j], positions[k])):
            continue
        for a, b in ((i, j), (j, k), (k, i)):
            ca, cb = weld[a], weld[b]
            key = (ca, cb) if ca < cb else (cb, ca)
            if key in seen_edges or ca == cb:
                continue
            seen_edges.add(key)
            pa, pb = positions[a], positions[b]
            cells = cells_for_edge(pa, pb)
            if cells is None:
                candidates = points
            else:
                candidates = []
                for c in cells:
                    candidates.extend(buckets.get(c, ()))
            for canonical, p in candidates:
                if canonical in (ca, cb):
                    continue
                if not _strictly_on_segment(p, pa, pb):
                    continue
                findings.append({"edge": [a, b], "vertex": canonical, "position": p})
                if len(findings) >= limit:
                    return findings
    return findings


def _strictly_on_segment(p, a, b) -> bool:
    """True when p lies on the open segment ab, decided exactly near the line."""
    inside = False
    for axis in range(3):
        lo = a[axis] if a[axis] < b[axis] else b[axis]
        hi = b[axis] if a[axis] < b[axis] else a[axis]
        if p[axis] < lo or p[axis] > hi:
            return False
        if lo < p[axis] < hi:
            inside = True
    if not inside:
        return False
    # a point inside the edge's box may still be off the line; the cross product
    # is the test, and the exact fallback runs only when the float answer is
    # within rounding error of zero
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    wx, wy, wz = p[0] - a[0], p[1] - a[1], p[2] - a[2]
    cx = uy * wz - uz * wy
    cy = uz * wx - ux * wz
    cz = ux * wy - uy * wx
    mag = (abs(uy * wz) + abs(uz * wy) + abs(uz * wx) + abs(ux * wz)
           + abs(ux * wy) + abs(uy * wx))
    if max(abs(cx), abs(cy), abs(cz)) > 8.0 * 3.6e-15 * mag + 1e-300:
        return False
    fa, fb, fp = ([Fraction(v) for v in a], [Fraction(v) for v in b],
                  [Fraction(v) for v in p])
    fu = [fb[i] - fa[i] for i in range(3)]
    fw = [fp[i] - fa[i] for i in range(3)]
    return (fu[1] * fw[2] - fu[2] * fw[1] == 0
            and fu[2] * fw[0] - fu[0] * fw[2] == 0
            and fu[0] * fw[1] - fu[1] * fw[0] == 0)
