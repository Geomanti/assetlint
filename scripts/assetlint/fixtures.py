"""Deterministic fixture generator.

Every case here is a mesh that puts one rule under pressure: a shared edge that
must not read as an overlap, a T-junction, a degenerate triangle, a sliver that
overlaps by one part in 4096, a mirrored island, two islands at different
densities, a gap of exactly one texel. The meshes are built as GLB bytes so the
tests exercise the same parser and the same kernel the CLI does — a fixture that
bypasses the file format proves nothing about the tool that reads files.

All coordinates are multiples of 2^-12, which float32 represents exactly near
1.0, so "exact" in the tests means exact for the values actually stored.
"""
from __future__ import annotations

import json
import struct

from . import glb

GRID = 4096.0        # 2^12; every fixture coordinate is k / GRID


def _g(k: float) -> float:
    return k / GRID


class Builder:
    """Collects quads and triangles, then emits one glTF 2.0 GLB."""

    def __init__(self):
        self.positions: list[tuple] = []
        self.uvs: list[tuple] = []
        self.triangles: list[tuple] = []
        self.name = "fixture"

    def quad(self, origin=(0.0, 0.0, 0.0), size=(1.0, 1.0), uv=(0.0, 0.0, 1.0, 1.0)) -> None:
        x, y, z = origin
        w, h = size
        u0, v0, u1, v1 = uv
        base = len(self.positions)
        self.positions.extend([(x, y, z), (x + w, y, z), (x + w, y + h, z), (x, y + h, z)])
        self.uvs.extend([(u0, v0), (u1, v0), (u1, v1), (u0, v1)])
        self.triangles.extend([(base, base + 1, base + 2), (base, base + 2, base + 3)])

    def triangle(self, points, uv_points) -> None:
        base = len(self.positions)
        self.positions.extend(points)
        self.uvs.extend(uv_points)
        self.triangles.append((base, base + 1, base + 2))

    def build(self) -> bytes:
        pos_flat = [c for p in self.positions for c in p]
        uv_flat = [c for uv in self.uvs for c in uv]
        idx_flat = [i for tri in self.triangles for i in tri]
        pos_bytes = struct.pack("<" + "f" * len(pos_flat), *pos_flat)
        uv_bytes = struct.pack("<" + "f" * len(uv_flat), *uv_flat)
        idx_bytes = struct.pack("<" + "I" * len(idx_flat), *idx_flat)
        blob = bytearray()
        views = {}
        for key, payload in (("pos", pos_bytes), ("uv", uv_bytes), ("idx", idx_bytes)):
            views[key] = {"buffer": 0, "byteOffset": len(blob), "byteLength": len(payload)}
            blob.extend(payload)
            blob.extend(b"\x00" * ((4 - len(blob) % 4) % 4))
        mins = [min(p[i] for p in self.positions) for i in range(3)]
        maxs = [max(p[i] for p in self.positions) for i in range(3)]
        views["pos"]["target"] = 34962
        views["uv"]["target"] = 34962
        views["idx"]["target"] = 34963
        doc = {
            "asset": {"version": "2.0", "generator": "assetlint fixtures"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0, "name": "fixture"}],
            "meshes": [{"name": self.name, "primitives": [{
                "attributes": {"POSITION": 0, "TEXCOORD_0": 1},
                "indices": 2, "mode": 4, "material": 0}]}],
            "materials": [{"name": "fixture", "pbrMetallicRoughness": {"baseColorFactor": [1, 1, 1, 1]}}],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": len(self.positions),
                 "type": "VEC3", "min": mins, "max": maxs},
                {"bufferView": 1, "componentType": 5126, "count": len(self.uvs), "type": "VEC2"},
                {"bufferView": 2, "componentType": 5125, "count": len(idx_flat), "type": "SCALAR"},
            ],
            "bufferViews": [views["pos"], views["uv"], views["idx"]],
            "buffers": [{"byteLength": len(blob)}],
        }
        return glb.make_glb(doc, bytes(blob))


def tile_rect(index: int, columns: int, pad: float) -> tuple:
    """A UV tile for one island, on a grid with `pad` UV units between tiles."""
    col, row = index % columns, index // columns
    width = (1.0 - pad * (columns + 1)) / columns
    u0 = pad + col * (width + pad)
    v0 = pad + row * (width + pad)
    return (u0, v0, u0 + width, v0 + width)


def clean_grid(columns: int = 4, rows: int = 4, pad: float = 0.02,
               texture_size: int = 1024, density: float = 512.0) -> bytes:
    """A grid of quads, each its own island, at exactly the standard's density.

    A tile of `w` UV units over a quad of `w * texture / density` metres reports
    `density` px/m, so this case is clean against the prop standard rather than
    merely overlap-free.
    """
    builder = Builder()
    builder.name = "clean_grid"
    tile = tile_rect(0, columns, pad)
    uv_width = tile[2] - tile[0]
    metres = uv_width * texture_size / density
    for row in range(rows):
        for col in range(columns):
            i = row * columns + col
            builder.quad(origin=(col * metres * 1.3, row * metres * 1.3, 0.0),
                         size=(metres, metres), uv=tile_rect(i, columns, pad))
    return builder.build()


def overlapping_grid(pad: float = 0.02, shift: float = 0.06) -> bytes:
    """Two tiles that overlap by `shift` UV units — the kernel must catch it."""
    builder = Builder()
    builder.name = "overlap"
    builder.quad(size=(1.0, 1.0), uv=(0.05, 0.05, 0.45, 0.45))
    builder.quad(size=(1.0, 1.0), uv=(0.05 + shift, 0.05, 0.45 + shift, 0.45))
    return builder.build()


def shared_edge_single_island(texture_size: int = 1024, density: float = 512.0) -> bytes:
    """A quad: two triangles sharing an edge and the same UVs. No overlap."""
    builder = Builder()
    builder.name = "shared_edge"
    uv = (0.2, 0.2, 0.8, 0.8)
    metres = (uv[2] - uv[0]) * texture_size / density
    builder.quad(size=(metres, metres), uv=uv)
    return builder.build()


def shared_edge_two_islands() -> bytes:
    """Two islands whose UV edges touch exactly: contact, not overlap."""
    builder = Builder()
    builder.name = "touching_islands"
    builder.quad(size=(1.0, 1.0), uv=(0.1, 0.1, 0.4, 0.4))
    builder.quad(size=(1.0, 1.0), uv=(0.4, 0.1, 0.7, 0.4))
    return builder.build()


def t_junction_mesh() -> bytes:
    """A long triangle above, two short ones below meeting at a vertex on its edge."""
    builder = Builder()
    builder.name = "t_junction"
    builder.triangle([(_g(-2048), _g(0), 0.0), (_g(2048), _g(0), 0.0), (0.0, _g(2048), 0.0)],
                     [(_g(1024), _g(1024)), (_g(3072), _g(1024)), (_g(2048), _g(3072))])
    builder.triangle([(_g(-2048), _g(0), 0.0), (0.0, _g(0), 0.0), (_g(-1024), _g(-2048), 0.0)],
                     [(_g(1024), _g(3072)), (_g(2048), _g(3072)), (_g(1536), _g(3584))])
    builder.triangle([(0.0, _g(0), 0.0), (_g(2048), _g(0), 0.0), (_g(1024), _g(-2048), 0.0)],
                     [(_g(2048), _g(3072)), (_g(3072), _g(3072)), (_g(2560), _g(3584))])
    return builder.build()


def degenerate_mesh() -> bytes:
    """A clean quad plus a triangle whose three points are collinear."""
    builder = Builder()
    builder.name = "degenerate"
    builder.quad(uv=(0.1, 0.1, 0.3, 0.3))
    builder.triangle([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (2.0, 0.0, 0.0)],
                     [(_g(2048), _g(2048)), (_g(3072), _g(3072)), (_g(3584), _g(3584))])
    return builder.build()


def sliver_overlap() -> bytes:
    """Two tiles overlapping by 1/4096 UV — invisible to the eye, exact to the kernel."""
    builder = Builder()
    builder.name = "sliver_overlap"
    builder.quad(size=(1.0, 1.0), uv=(0.1, 0.1, 0.3000, 0.3000))
    builder.quad(size=(1.0, 1.0), uv=(0.29975, 0.1, 0.5, 0.3000))
    return builder.build()


def mirrored_mesh() -> bytes:
    builder = Builder()
    builder.name = "mirrored"
    builder.quad(size=(1.0, 1.0), uv=(0.1, 0.1, 0.4, 0.4))
    builder.quad(size=(1.0, 1.0), uv=(0.7, 0.1, 0.4, 0.4))   # u runs backwards
    return builder.build()


def density_mix() -> bytes:
    """Same 3D size, UV tiles of different size: densities differ by 2x."""
    builder = Builder()
    builder.name = "density_mix"
    builder.quad(size=(1.0, 1.0), uv=(0.05, 0.05, 0.25, 0.25))
    builder.quad(size=(1.0, 1.0), uv=(0.05, 0.45, 0.45, 0.85))
    return builder.build()


def tight_padding(texture_size: int = 1024, gap_px: int = 1) -> bytes:
    gap = gap_px / float(texture_size)
    builder = Builder()
    builder.name = "tight_padding"
    builder.quad(size=(1.0, 1.0), uv=(0.1, 0.1, 0.1 + 0.3, 0.1 + 0.3))
    builder.quad(size=(1.0, 1.0), uv=(0.1 + 0.3 + gap, 0.1, 0.1 + 0.3 + gap + 0.3, 0.1 + 0.3))
    return builder.build()


def border_mesh() -> bytes:
    builder = Builder()
    builder.name = "border"
    builder.quad(size=(1.0, 1.0), uv=(0.001, 0.2, 0.3, 0.5))
    return builder.build()


def self_overlap_mesh() -> bytes:
    """Two connected triangles fold onto the same UV area inside one island."""
    builder = Builder()
    builder.name = "self_overlap"
    builder.quad(size=(1.0, 1.0), uv=(0.2, 0.2, 0.6, 0.6))
    builder.uvs[3] = (0.5, 0.3)  # same side of the shared diagonal as vertex 1
    return builder.build()


def single_island_off_budget() -> bytes:
    """A centered island whose absolute density can be repaired by uniform scaling."""
    builder = Builder()
    builder.name = "single_density"
    builder.quad(size=(1.0, 1.0), uv=(0.2, 0.2, 0.8, 0.8))
    return builder.build()


def non_finite_uv_mesh() -> bytes:
    builder = Builder()
    builder.name = "non_finite_uv"
    builder.quad(size=(1.0, 1.0), uv=(0.2, 0.2, 0.8, 0.8))
    builder.uvs[0] = (float("nan"), 0.2)
    return builder.build()


def stress_grid(columns: int = 224, rows: int = 224) -> bytes:
    """columns*rows quads = 2*columns*rows triangles; each quad one island."""
    builder = Builder()
    builder.name = f"stress_{columns}x{rows}"
    pad = 0.0005
    total = columns * rows
    for i in range(total):
        col, row = i % columns, i // columns
        builder.quad(origin=(col * 1.2, row * 1.2, 0.0), size=(1.0, 1.0),
                     uv=tile_rect(i, columns, pad))
    return builder.build()


def huge_glb(megabytes: int = 200) -> bytes:
    """A GLB whose BIN chunk is `megabytes` MB: parse must not decode it.

    The two small accessors cover the first 80 bytes of the chunk; the rest is a
    buffer the file claims and the check never reads. This is the shape a baked
    texture atlas has, and the reason `parse()` stops at the container and JSON.
    """
    bin_size = megabytes * 1024 * 1024
    doc = {
        "asset": {"version": "2.0", "generator": "assetlint fixtures"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"name": "huge", "primitives": [{
            "attributes": {"POSITION": 0, "TEXCOORD_0": 1}, "mode": 4}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5126, "count": 4, "type": "VEC2"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 48},
            {"buffer": 0, "byteOffset": 48, "byteLength": 32},
        ],
        "buffers": [{"byteLength": bin_size}],
    }
    return glb.make_glb(doc, b"\x00" * bin_size)


CASES = {
    "clean": clean_grid,
    "overlap": overlapping_grid,
    "shared-edge": shared_edge_single_island,
    "touching": shared_edge_two_islands,
    "t-junction": t_junction_mesh,
    "degenerate": degenerate_mesh,
    "sliver": sliver_overlap,
    "mirrored": mirrored_mesh,
    "density": density_mix,
    "tight-padding": tight_padding,
    "border": border_mesh,
    "self-overlap": self_overlap_mesh,
    "single-density": single_island_off_budget,
    "non-finite-uv": non_finite_uv_mesh,
    "stress": stress_grid,
    "huge": huge_glb,
}


def generate(case: str, **kwargs) -> bytes:
    if case not in CASES:
        raise KeyError(f"unknown fixture {case!r}; have {', '.join(sorted(CASES))}")
    return CASES[case](**kwargs)


def write(case: str, path, **kwargs) -> tuple[str, int]:
    payload = generate(case, **kwargs)
    with open(path, "wb") as fh:
        fh.write(payload)
    return str(path), len(payload)
