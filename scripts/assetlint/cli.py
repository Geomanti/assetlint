"""assetlint — exact UV analysis and repair for game-ready glTF/GLB assets.

The command is the contract other tools build on:

    assetlint check  <file.glb>  [--class prop|character|vehicle] [--standard FILE]
    assetlint fix    <file.glb>  [--out OUT.glb | --in-place]  [--class ...]
    assetlint report <file.glb>  --json
    assetlint standards
    assetlint generate <case> --out FILE
    assetlint selftest

Exit codes: 0 clean, 1 violations found (or repair left errors), 2 the file or
the standard could not be read. A checker that returns 0 on a broken asset is
worse than no checker, so the exit code is part of the interface.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import audit as audit_mod
from . import fixtures, glb, report, repair, standard as standard_mod

EXIT_OK = 0
EXIT_VIOLATIONS = 1
EXIT_ERROR = 2


def _load_standard(args) -> standard_mod.Standard:
    if getattr(args, "standard", None):
        return standard_mod.load(args.standard)
    return standard_mod.by_class(getattr(args, "object_class", None) or "prop")


def cmd_check(args) -> int:
    try:
        std = _load_standard(args)
    except standard_mod.StandardError as exc:
        print(f"assetlint: {exc}", file=sys.stderr)
        return EXIT_ERROR
    failed = False
    payloads = []
    for path in args.files:
        try:
            audit = audit_mod.audit_file(path, std, include_t_junctions=not args.no_tjunction)
        except (glb.GltfError, OSError) as exc:
            print(f"assetlint: {path}: {exc}", file=sys.stderr)
            return EXIT_ERROR
        failed = failed or not audit.ok
        if args.json:
            payloads.append(audit.to_dict())
        else:
            print(report.format_text(audit, show_warnings=not args.no_warnings))
            print()
    if args.json:
        print(json.dumps(payloads[0] if len(payloads) == 1 else payloads, indent=2))
    return EXIT_VIOLATIONS if failed else EXIT_OK


def cmd_fix(args) -> int:
    try:
        std = _load_standard(args)
    except standard_mod.StandardError as exc:
        print(f"assetlint: {exc}", file=sys.stderr)
        return EXIT_ERROR
    try:
        result = repair.fix_file(args.file, std, out_path=args.out, in_place=args.in_place)
    except (glb.GltfError, OSError) as exc:
        print(f"assetlint: {args.file}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.json:
        print(report.format_fix_json(result))
    else:
        print(report.format_fix(result))
    error_count = result.after.get("errors", result.before.get("errors", 0))
    return EXIT_VIOLATIONS if error_count else EXIT_OK


def cmd_report(args) -> int:
    try:
        std = _load_standard(args)
        audit = audit_mod.audit_file(args.file, std, include_t_junctions=not args.no_tjunction)
    except (standard_mod.StandardError, glb.GltfError, OSError) as exc:
        print(f"assetlint: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(report.format_json(audit))
    return EXIT_OK if audit.ok else EXIT_VIOLATIONS


def cmd_standards(args) -> int:
    available = standard_mod.available()
    if not available:
        print("assetlint: no standards directory next to the package", file=sys.stderr)
        return EXIT_ERROR
    rows = []
    for name, path in available.items():
        try:
            std = standard_mod.load(path)
        except standard_mod.StandardError as exc:
            print(f"assetlint: {exc}", file=sys.stderr)
            return EXIT_ERROR
        rows.append(std.describe())
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(f"{row['id']:<12} v{row['version']}  {row['texture_size']}px  "
                  f"{row['budget_px_per_m']:g} px/m ±{row['tolerance']:.0%}  "
                  f"padding {row['padding_px']:g}px  "
                  f"mirror {'allowed' if row['allow_mirrored_uv'] else 'forbidden'}")
    return EXIT_OK


def cmd_generate(args) -> int:
    try:
        path, size = fixtures.write(args.case, args.out, **args.kwargs)
    except KeyError as exc:
        print(f"assetlint: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"{path} ({size} bytes)")
    return EXIT_OK


def cmd_selftest(args) -> int:
    std = standard_mod.by_class("prop")
    failures = []
    for case, expect_clean in (("clean", True), ("shared-edge", True), ("touching", False),
                               ("overlap", False), ("sliver", False), ("degenerate", False),
                               ("t-junction", False), ("density", False)):
        payload = fixtures.generate(case)
        doc = glb.parse_bytes(payload)
        audit = audit_mod.audit_document(doc, std, f"<fixture:{case}>")
        ok = audit.ok == expect_clean
        print(f"  {case:<14} {'ok' if ok else 'WRONG'}  "
              f"{'clean' if audit.ok else str(len(audit.errors)) + ' error(s)'}")
        if not ok:
            failures.append(case)
    if failures:
        print(f"selftest: {len(failures)} case(s) disagreed with the expected verdict")
        return EXIT_VIOLATIONS
    print("selftest: fixtures behave as specified")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="assetlint", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--class", dest="object_class", default="prop",
                       choices=sorted(standard_mod.available()) or ["prop"],
                       help="object class whose standard to apply (default: prop)")
        p.add_argument("--standard", help="use this TOML standard instead of the class's")
        p.add_argument("--no-tjunction", action="store_true",
                       help="skip the T-junction scan (it is the only O(edge) pass)")

    check = sub.add_parser("check", help="audit one or more GLB files")
    check.add_argument("files", nargs="+")
    check.add_argument("--json", action="store_true")
    check.add_argument("--no-warnings", action="store_true")
    common(check)
    check.set_defaults(func=cmd_check)

    fix = sub.add_parser("fix", help="repack islands and write a repaired GLB")
    fix.add_argument("file")
    fix.add_argument("--out", help="output path (default: <name>.fixed.glb)")
    fix.add_argument("--in-place", action="store_true", help="replace the input file")
    fix.add_argument("--json", action="store_true")
    common(fix)
    fix.set_defaults(func=cmd_fix)

    rep = sub.add_parser("report", help="full JSON report for one file")
    rep.add_argument("file")
    rep.add_argument("--json", action="store_true", help="emit JSON (the report command's default)")
    common(rep)
    rep.set_defaults(func=cmd_report)

    std = sub.add_parser("standards", help="list the shipped standards")
    std.add_argument("--json", action="store_true")
    std.set_defaults(func=cmd_standards)

    gen = sub.add_parser("generate", help="write a deterministic fixture GLB")
    gen.add_argument("case")
    gen.add_argument("--out", required=True)
    gen.set_defaults(func=cmd_generate, kwargs={})

    self_test = sub.add_parser("selftest", help="check the fixtures against the expected verdicts")
    self_test.set_defaults(func=cmd_selftest)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "in_place", False) and getattr(args, "out", None):
        print("assetlint: --in-place and --out are mutually exclusive", file=sys.stderr)
        return EXIT_ERROR
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
