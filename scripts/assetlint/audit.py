"""Run every check a standard asks for and collect the findings.

A finding is a fact with a location and a number, not an opinion: `uv_overlap`
names the island pair and the area in texels, `texel_density` names the island
and the density it has, `padding` names the pair and the gap in texels. The
report is the input to `fix`, to the JSON reporter and to whatever a human reads,
so nothing here is prose that a later stage would have to parse back.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from . import density as density_mod
from . import islands as islands_mod, mesh, mirrors, overlap, padding
from .glb import Gltf, parse
from .standard import Standard


class Finding:
    def __init__(self, code: str, severity: str, message: str, where: str = "",
                 data: dict | None = None):
        self.code = code
        self.severity = severity
        self.message = message
        self.where = where
        self.data = data or {}

    def to_dict(self) -> dict:
        out = {"code": self.code, "severity": self.severity, "message": self.message}
        if self.where:
            out["where"] = self.where
        if self.data:
            out["data"] = self.data
        return out

    def __repr__(self) -> str:
        return f"[{self.severity}] {self.code} {self.where}: {self.message}"


class PrimitiveAudit:
    def __init__(self, primitive):
        self.primitive = primitive
        self.islands = []
        self.overlaps: dict[tuple[int, int], float] = {}
        self.island_overlaps: dict[tuple[int, int], dict] = {}
        self.degenerate: list[dict] = []
        self.t_junctions: list[dict] = []
        self.densities: dict[int, float] = {}
        self.distortions: dict[int, float] = {}
        self.mirrored: list[dict] = []
        self.tight: list[dict] = []
        self.border: list[dict] = []
        self.findings: list[Finding] = []
        self.seconds = 0.0

    @property
    def label(self) -> str:
        return self.primitive.label

    @property
    def triangle_count(self) -> int:
        return len(self.primitive.triangles)


class Audit:
    def __init__(self, path: Path, standard: Standard):
        self.path = Path(path)
        self.standard = standard
        self.primitives: list[PrimitiveAudit] = []
        self.findings: list[Finding] = []
        self.skipped: list[tuple[str, str]] = []
        self.seconds = 0.0
        self.counts: dict = {}

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {
            "file": str(self.path),
            "standard": self.standard.describe(),
            "counts": self.counts,
            "seconds": round(self.seconds, 3),
            "ok": self.ok,
            "findings": [f.to_dict() for f in self.findings],
            "skipped": [{"primitive": p, "reason": r} for p, r in self.skipped],
            "primitives": [{
                "name": pa.label,
                "triangles": pa.triangle_count,
                "islands": len(pa.islands),
                "uv_overlap_pairs": len(pa.island_overlaps),
                "degenerate_triangles": len(pa.degenerate),
                "t_junctions": len(pa.t_junctions),
                "densities_px_per_m": [round(pa.densities[i], 2) for i in sorted(pa.densities)][:64],
            } for pa in self.primitives],
        }


def _area_in_texels(area_uv: float, texture_size: int) -> float:
    return area_uv * texture_size * texture_size


def _format_texel_area(area: float) -> str:
    if 0.0 < abs(area) < 0.001:
        return f"{area:.3e}"
    return f"{area:.3f}"


def audit_document(doc: Gltf, standard: Standard, path: str | Path = "<memory>",
                   include_t_junctions: bool = True) -> Audit:
    started = time.perf_counter()
    audit = Audit(Path(path), standard)
    scene = mesh.load(doc)
    audit.skipped = list(scene.skipped)
    for label, reason in scene.skipped:
        audit.findings.append(Finding("primitive_skipped", "error", reason, label))
    if not scene.primitives:
        if audit.skipped:
            audit.findings.append(Finding(
                "nothing_audited", "error",
                f"every primitive was skipped ({len(audit.skipped)}); the reasons are listed below, "
                f"and none of them is a clean bill of health"))
        else:
            audit.findings.append(Finding(
                "nothing_audited", "error",
                "the file has no mesh primitive at all — there is no UV layout to check"))

    total_triangles = 0
    total_islands = 0
    for primitive in scene.primitives:
        pa = PrimitiveAudit(primitive)
        prim_started = time.perf_counter()
        total_triangles += len(primitive.triangles)

        # Non-finite coordinates cannot enter Fraction or grid cell arithmetic.
        # Report the primitive and skip its layout checks rather than crashing
        # after emitting a finding that makes the result look complete.
        bad_uvs = mesh.non_finite_uvs(primitive)
        bad_positions = [i for i, p in enumerate(primitive.positions)
                         if not all(math.isfinite(v) for v in p)]
        if bad_uvs or bad_positions:
            if bad_uvs:
                pa.findings.append(Finding(
                    "non_finite_uv", "error",
                    f"{len(bad_uvs)} UV value(s) are NaN or infinite; layout checks were skipped",
                    primitive.label, {"count": len(bad_uvs), "vertices": bad_uvs[:10]}))
            if bad_positions:
                pa.findings.append(Finding(
                    "non_finite_position", "error",
                    f"{len(bad_positions)} POSITION value(s) are NaN or infinite; layout checks were skipped",
                    primitive.label, {"count": len(bad_positions), "vertices": bad_positions[:10]}))
            audit.skipped.append((primitive.label, "non-finite geometry"))
            pa.seconds = time.perf_counter() - prim_started
            audit.primitives.append(pa)
            audit.findings.extend(pa.findings)
            continue

        # -- degenerate triangles and topology -----------------------------
        pa.degenerate = mesh.degenerate_triangles(primitive)
        if pa.degenerate:
            sample = pa.degenerate[:5]
            pa.findings.append(Finding(
                "degenerate_triangle", "error",
                f"{len(pa.degenerate)} triangle(s) have no area or a repeated index; "
                f"they cover no texels and cannot be repaired by repacking",
                primitive.label,
                {"count": len(pa.degenerate),
                 "sample": [{"triangle": d["triangle"], "vertices": d["vertices"],
                             "reasons": d["reasons"]} for d in sample]}))

        if include_t_junctions:
            pa.t_junctions = mesh.t_junctions(primitive)
            if pa.t_junctions:
                pa.findings.append(Finding(
                    "t_junction", "error",
                    f"{len(pa.t_junctions)} vertex/edge pair(s) where a vertex sits inside another "
                    f"triangle's edge — a crack in the mesh that no UV repair closes",
                    primitive.label,
                    {"count": len(pa.t_junctions),
                     "sample": [{"edge": t["edge"], "vertex": t["vertex"]}
                                for t in pa.t_junctions[:5]]}))

        outside = mesh.out_of_range_uvs(primitive)
        if outside:
            pa.findings.append(Finding(
                "uv_outside_tile", "warning",
                f"{outside} vertex/vertices lie outside the 0..1 tile — legal only with a "
                f"wrapping sampler that the standard does not assume",
                primitive.label, {"count": outside}))

        # -- islands, overlaps ---------------------------------------------
        pa.islands = islands_mod.extract(primitive)
        total_islands += len(pa.islands)
        triangles = overlap.triangles_of(primitive)
        pa.overlaps = overlap.find_overlaps(triangles)
        pa.island_overlaps = overlap.pair_islands(pa.overlaps, pa.islands, {})
        if pa.island_overlaps:
            worst = max(pa.island_overlaps.values(), key=lambda r: r["area"])
            pa.findings.append(Finding(
                "uv_overlap", "error",
                f"{len(pa.island_overlaps)} island pair(s) share UV area; worst pair "
                f"{worst['islands'][0]}/{worst['islands'][1]} overlaps by "
                f"{_format_texel_area(_area_in_texels(worst['area'], standard.texture_size))} texel²",
                primitive.label,
                {"pairs": [{"islands": list(r["islands"]), "triangles": r["triangles"],
                            "area_texels2": _area_in_texels(r["area"], standard.texture_size)}
                           for r in sorted(pa.island_overlaps.values(),
                                           key=lambda r: -r["area"])[:16]],
                 "count": len(pa.island_overlaps)}))

        # -- density --------------------------------------------------------
        for island in pa.islands:
            d = density_mod.island_density(island, standard.texture_size)
            pa.densities[island.index] = d
            pa.distortions[island.index] = density_mod.island_distortion(
                primitive, island, standard.texture_size)
        off_budget = [(i, d) for i, d in pa.densities.items()
                      if d > 0 and standard.budget_px_per_m > 0
                      and abs(d / standard.budget_px_per_m - 1.0) > standard.density_tolerance]
        if off_budget:
            off_budget.sort(key=lambda row: abs(row[1] / standard.budget_px_per_m - 1.0), reverse=True)
            pa.findings.append(Finding(
                "texel_density", "error",
                f"{len(off_budget)} island(s) miss the {standard.budget_px_per_m:g} px/m budget by "
                f"more than {standard.density_tolerance:.0%}; worst is island {off_budget[0][0]} "
                f"at {off_budget[0][1]:.1f} px/m",
                primitive.label,
                {"count": len(off_budget),
                 "sample": [{"island": i, "density": round(d, 3)} for i, d in off_budget[:16]]}))
        distorted = [(i, r) for i, r in pa.distortions.items()
                     if r > standard.max_island_distortion * 1.0000001]
        if distorted:
            distorted.sort(key=lambda row: -row[1])
            pa.findings.append(Finding(
                "island_distortion", "error",
                f"{len(distorted)} island(s) stretch texels by more than "
                f"{standard.max_island_distortion:g}x; worst is island {distorted[0][0]} at "
                f"{distorted[0][1]:.2f}x",
                primitive.label,
                {"count": len(distorted),
                 "sample": [{"island": i, "ratio": round(r, 3)} for i, r in distorted[:16]]}))

        # -- mirrored UVs ---------------------------------------------------
        pa.mirrored = mirrors.mirrored_islands(pa.islands)
        if pa.mirrored and not standard.allow_mirrored_uv:
            pa.findings.append(Finding(
                "mirrored_uv", "error",
                f"{len(pa.mirrored)} island(s) wind opposite the mesh — the texture reads "
                f"back-to-front, and normal maps resolve to the wrong hemisphere",
                primitive.label, {"count": len(pa.mirrored), "islands": pa.mirrored[:16]}))
        elif pa.mirrored:
            pa.findings.append(Finding(
                "mirrored_uv", "warning",
                f"{len(pa.mirrored)} island(s) are mirrored; the standard allows this, so it is "
                f"reported and not counted as a failure",
                primitive.label, {"count": len(pa.mirrored), "islands": pa.mirrored[:16]}))

        # -- padding and border ---------------------------------------------
        required_px = padding.required_padding_px(standard.min_padding_px, standard.bleed_mip_limit)
        pa.tight = padding.tight_pairs(pa.islands, primitive.uvs, standard.texture_size, required_px)
        if pa.tight.count:
            worst = pa.tight.worst
            at_least = "at least " if pa.tight.truncated else ""
            pa.findings.append(Finding(
                "padding", "error",
                f"{at_least}{pa.tight.count} island pair(s) are closer than the {required_px:g} px "
                f"the mip chain needs (bleed through mip {standard.bleed_mip_limit}); tightest gap "
                f"{worst['gap_px']:.2f} px",
                primitive.label,
                {"count": pa.tight.count, "truncated": pa.tight.truncated,
                 "required_px": required_px,
                 "sample": [{"islands": list(r["islands"]), "gap_px": round(r["gap_px"], 3)}
                            for r in pa.tight]}))
        elif pa.tight.truncated:
            pa.findings.append(Finding(
                "padding_incomplete", "error",
                f"the padding scan stopped after {pa.tight.scanned} candidate pairs before proving "
                "the atlas clean; no padding verdict is available for the unvisited pairs",
                primitive.label, {"scanned": pa.tight.scanned, "truncated": True}))
        pa.border = padding.border_violations(pa.islands, standard.texture_size, standard.border_px)
        if pa.border:
            worst = min(pa.border, key=lambda r: r["gap_px"])
            pa.findings.append(Finding(
                "border_bleed", "error",
                f"{len(pa.border)} island(s) sit closer than {standard.border_px:g} px to the tile "
                f"edge; tightest is {worst['gap_px']:.2f} px",
                primitive.label,
                {"count": len(pa.border),
                 "sample": [{"island": r["island"], "gap_px": round(r["gap_px"], 3)}
                            for r in sorted(pa.border, key=lambda r: r["gap_px"])[:16]]}))

        pa.seconds = time.perf_counter() - prim_started
        audit.primitives.append(pa)
        audit.findings.extend(pa.findings)

    audit.counts = {
        "primitives": len(audit.primitives),
        "triangles": total_triangles,
        "islands": total_islands,
        "vertices": sum(len(p.primitive.positions) for p in audit.primitives),
        "texture_size": standard.texture_size,
        "budget_px_per_m": standard.budget_px_per_m,
    }
    audit.seconds = time.perf_counter() - started
    return audit


def audit_file(path: str | Path, standard: Standard, include_t_junctions: bool = True) -> Audit:
    doc = parse(path)
    return audit_document(doc, standard, path, include_t_junctions=include_t_junctions)
