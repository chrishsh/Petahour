#!/usr/bin/env bash
# build_local.sh: build every Daml package outside Google Drive, then bring the
# DARs back into the project (BUILD_SPEC a.1, `make build`).
#
# Why a copy? Each Daml package keeps a build cache in `.daml/` (thousands of
# small files rewritten on every compile). Google Drive's file provider breaks
# that cache, so this script:
#   1. rsyncs daml/ to $LOCAL_BUILD (default ~/.cache/petahour-labs-canton/daml),
#      excluding `.daml/` so the cache of the local copy survives between runs;
#   2. runs `dpm build --all` there. daml/multi-package.yaml lists the five
#      packages and dpm builds them in dependency order:
#      iface -> core-stub -> mockcash -> labs -> test;
#   3. copies each package's DAR (`<pkg>/.daml/dist/<name>-<version>.dar`) to
#      build/dars/;
#   4. writes build/dars/manifest.json:
#        {"<package-name>": {"file": ..., "packageId": ..., "version": ...}}
#      using `dpm damlc inspect-dar --json`.
#
# A DAR (Daml ARchive) is a zip of compiled Daml-LF packages: the main package
# plus every dependency. The package id is a hash of the compiled main package.
# Ledger API commands may name templates by package *name*
# (`#petahour-labs-core:Labs.Pool.Ledger:PoolLedger`); the manifest records
# which exact package id a build produced, so tools can check that a
# participant has vetted this build.
#
# Environment (all optional; the Makefile exports them):
#   DPM          path to dpm         (default ~/.dpm/bin/dpm)
#   LOCAL_BUILD  local build copy    (default ~/.cache/petahour-labs-canton/daml)
#   PY           Python 3 for the manifest step
#
# Usage: bash scripts/build_local.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DPM="${DPM:-$HOME/.dpm/bin/dpm}"
LOCAL_BUILD="${LOCAL_BUILD:-$HOME/.cache/petahour-labs-canton/daml}"
if [ -z "${PY:-}" ]; then
  if [ -x /opt/anaconda3/bin/python3 ]; then PY=/opt/anaconda3/bin/python3; else PY="$(command -v python3)"; fi
fi
SRC="$ROOT/daml"
DARS="$ROOT/build/dars"

die() { echo "build_local.sh: $*" >&2; exit 1; }

# ---- preconditions --------------------------------------------------------
[ -d "$SRC" ] || die "no daml/ folder in the project yet (owned by the Daml workstream)."
[ -f "$SRC/multi-package.yaml" ] || die "daml/multi-package.yaml is missing."
[ -x "$DPM" ] || die "dpm not found at $DPM. Install dpm (see docs/11_install_guide.md) or pass DPM=/path/to/dpm."
command -v rsync >/dev/null || die "rsync is required."
command -v "$PY" >/dev/null || die "Python 3 not found (PY=$PY)."
case "$LOCAL_BUILD" in
  ""|/|"$HOME"|"$HOME/") die "refusing LOCAL_BUILD='$LOCAL_BUILD'." ;;
  "$ROOT"|"$ROOT"/*) die "LOCAL_BUILD must be outside the project (and outside Google Drive)." ;;
  *CloudStorage*) echo "warning: LOCAL_BUILD looks like a cloud-synced folder; Daml caches may break there." >&2 ;;
esac

# dpm's sub-commands (damlc, the script runner) are located via PATH.
export PATH="$(dirname "$DPM"):$PATH"
mkdir -p "$LOCAL_BUILD" "$DARS"

# ---- 1. sync sources --------------------------------------------------------
# --delete keeps the copy identical to daml/ (renamed or removed modules
# disappear). Excluded paths are never deleted on the receiving side:
#   .daml/  the per-package build cache, which must survive between builds;
#   log/    Canton writes log/canton.log into its working directory, and a
#           sandbox started by `make sandbox-up` runs from LOCAL_BUILD/test;
#   canton-ports.json  the port file that sandbox writes there.
echo "== [1/4] rsync daml/ -> $LOCAL_BUILD"
rsync -a --delete --exclude '.daml/' --exclude 'log/' --exclude 'canton-ports.json' "$SRC/" "$LOCAL_BUILD/"

# ---- 2. build ---------------------------------------------------------------
# The build log is kept next to the DARs for evidence (warnings included).
echo "== [2/4] dpm build --all (in the local copy)"
start=$(date +%s)
set +e
( cd "$LOCAL_BUILD" && "$DPM" build --all ) 2>&1 | tee "$ROOT/build/daml-build.log"
rc=${PIPESTATUS[0]}
set -e
# The project folder may be cloud-synced: keep local paths out of the log (project -> <project root>, home -> ~).
R="$ROOT" H="$HOME" perl -pi -e 's/\Q$ENV{R}\E/<project root>/g; s/\Q$ENV{H}\E/~/g' "$ROOT/build/daml-build.log" || true
[ "$rc" -eq 0 ] || die "dpm build --all failed (exit $rc); see build/daml-build.log."
echo "   built in $(( $(date +%s) - start )) s"

# ---- 3 + 4. copy DARs and write the manifest ----------------------------------
# Only the DAR named by each package's daml.yaml (name + version) is copied, so
# stale DARs of older versions left in a `.daml/dist/` cache are ignored.
echo "== [3/4] copy DARs -> build/dars/   [4/4] manifest.json"
"$PY" - "$LOCAL_BUILD" "$DARS" "$DPM" <<'PYEOF'
"""Copy the DAR of every package listed in multi-package.yaml and write
build/dars/manifest.json from `dpm damlc inspect-dar --json`."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

local, dars, dpm = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]

def yaml_scalar(text, key):
    """Read a top-level `key: value` line (daml.yaml is flat enough)."""
    m = re.search(rf"^{key}:\s*([^\s#]+)", text, re.M)
    return m.group(1).strip("'\"") if m else None

# multi-package.yaml:  packages: [- ./iface, - ./core-stub, ...]
mp = (local / "multi-package.yaml").read_text()
block = mp.split("packages:", 1)[1] if "packages:" in mp else ""
pkg_dirs = []
for line in block.splitlines()[1:] if block else []:
    m = re.match(r"^\s*-\s*(\S+)", line)
    if m:
        pkg_dirs.append(m.group(1))
    elif line.strip() and not line.startswith((" ", "\t", "-")):
        break  # next top-level key
inline = re.match(r"\s*\[(.*?)\]", block)
if inline:
    pkg_dirs = [p.strip() for p in inline.group(1).split(",") if p.strip()]

# Remove the previous build's DARs so build/dars/ holds exactly this build.
for old in list(dars.glob("*.dar")) + [dars / "manifest.json"]:
    old.unlink(missing_ok=True)

manifest, problems = {}, []
for rel in pkg_dirs:
    pdir = (local / rel).resolve()
    yml = pdir / "daml.yaml"
    if not yml.exists():
        problems.append(f"{rel}: no daml.yaml")
        continue
    text = yml.read_text()
    name, version = yaml_scalar(text, "name"), yaml_scalar(text, "version")
    dar = pdir / ".daml" / "dist" / f"{name}-{version}.dar"
    if not dar.exists():
        problems.append(f"{rel}: expected {dar.name} was not produced")
        continue
    shutil.copy2(dar, dars / dar.name)
    out = subprocess.run([dpm, "damlc", "inspect-dar", "--json", str(dar)],
                         capture_output=True, text=True, timeout=600)
    if out.returncode != 0:
        problems.append(f"{rel}: inspect-dar failed: {out.stderr.strip()[:300]}")
        continue
    info = json.loads(out.stdout)
    pid = info["main_package_id"]
    main = info.get("packages", {}).get(pid, {})
    manifest[main.get("name", name)] = {
        "file": dar.name,
        "packageId": pid,
        "version": main.get("version", version),
    }

(dars / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
width = max((len(k) for k in manifest), default=10)
for k, v in sorted(manifest.items()):
    print(f"   {k.ljust(width)}  {v['packageId'][:16]}...  {v['file']}")
print(f"   {len(manifest)} package(s) -> build/dars/manifest.json")
if len(manifest) != 5:
    print(f"   note: BUILD_SPEC expects 5 packages (iface, core-stub, mockcash, labs, test); found {len(manifest)}.")
if problems:
    print("problems:\n  " + "\n  ".join(problems), file=sys.stderr)
    sys.exit(1)
PYEOF
echo "== done: DARs in build/dars/, build log in build/daml-build.log"
