#!/usr/bin/env bash
# run_notebook.sh: execute the PoC notebook top to bottom (BUILD_SPEC a.1 and e,
# `make notebook`).
#
# The committed notebook keeps the outputs of a Tier A run. This script
# re-executes it in a fresh kernel ("Restart and Run All") and writes the
# result to build/petahour_labs_canton_poc.executed.ipynb, leaving the
# committed copy untouched. nbconvert exits non-zero if any cell raises, so a
# failed `check(...)` fails the target.
#
# Tiers:
#   A  offline: Python simulator + mock services + exact reference. Only
#      127.0.0.1 is contacted.
#   B  adds the live `dpm sandbox --multi-sync` ledger (make build sandbox-up).
# The notebook picks the tier with detect_tier(): PETAHOUR_TIER=A|B wins,
# otherwise B only if :7575/livez answers and build/dars/manifest.json exists.
#
# Usage:
#   bash scripts/run_notebook.sh            auto tier
#   bash scripts/run_notebook.sh --tier A   force a tier (sets PETAHOUR_TIER)
#   bash scripts/run_notebook.sh --inplace  Tier A run that rewrites the
#                                           committed notebook with fresh outputs
# Environment: PY (Python with nbconvert), NOTEBOOK_TIMEOUT (seconds per cell,
# default 1200), NOTEBOOK and NOTEBOOK_OUT_DIR (override paths, for testing).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "${PY:-}" ]; then
  if [ -x /opt/anaconda3/bin/python3 ]; then PY=/opt/anaconda3/bin/python3; else PY="$(command -v python3)"; fi
fi
NB="${NOTEBOOK:-$ROOT/notebooks/petahour_labs_canton_poc.ipynb}"
OUT_DIR="${NOTEBOOK_OUT_DIR:-$ROOT/build}"
TIMEOUT="${NOTEBOOK_TIMEOUT:-1200}"
INPLACE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --tier) shift; export PETAHOUR_TIER="${1:?--tier needs A or B}" ;;
    --tier=*) export PETAHOUR_TIER="${1#--tier=}" ;;
    --inplace) INPLACE=1; export PETAHOUR_TIER=A ;;
    -h|--help) sed -n '2,26p' "$0"; exit 0 ;;
    *) echo "run_notebook.sh: unknown argument $1" >&2; exit 2 ;;
  esac
  shift
done
case "${PETAHOUR_TIER:-}" in ""|A|B) ;; *) echo "PETAHOUR_TIER must be A or B" >&2; exit 2 ;; esac

[ -f "$NB" ] || { echo "run_notebook.sh: notebook not found: ${NB#$ROOT/}" >&2; exit 1; }
"$PY" -c "import nbconvert, nbclient, ipykernel" 2>/dev/null \
  || { echo "run_notebook.sh: $PY lacks nbconvert/nbclient/ipykernel (dev dependencies)." >&2; exit 1; }
mkdir -p "$OUT_DIR"

# The kernel starts in the notebook's folder. These variables let the
# notebook find the project without hidden state:
#   PETAHOUR_ROOT  project root (for build/dars, tests/vectors, docs)
#   PYTHONPATH     offchain/ so `import petahour_canton` works
#   MPLBACKEND     headless matplotlib (figures are still embedded as PNG)
export PETAHOUR_ROOT="$ROOT"
export PYTHONPATH="$ROOT/offchain${PYTHONPATH:+:$PYTHONPATH}"
export MPLBACKEND=Agg

cd "$ROOT"
start=$(date +%s)
if [ "$INPLACE" = 1 ]; then
  echo "== executing in place (Tier A): ${NB#$ROOT/}"
  "$PY" -m jupyter nbconvert --to notebook --execute --inplace \
    --ExecutePreprocessor.timeout="$TIMEOUT" --ExecutePreprocessor.kernel_name=python3 "$NB"
  out="$NB"
else
  name="$(basename "$NB" .ipynb).executed.ipynb"
  echo "== executing ${NB#$ROOT/} (tier: ${PETAHOUR_TIER:-auto}) -> ${OUT_DIR#$ROOT/}/$name"
  "$PY" -m jupyter nbconvert --to notebook --execute \
    --ExecutePreprocessor.timeout="$TIMEOUT" --ExecutePreprocessor.kernel_name=python3 \
    --output-dir "$OUT_DIR" --output "$name" "$NB"
  out="$OUT_DIR/$name"
fi
elapsed=$(( $(date +%s) - start ))

# One-line report: cell count, error outputs (should be 0) and elapsed time.
"$PY" - "$out" "$elapsed" <<'PYEOF'
import json, sys
nb = json.load(open(sys.argv[1]))
code = [c for c in nb["cells"] if c["cell_type"] == "code"]
errors = sum(1 for c in code for o in c.get("outputs", []) if o.get("output_type") == "error")
secs = int(sys.argv[2])
print(f"== done in {secs // 60} min {secs % 60} s: {len(code)} code cells, {errors} error outputs")
if secs > 600:
    print("   note: BUILD_SPEC asks for a Tier A run under 10 minutes on the reference Mac")
sys.exit(1 if errors else 0)
PYEOF
