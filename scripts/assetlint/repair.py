"""Repack islands so the exact kernel reports no overlap.

Three moves, in this order, and nothing else:

1. **Uniform scale per island** to the standard's texel budget. Uniform means the
   island's shape is preserved — every distance inside it scales by the same
   factor — and it is the only scaling that keeps the texture from shearing.
2. **Shelf packing** of the scaled bounding boxes with the standard's padding.
   Bounding boxes are separated by at least the padding, so the polygons inside
   them are too; that is an argument, and the kernel still verifies it, because
   an argument about floats is worth exactly what the check says it is.
3. **A single global fit factor** when the packed layout does not fit the tile.
   It multiplies every island by the same number, so islands stay equally dense;
   what changes is the density achieved, and the report says which number that is.

3D geometry is never touched. A fix that moved a vertex in space would be a
different asset, not a repaired one.
"""
from __future__ import annotations

import copy
import shutil
import struct
from pathlib import Path

from . import audit as audit_mod
from . import density as density_mod, glb
from .standard import Standard


class RepairResult:
    def __init__(self, source: Path, output: Path | None):
        self.source = Path(source)
        self.output = Path(output) if output else None
        self.changed = False
        self.reason = ""
        self.primitives_repaired = 0
        self.islands_moved = 0
        self.scale = 1.0
        self.density_achieved: float | None = None
        self.before: dict = {}
        self.after: dict = {}
        self.remaining: list[str] = []
        self.bytes_written = 0

    def to_dict(self) -> dict:
        return {
            "file": str(self.source),
            "output": str(self.output) if self.output else None,
            "changed": self.changed,
            "reason": self.reason,
            "primitives_repaired": self.primitives_repaired,
            "islands_moved": self.islands_moved,
            "fit_scale": round(self.scale, 6),
            "density_achieved_px_per_m": (round(self.density_achieved, 2)
                                          if self.density_achieved is not None else None),
            "before": self.before,
            "after": self.after,
            "remaining": self.remaining,
            "bytes_written": self.bytes_written,
        }


def needs_repair(pa: audit_mod.PrimitiveAudit, standard: Standard) -> bool:
    """Whether this primitive has a layout defect that repacking can attempt.

    Absolute density matters even for one island (or an equally scaled atlas):
    when it can reach the budget without changing shape, `fix` must do so.  If
    the tile cannot hold that budget, the quantized no-change check below keeps
    a second run byte-idempotent and the final audit reports the shortfall.
    """
    if pa.overlaps:
        return True
    if pa.tight or pa.border:
        return True
    values = [d for d in pa.densities.values() if d > 0]
    if any(standard.budget_px_per_m > 0
           and abs(d / standard.budget_px_per_m - 1.0) > standard.density_tolerance
           for d in values):
        return True
    return False


def _layout(sizes, factor, gap, margin):
    """Shelf-pack `sizes` at `factor`. Returns placements or None when it does not fit."""
    usable = 1.0 - 2.0 * margin
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0], i))
    placements = [None] * len(sizes)
    x, y, row_height = margin, margin, 0.0
    for i in order:
        w = sizes[i][0] * factor
        h = sizes[i][1] * factor
        if w > usable + 1e-12 or h > usable + 1e-12:
            return None
        if x + w > margin + usable + 1e-12:
            x = margin
            y += row_height + gap
            row_height = 0.0
        if y + h > margin + usable + 1e-12:
            return None
        placements[i] = (x, y)
        x += w + gap
        row_height = max(row_height, h)
    return placements


def _fit(sizes, gap, margin):
    """Largest uniform factor <= 1 that fits the tile, or None."""
    if not sizes:
        return 1.0, []
    if _layout(sizes, 1.0, gap, margin) is not None:
        return 1.0, _layout(sizes, 1.0, gap, margin)
    low, high = 1e-6, 1.0
    best = None
    for _ in range(48):
        mid = (low + high) / 2.0
        placements = _layout(sizes, mid, gap, margin)
        if placements is None:
            high = mid
        else:
            best = (mid, placements)
            low = mid
    return best if best else (None, [])


def repack_primitive(primitive, islands, standard: Standard, padding_px: float):
    """New UVs for every vertex of the primitive, or None when there is nothing to move."""
    size = float(standard.texture_size)
    # A nominal 8.000 px gap can round just below 8 when written as float32.
    # Sixteen float32 ULPs at UV=1 is a tiny, explicit storage guard (about
    # 0.004 px at 1K); it strengthens rather than relaxes the standard.
    storage_guard = 16.0 * 2.0 ** -24
    gap = max(padding_px, 0.0) / size + storage_guard
    margin = max(gap, standard.border_px / size + storage_guard)

    scales = {}
    sizes = []
    for island in islands:
        d = density_mod.island_density(island, standard.texture_size)
        if island.uv_area <= 0.0 or island.area_3d <= 0.0 or d <= 0.0 or standard.budget_px_per_m <= 0:
            scales[island.index] = 1.0
            sizes.append((island.width, island.height))
            continue
        s = standard.budget_px_per_m / d
        scales[island.index] = s
        sizes.append((island.width * s, island.height * s))

    factor, placements = _fit(sizes, gap, margin)
    if factor is None:
        return None, 1.0
    if factor >= 1.0:
        factor = 1.0

    new_uvs = list(primitive.uvs)
    for island, place in zip(islands, placements):
        if place is None:
            continue
        u0, v0, _u1, _v1 = island.uv_bbox
        s = scales[island.index] * factor
        x, y = place
        for vertex in island.vertices:
            u, v = primitive.uvs[vertex]
            new_uvs[vertex] = ((u - u0) * s + x, (v - v0) * s + y)
    return new_uvs, factor


def _flatten(uvs) -> list[float]:
    out = []
    for u, v in uvs:
        out.append(u)
        out.append(v)
    return out


def _same_float32_uvs(candidate, current) -> bool:
    """Would appending this candidate change the UV values the GLB actually stores?"""
    try:
        packed = struct.pack("<" + "f" * (2 * len(candidate)), *_flatten(candidate))
        stored = struct.unpack("<" + "f" * (2 * len(candidate)), packed)
    except (OverflowError, struct.error):
        return False
    quantized = [(stored[i], stored[i + 1]) for i in range(0, len(stored), 2)]
    return quantized == list(current)


def _append_primitive_uvs(doc, primitive, values) -> None:
    """Give this primitive a private accessor, leaving every shared user untouched."""
    old_index = primitive.uv_accessor
    spec = copy.deepcopy(doc.json["accessors"][old_index])
    doc.json["accessors"].append(spec)
    new_index = len(doc.json["accessors"]) - 1
    attributes = doc.json["meshes"][primitive.mesh_index]["primitives"][
        primitive.primitive_index]["attributes"]
    attributes["TEXCOORD_0"] = new_index
    primitive.uv_accessor = new_index
    doc.append_accessor_data(new_index, _flatten(values), component_type=5126,
                             accessor_type="VEC2")


def _copy_unchanged(source: Path, target: Path, in_place: bool) -> int:
    if not in_place and source.resolve() != target.resolve():
        shutil.copyfile(source, target)
    return source.stat().st_size


def fix_file(path: str | Path, standard: Standard, out_path: str | Path | None = None,
             in_place: bool = False) -> RepairResult:
    path = Path(path)
    target = path if in_place else Path(out_path) if out_path else path.with_name(
        path.stem + ".fixed" + path.suffix)
    result = RepairResult(path, target)
    doc = glb.parse(path)
    before = audit_mod.audit_document(doc, standard, path, include_t_junctions=True)
    result.before = {
        "triangles": before.counts.get("triangles", 0),
        "islands": before.counts.get("islands", 0),
        "errors": len(before.errors),
        "overlap_pairs": sum(len(pa.island_overlaps) for pa in before.primitives),
    }

    targets = [(pa, pa.primitive) for pa in before.primitives if needs_repair(pa, standard)]
    if not targets:
        result.changed = False
        result.reason = "layout already satisfies the standard's layout rules; file left as it is"
        result.density_achieved = _median_density(before)
        result.remaining = [f"{f.code}: {f.message}" for f in before.errors]
        result.bytes_written = _copy_unchanged(path, target, in_place)
        return result

    if not standard.repair_enabled:
        result.reason = "the standard disables repair (repair.enabled = false)"
        result.remaining = [f"{f.code}: {f.message}" for f in before.errors]
        result.after = dict(result.before)
        result.bytes_written = _copy_unchanged(path, target, in_place)
        return result

    padding_px = standard.repair_padding_px
    changed_any = False
    fit_scale = 1.0
    for pa, primitive in targets:
        new_uvs = None
        factor = None
        for attempt in range(3):
            new_uvs, factor = repack_primitive(
                primitive, pa.islands, standard, padding_px + attempt)
            if new_uvs is not None:
                break
        if new_uvs is None:
            result.remaining.append(
                f"{primitive.label}: the islands do not fit the {standard.texture_size}px tile "
                f"at any scale, even with no padding")
            continue
        if primitive.uv_accessor is None:
            continue
        if _same_float32_uvs(new_uvs, primitive.uvs):
            result.remaining.append(
                f"{primitive.label}: repacking would leave the stored UVs unchanged")
            continue
        _append_primitive_uvs(doc, primitive, new_uvs)
        primitive.uvs = new_uvs
        changed_any = True
        fit_scale = min(fit_scale, factor)
        result.primitives_repaired += 1
        result.islands_moved += len(pa.islands)

    if not changed_any:
        result.reason = "no primitive could be repacked; the input bytes were preserved"
        result.remaining.extend(f"{f.code}: {f.message}" for f in before.errors)
        result.after = dict(result.before)
        result.density_achieved = _median_density(before)
        result.bytes_written = _copy_unchanged(path, target, in_place)
        return result

    # verify the result with the same kernel that found the problem
    payload = glb.make_glb(doc.json, doc.bin_chunk or b"", chunks=doc.chunks)
    check = glb.parse_bytes(payload, path)
    after = audit_mod.audit_document(check, standard, path, include_t_junctions=True)
    result.after = {
        "triangles": after.counts.get("triangles", 0),
        "islands": after.counts.get("islands", 0),
        "errors": len(after.errors),
        "overlap_pairs": sum(len(pa.island_overlaps) for pa in after.primitives),
        "density_px_per_m": round(_median_density(after), 2),
    }
    result.scale = fit_scale
    result.density_achieved = _median_density(after)
    result.changed = True
    result.reason = ("repacked islands and re-verified with the exact kernel"
                     if result.after["overlap_pairs"] == 0
                     else "repacked islands, but the re-check still reports overlaps")
    result.remaining.extend(f"{f.code}: {f.message}" for f in after.errors)

    if in_place:
        temp = path.with_suffix(path.suffix + ".tmp")
        result.bytes_written = glb.write_glb(temp, check)
        temp.replace(path)
    else:
        result.bytes_written = glb.write_glb(target, check)
    return result


def _median_density(audit: audit_mod.Audit) -> float:
    values = sorted(d for pa in audit.primitives for d in pa.densities.values() if d > 0)
    if not values:
        return 0.0
    return values[len(values) // 2]
