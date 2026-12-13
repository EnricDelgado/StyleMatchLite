#!/usr/bin/env bash
# Installs the StyleMatch Lite test environment: .venv (created or reused), app + test dependencies,
# and Playwright's Chromium (reused from the cache when it's already there).
#
#   scripts/setup_tests.sh            install / update
#   scripts/setup_tests.sh --check    install, then run the default suite once (unit + integration + ui)
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  echo "Creating .venv with $($PY --version)…"
  "$PY" -m venv .venv
else
  echo "Reusing .venv ($(.venv/bin/python --version))"
fi

.venv/bin/python -m pip install -q --disable-pip-version-check --upgrade pip
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements-dev.txt
echo "Python packages installed:"
.venv/bin/python -m pip list --disable-pip-version-check 2>/dev/null | grep -iE "^(pytest|pytest-cov|pytest-timeout|pytest-playwright|playwright|anthropic|pillow) " || true

# Chromium for the UI tests. `playwright install` is a no-op when the matching build is cached.
echo "Checking Playwright's Chromium…"
.venv/bin/python -m playwright install chromium

if command -v "${BLENDER_BIN:-/Applications/Blender.app/Contents/MacOS/Blender}" >/dev/null 2>&1; then
  echo "Blender found: the 'blender' tests can run with  .venv/bin/python -m pytest --blender -m blender"
else
  echo "Blender not found: the 'blender' tests will be skipped (set BLENDER_BIN to point at it)."
fi

if [ "${1:-}" = "--check" ]; then
  .venv/bin/python -m pytest
fi
echo "Done. Run the tests with:  .venv/bin/python -m pytest"
