#!/usr/bin/env bash
# sandbox_status.sh: show the state of the local multi-sync Canton sandbox
# (BUILD_SPEC a.2, `make sandbox-status`).
#
# For each participant's JSON Ledger API (ports 7575 sandbox, 7864 pebblebox,
# 8864 sidebox) it prints:
#   - GET /livez                              liveness
#   - GET /v2/version                         Canton/SDK version
#   - GET /v2/state/connected-synchronizers   which synchronizers the node
#                                             is connected to (sidebox is on
#                                             synchronizer-2 only)
#   - GET /v2/packages                        how many packages are uploaded,
#                                             and whether each package of
#                                             build/dars/manifest.json is there
# plus what build/sandbox/ records (pid started by this project, or reused).
#
# Only localhost is contacted. Exit status is 0, or 3 with --check when the
# sandbox JSON API on :7575 is down (for use in other scripts).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "${PY:-}" ]; then
  if [ -x /opt/anaconda3/bin/python3 ]; then PY=/opt/anaconda3/bin/python3; else PY="$(command -v python3 || true)"; fi
fi
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

if [ -z "$PY" ]; then
  # Minimal fallback without Python: raw responses.
  for p in 7575 7864 8864; do
    echo "== :$p"
    curl -s -m 3 "http://localhost:$p/v2/version" || echo "(down)"
    echo
    curl -s -m 3 "http://localhost:$p/v2/state/connected-synchronizers" || true
    echo
  done
  exit 0
fi

"$PY" - "$ROOT" "$CHECK" <<'PYEOF'
"""Pretty-print the sandbox state. Standard library only."""
import json
import os
import sys
import urllib.request

root, check = sys.argv[1], sys.argv[2] == "1"
host = os.environ.get("SANDBOX_HOST", "localhost")
nodes = [("sandbox", 7575), ("pebblebox", 7864), ("sidebox", 8864)]


def get(port, path, timeout=3):
    """GET http://host:port/path -> (status, parsed JSON or text) or (None, error)."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=timeout) as r:
            body = r.read().decode()
            try:
                return r.status, json.loads(body)
            except ValueError:
                return r.status, body
    except Exception as e:  # connection refused, timeout, HTTP error
        return None, type(e).__name__


manifest = {}
mf = os.path.join(root, "build", "dars", "manifest.json")
if os.path.exists(mf):
    with open(mf) as fh:
        manifest = json.load(fh)

up_main = False
for name, port in nodes:
    status, _ = get(port, "/livez", timeout=2)
    print(f"== {name} :{port}  livez={'200' if status == 200 else 'down'}")
    if status != 200:
        continue
    if port == 7575:
        up_main = True
    _, ver = get(port, "/v2/version")
    if isinstance(ver, dict):
        static = ver.get("features", {}).get("experimental", {}).get("staticTime", {}).get("supported")
        print(f"   version {ver.get('version')}  (static time over JSON API: {static})")
    _, cs = get(port, "/v2/state/connected-synchronizers")
    syncs = cs.get("connectedSynchronizers", []) if isinstance(cs, dict) else []
    for s in syncs:
        sid = s.get("synchronizerId", "")
        alias = s.get("synchronizerAlias", "?")
        print(f"   synchronizer {alias:<16} {sid[:24]}...{sid[-6:]}")
    if not syncs:
        print("   synchronizers: none reported")
    _, pk = get(port, "/v2/packages")
    ids = set(pk.get("packageIds", [])) if isinstance(pk, dict) else set()
    print(f"   packages uploaded: {len(ids)}")
    for pname, info in sorted(manifest.items()):
        mark = "present" if info.get("packageId") in ids else "not uploaded"
        print(f"     {pname:<26} {info.get('packageId', '')[:12]}...  {mark}")

state = os.path.join(root, "build", "sandbox")
print("== project state (build/sandbox/)")
pid_file = os.path.join(state, "pid")
if os.path.exists(pid_file):
    with open(pid_file) as fh:
        pid = fh.read().strip()
    try:
        os.kill(int(pid), 0)  # signal 0: existence check only
        alive = True
    except (ValueError, OSError):
        alive = False
    print(f"   pid {pid}: {'running (started by this project)' if alive else 'not running (stale pid file)'}")
else:
    print("   no pid file: this project has not started a sandbox (or it was stopped)")
reused = os.path.join(state, "reused.json")
if os.path.exists(reused):
    with open(reused) as fh:
        r = json.load(fh)
    print(f"   reused at {r.get('detectedAt')}; ports.json {r.get('portsJson')}")
ports = os.path.join(state, "ports.json")
print(f"   ports.json: {'present' if os.path.exists(ports) else 'absent'}")
if not manifest:
    print("   build/dars/manifest.json: absent (run make build to compare uploaded packages)")
print(f"Tier B {'available' if up_main and manifest else 'not available'}: "
      f"needs :7575/livez ({'ok' if up_main else 'down'}) and build/dars/manifest.json "
      f"({'ok' if manifest else 'missing'}).")
sys.exit(3 if (check and not up_main) else 0)
PYEOF
