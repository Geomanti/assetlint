"""Human and machine reports.

The text report is what a person reads at the end of `check`: counts first, then
errors, then warnings, then the metrics a reviewer will argue about. The JSON
report carries the same findings with their numbers, so a build can gate on
`ok` without parsing prose.
"""
from __future__ import annotations

import json

from . import repair as repair_mod


def format_text(audit, show_warnings: bool = True) -> str:
    std = audit.standard
    lines = []
    lines.append(f"{audit.path}")
    lines.append(f"  standard {std.id} v{std.version} · {std.texture_size}px · "
                 f"{std.budget_px_per_m:g} px/m · padding {std.padding_px:g}px")
    counts = audit.counts
    lines.append(f"  {counts.get('triangles', 0)} triangles · {counts.get('islands', 0)} islands · "
                 f"{counts.get('vertices', 0)} vertices · {audit.seconds:.2f}s")
    for label, reason in audit.skipped:
        lines.append(f"  SKIP  {label}: {reason}")
    errors = audit.errors
    warnings = audit.warnings
    for finding in errors:
        where = f"[{finding.where}] " if finding.where else ""
        lines.append(f"  ERROR {finding.code}  {where}{finding.message}")
    if show_warnings:
        for finding in warnings:
            where = f"[{finding.where}] " if finding.where else ""
            lines.append(f"  WARN  {finding.code}  {where}{finding.message}")
    densities = sorted(d for pa in audit.primitives for d in pa.densities.values() if d > 0)
    if densities:
        median = densities[len(densities) // 2]
        lines.append(f"  density  median {median:.1f} px/m · min {densities[0]:.1f} · "
                     f"max {densities[-1]:.1f}")
    worst_gap = None
    for pa in audit.primitives:
        for row in pa.tight:
            if worst_gap is None or row["gap_px"] < worst_gap:
                worst_gap = row["gap_px"]
    if worst_gap is not None:
        lines.append(f"  tightest island gap {worst_gap:.2f}px")
    lines.append(f"  result: {'FAIL' if errors else 'PASS'} "
                 f"({len(errors)} error(s), {len(warnings)} warning(s))")
    return "\n".join(lines)


def format_json(audit) -> str:
    return json.dumps(audit.to_dict(), indent=2, sort_keys=False)


def format_fix(result: repair_mod.RepairResult) -> str:
    lines = [f"{result.source}"]
    lines.append(f"  before: {result.before.get('triangles', 0)} triangles · "
                 f"{result.before.get('islands', 0)} islands · "
                 f"{result.before.get('overlap_pairs', 0)} overlapping island pair(s)")
    lines.append(f"  {result.reason}")
    if result.changed:
        lines.append(f"  repacked {result.primitives_repaired} primitive(s), "
                     f"{result.islands_moved} island(s), fit scale {result.scale:.4f}")
        lines.append(f"  after:  {result.after.get('overlap_pairs', 0)} overlapping island pair(s) · "
                     f"{result.after.get('density_px_per_m', 0):g} px/m · "
                     f"{result.after.get('errors', 0)} error(s)")
        lines.append(f"  wrote {result.output} ({result.bytes_written} bytes)")
    for note in result.remaining:
        lines.append(f"  LEFT  {note}")
    return "\n".join(lines)


def format_fix_json(result: repair_mod.RepairResult) -> str:
    return json.dumps(result.to_dict(), indent=2)
