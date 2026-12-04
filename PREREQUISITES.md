# Prerequisites

`assetlint` has one required program and no Python packages.

## Python 3.11 or newer — required

`assetlint` reads TOML with `tomllib`, which entered the standard library in Python 3.11. The engine
has no third-party imports: no numpy, no glTF library, no CAD kernel.

- Check: `python -c "import sys, tomllib; print(sys.version)"`
- Linux: `sudo apt-get install -y python3.11` (or newer from your distribution)
- macOS: `brew install python@3.12`
- Windows: `winget install --id Python.Python.3.12 -e`
- Source: https://www.python.org/downloads/

## git — optional

Git is needed only to clone or update the repository. A downloaded source archive works without it.

- Check: `git --version`
- Source: https://git-scm.com/downloads

## A glTF viewer — optional

Checking overlap is arithmetic. A viewer can help a human inspect an asset, but it is not evidence
that an overlap is absent and no check requires one.
