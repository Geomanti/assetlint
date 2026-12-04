#!/usr/bin/env python3
"""Command-line entry for the assetlint engine.

The engine is a package (`assetlint/`) because it has more than one module; a
package cannot be run by path (`python assetlint/__main__.py` breaks its relative
imports), so this shim is the entry point a pipeline and a person in a terminal
call:

    python scripts/assetlint_cli.py check model.glb --class prop
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from assetlint.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
