#!/usr/bin/env bash
# Runs the test suite and keeps the evidence of the run, dated, in entregas/actividad2/evidencias/:
#   <date>_<label>_pytest.txt     full pytest output (-rA: every test with its outcome)
#   <date>_<label>_junit.xml      JUnit XML (for CI / reports)
#   <date>_<label>_cobertura.txt  coverage table (only with --cov in the arguments)
#   <date>_<label>_cobertura_html/  coverage as HTML (only with --cov)
# Paths are anonymised (home folder -> ~) so the evidence can be shared.
#
#   scripts/run_tests.sh <label> [pytest arguments...]
#   e.g.  scripts/run_tests.sh unit -m unit
#         scripts/run_tests.sh full --cov
#         scripts/run_tests.sh blender --blender -m blender
set -uo pipefail
cd "$(dirname "$0")/.."
label="${1:?usage: scripts/run_tests.sh <label> [pytest args...]}"; shift
out="entregas/actividad2/evidencias"
mkdir -p "$out"
stamp="$(date +%Y-%m-%d_%H%M)_${label}"

args=(-rA --junitxml="$out/${stamp}_junit.xml")
cov=0
for a in "$@"; do [ "$a" = "--cov" ] && cov=1; done
if [ $cov = 1 ]; then
  args+=(--cov-config=tests/.coveragerc --cov-report=term-missing --cov-report="html:$out/${stamp}_cobertura_html")
fi

.venv/bin/python -m pytest "${args[@]}" "$@" 2>&1 | tee "$out/${stamp}_pytest.txt"
status=${PIPESTATUS[0]}

if [ $cov = 1 ]; then
  sed -n '/coverage: platform/,/^TOTAL/p' "$out/${stamp}_pytest.txt" > "$out/${stamp}_cobertura.txt"
fi
# Anonymise: absolute home paths and the user name in pytest's temp folders.
user="$(id -un)"
find "$out" -name "${stamp}*" -type f \( -name "*.txt" -o -name "*.xml" -o -name "*.html" -o -name "*.json" \) \
  -exec sed -i '' -e "s#$HOME#~#g" -e "s#pytest-of-$user#pytest-of-user#g" -e "s#/private/var/folders/[^ '\"]*/T/#<tmp>/#g" {} +
echo "Evidence: $out/${stamp}_*  (pytest exit status $status)"
exit $status
