"""One versioned TOML standard per object class.

The standard is the contract: it says what texture size the asset is authored
for, how dense it has to be, how much padding the mip chain needs, and whether
mirrored UVs are allowed. Numbers in it are decisions, not defaults inherited
from a tool — a character and a crate do not deserve the same texel budget, and
the file is where that difference is written down and reviewed.

`schema = 1` is this file's own version. A standard written for a newer schema
is rejected rather than half-read: a field this reader does not know is a check
that silently does not run.
"""
from __future__ import annotations

import math
import tomllib
from pathlib import Path

SCHEMA = 1
DEFAULT_DIR = Path(__file__).resolve().parent.parent.parent / "standards"


class StandardError(ValueError):
    pass


class Standard:
    def __init__(self, data: dict, path: Path | None = None):
        self.data = data
        self.path = path
        texture = data.get("texture") or {}
        density = data.get("texel_density") or {}
        repair = data.get("repair") or {}
        self.id = str(data.get("id") or "")
        self.version = int(data.get("version") or 0)
        self.title = str(data.get("title") or self.id)
        self.texture_size = int(texture.get("size") or 0)
        self.mip_levels = int(texture.get("mip_levels") or 1)
        self.min_padding_px = float(texture.get("min_padding_px") or 0.0)
        self.bleed_mip_limit = int(texture.get("bleed_mip_limit") or 0)
        self.border_px = float(texture.get("border_px") or 0.0)
        self.allow_mirrored_uv = bool(texture.get("allow_mirrored_uv", False))
        self.budget_px_per_m = float(density.get("budget_px_per_m") or 0.0)
        self.density_tolerance = float(density["tolerance"]) if "tolerance" in density else 0.05
        self.max_island_distortion = float(density.get("max_island_distortion") or 1.0)
        self.repair_enabled = bool(repair.get("enabled", True))
        self.repair_padding_px = (float(repair["padding_px"]) if "padding_px" in repair
                                  else self.padding_px)

    @property
    def padding_px(self) -> float:
        return max(self.min_padding_px, float(2 ** max(0, self.bleed_mip_limit)))

    def describe(self) -> dict:
        return {
            "id": self.id, "version": self.version, "title": self.title,
            "texture_size": self.texture_size, "budget_px_per_m": self.budget_px_per_m,
            "tolerance": self.density_tolerance, "padding_px": self.padding_px,
            "allow_mirrored_uv": self.allow_mirrored_uv,
            "max_island_distortion": self.max_island_distortion,
        }


def validate(data: dict) -> list[str]:
    problems = []
    schema = data.get("schema")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != SCHEMA:
        problems.append(f"schema must be {SCHEMA}, file says {schema!r}")
    if not isinstance(data.get("id"), str) or not data.get("id"):
        problems.append("id must be a non-empty string")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        problems.append("version must be a positive integer")
    texture = data.get("texture") or {}
    density = data.get("texel_density") or {}
    repair = data.get("repair") or {}
    if not all(isinstance(section, dict) for section in (texture, density, repair)):
        problems.append("texture, texel_density and repair must be TOML tables")
        return problems

    integers = {
        "texture.size": texture.get("size", 0),
        "texture.mip_levels": texture.get("mip_levels", 0),
        "texture.bleed_mip_limit": texture.get("bleed_mip_limit", 0),
    }
    numbers = {
        "texture.min_padding_px": texture.get("min_padding_px", 0.0),
        "texture.border_px": texture.get("border_px", 0.0),
        "texel_density.budget_px_per_m": density.get("budget_px_per_m", 0.0),
        "texel_density.tolerance": density.get("tolerance", 0.05),
        "texel_density.max_island_distortion": density.get("max_island_distortion", 1.0),
        "repair.padding_px": repair.get("padding_px", 0.0),
    }
    for name, value in integers.items():
        if isinstance(value, bool) or not isinstance(value, int):
            problems.append(f"{name} must be an integer")
    for name, value in numbers.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            problems.append(f"{name} must be a finite number")
    for name, value in (("texture.allow_mirrored_uv", texture.get("allow_mirrored_uv")),
                        ("repair.enabled", repair.get("enabled"))):
        if not isinstance(value, bool):
            problems.append(f"{name} must be a TOML boolean")
    if problems:
        return problems

    size = integers["texture.size"]
    if size <= 0 or (size & (size - 1)):
        problems.append("texture.size must be a positive power of two")
    elif not (64 <= size <= 8192):
        problems.append(f"texture.size {size} is outside 64..8192")
    if integers["texture.mip_levels"] < 1:
        problems.append("texture.mip_levels must be >= 1")
    if numbers["texture.min_padding_px"] < 0:
        problems.append("texture.min_padding_px must be >= 0")
    if not (0 <= integers["texture.bleed_mip_limit"] <= 8):
        problems.append("texture.bleed_mip_limit must be 0..8")
    if numbers["texture.border_px"] < 0:
        problems.append("texture.border_px must be >= 0")
    if numbers["texel_density.budget_px_per_m"] <= 0:
        problems.append("texel_density.budget_px_per_m must be > 0")
    tolerance = numbers["texel_density.tolerance"]
    if not (0.0 <= tolerance <= 1.0):
        problems.append("texel_density.tolerance must be 0..1")
    if numbers["texel_density.max_island_distortion"] < 1.0:
        problems.append("texel_density.max_island_distortion must be >= 1")
    repair_padding = (numbers["repair.padding_px"] if "padding_px" in repair
                      else max(numbers["texture.min_padding_px"],
                               float(2 ** max(0, integers["texture.bleed_mip_limit"]))))
    if repair_padding < 0:
        problems.append("repair.padding_px must be >= 0")
    required_padding = max(numbers["texture.min_padding_px"],
                           float(2 ** max(0, integers["texture.bleed_mip_limit"])))
    if repair["enabled"] and repair_padding < required_padding:
        problems.append(
            f"repair.padding_px {repair_padding:g} is below the audited padding {required_padding:g}")
    return problems


def load(path: str | Path) -> Standard:
    path = Path(path)
    if not path.exists():
        raise StandardError(f"standard {path} does not exist")
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, OSError) as exc:
        raise StandardError(f"{path}: {exc}") from exc
    problems = validate(data)
    if problems:
        raise StandardError(f"{path}: " + "; ".join(problems))
    return Standard(data, path)


def available(directory: str | Path | None = None) -> dict[str, Path]:
    directory = Path(directory) if directory else DEFAULT_DIR
    if not directory.exists():
        return {}
    return {p.stem: p for p in sorted(directory.glob("*.toml"))}


def by_class(name: str, directory: str | Path | None = None) -> Standard:
    found = available(directory)
    if name not in found:
        raise StandardError(
            f"no standard for object class {name!r} (have: {', '.join(found) or 'none'})")
    return load(found[name])
