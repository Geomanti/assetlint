# Installation

## Requirements

- Python 3.11 or newer
- No third-party Python packages
- No model key, account or network connection

`assetlint` is run directly from its repository path. There is no package build or install step.

```bash
git clone https://github.com/Geomanti/assetlint.git
cd assetlint
python -c "import sys, tomllib; print(sys.version)"
```

## Verify the installation

```bash
python scripts/assetlint_cli.py selftest
python -B -m unittest discover -s tests -v
```

`selftest` prints eight fixture verdicts and exits 0 when each matches its expected result. The test
suite runs the independent exact-overlap oracle, repair/idempotence checks and both performance
budgets.

## First commands

```bash
python scripts/assetlint_cli.py generate overlap --out overlap.glb
python scripts/assetlint_cli.py check overlap.glb --class prop
python scripts/assetlint_cli.py fix overlap.glb --out overlap.fixed.glb
python scripts/assetlint_cli.py check overlap.fixed.glb
```

The first `check` exits 1; the repaired `check` exits 0. See [`README.md`](README.md) for every
command and [`VERIFICATION.md`](VERIFICATION.md) for the evidence behind the release.

## Updating

```bash
git pull --ff-only
python -B -m unittest discover -s tests -v
```

## License

MIT. See [`LICENSE`](LICENSE).
