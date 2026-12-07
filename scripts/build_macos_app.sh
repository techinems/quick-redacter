#!/usr/bin/env bash
# Build "dist/Quick Redacter.app".  Needs network access only for the first
# `pip install`; the resulting app never uses the network.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/pyinstaller --noconfirm --clean --distpath dist --workpath build scripts/quick_redacter.spec
echo
echo "Built: $(pwd)/dist/Quick Redacter.app"
echo "Copy it to /Applications, or run: open 'dist/Quick Redacter.app'"
