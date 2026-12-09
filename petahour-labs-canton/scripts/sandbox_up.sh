#!/usr/bin/env bash
# sandbox_up.sh: make sure a local multi-synchronizer Canton sandbox is running
# (BUILD_SPEC a.2, `make sandbox-up`). This is the Tier B "live" ledger.
#
# What `dpm sandbox --multi-sync` gives you (no Docker needed):
#   participant  JSON API  Ledger gRPC  Admin  connected synchronizers
#   sandbox      7575      6865         6866   synchronizer-1, synchronizer-2
#   pebblebox    7864      7865         7866   synchronizer-1, synchronizer-2
#   sidebox      8864      8865         8866   synchronizer-2 only
# A participant (validator node) hosts parties and stores their contracts. A
# synchronizer orders and delivers the encrypted messages of a transaction. In
# this PoC, synchronizer-2 stands in for the Global Synchronizer (USDCx lives
# there) and synchronizer-1 for a dedicated Labs synchronizer.
#
# Behaviour:
#   1. If http://localhost:7575/livez answers, print "reusing" and exit 0.
#      The running sandbox is left untouched, no pid file is written, and
#      build/sandbox/reused.json plus build/sandbox/ports.json describe it.
#   2. Otherwise start `dpm sandbox --multi-sync --json-api-port 7575
#      --canton-port-file ...` from LOCAL_BUILD/test with nohup. The log goes to
#      build/sandbox/sandbox.log and the pid to build/sandbox/pid.
#   3. Poll for up to 120 s for "Canton sandbox is ready." or /livez = 200.
#
# DARs are NOT passed with --dar: it cannot be combined with --multi-sync
# (upload fails with PACKAGE_SERVICE_CANNOT_AUTODETECT_SYNCHRONIZER). Upload
# them afterwards through the JSON API, once per synchronizer and participant:
#   POST /v2/dars?vetAllPackages=true&synchronizerId=<id>  (raw DAR bytes)
# The Python client (World.live / JsonLedgerClient) does this.
#
# Environment overrides (defaults in brackets):
#   DPM [~/.dpm/bin/dpm]  LOCAL_BUILD [~/.cache/petahour-labs-canton/daml]
#   SANDBOX_HOST [localhost]  SANDBOX_JSON_PORT [7575]  SANDBOX_WAIT_SECS [120]
#   SANDBOX_DRY_RUN=1  print the start command instead of running it
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DPM="${DPM:-$HOME/.dpm/bin/dpm}"
LOCAL_BUILD="${LOCAL_BUILD:-$HOME/.cache/petahour-labs-canton/daml}"
HOST="${SANDBOX_HOST:-localhost}"
JSON_PORT="${SANDBOX_JSON_PORT:-7575}"
WAIT_SECS="${SANDBOX_WAIT_SECS:-120}"
STATE="$ROOT/build/sandbox"
PID_FILE="$STATE/pid"
LOG="$STATE/sandbox.log"
READY_LINE="Canton sandbox is ready."

mkdir -p "$STATE"

livez() {  # livez PORT -> success when GET /livez returns 2xx
  curl -sf -m 2 -o /dev/null "http://$HOST:$1/livez"
}

pid_alive() {  # a pid file written by this script whose process still runs a sandbox
  [ -f "$PID_FILE" ] || return 1
  local p; p="$(tr -dc '0-9' < "$PID_FILE")"
  [ -n "$p" ] || return 1
  kill -0 "$p" 2>/dev/null || return 1
  # The recorded pid is the `dpm sandbox --multi-sync ...` process (its child is
  # the Canton JVM). Requiring both words guards against a recycled pid.
  case "$(ps -o command= -p "$p" 2>/dev/null)" in *sandbox*--multi-sync*) return 0 ;; *) return 1 ;; esac
}

# Copy the port file of the running Canton process if it can be found: lsof
# gives the pid listening on the JSON port, ps gives its --canton-port-file.
# Fall back to the documented default layout (jsonApi ports are checked live,
# the gRPC/admin ports are the dpm defaults).
record_reuse() {
  local listener="" args="" src=""
  if command -v lsof >/dev/null; then
    listener="$(lsof -nP -iTCP:"$JSON_PORT" -sTCP:LISTEN -t 2>/dev/null | head -1 || true)"
  fi
  if [ -n "$listener" ]; then
    args="$(ps -o command= -p "$listener" 2>/dev/null || true)"
    src="$(printf '%s\n' "$args" | sed -n 's/.*--canton-port-file \([^ ]*\).*/\1/p')"
  fi
  local how="reconstructed from the dpm multi-sync defaults"
  if [ -n "$src" ] && [ -r "$src" ] && [ "$src" != "$STATE/ports.json" ]; then
    cp "$src" "$STATE/ports.json"
    how="copied from the running sandbox's --canton-port-file"
  elif [ "$src" = "$STATE/ports.json" ]; then
    how="written by the sandbox this project started"
  else
    cat > "$STATE/ports.json" <<EOF
{
  "sandbox" : { "ledgerApi" : 6865, "adminApi" : 6866, "jsonApi" : 7575 },
  "pebblebox" : { "ledgerApi" : 7865, "adminApi" : 7866, "jsonApi" : 7864 },
  "sidebox" : { "ledgerApi" : 8865, "adminApi" : 8866, "jsonApi" : 8864 }
}
EOF
  fi
  local live=() p
  for p in 7575 7864 8864; do livez "$p" && live+=("$p"); done
  local started_by_project=false
  pid_alive && started_by_project=true
  cat > "$STATE/reused.json" <<EOF
{
  "reused": true,
  "detectedAt": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "jsonApiPortsLive": [$(IFS=,; echo "${live[*]:-}")],
  "startedByThisProject": $started_by_project,
  "portsJson": "$how"
}
EOF
  echo "   build/sandbox/ports.json: $how"
}

# ---- 1. reuse --------------------------------------------------------------
if livez "$JSON_PORT"; then
  if pid_alive; then
    echo "reusing: the sandbox started by this project (pid $(cat "$PID_FILE")) answers http://$HOST:$JSON_PORT/livez"
  else
    rm -f "$PID_FILE"   # a stale pid file must not point sandbox-down at a recycled pid
    echo "reusing: a Canton sandbox already answers http://$HOST:$JSON_PORT/livez (not started by this project; sandbox-down will leave it alone)"
  fi
  record_reuse
  exit 0
fi

# ---- 2. start ----------------------------------------------------------------
[ -x "$DPM" ] || { echo "sandbox_up.sh: dpm not found at $DPM (see docs/11_install_guide.md)" >&2; exit 1; }
command -v curl >/dev/null || { echo "sandbox_up.sh: curl is required" >&2; exit 1; }

if pid_alive; then
  # Started earlier but not answering yet: wait for it instead of starting a second one.
  echo "A sandbox started by this project (pid $(cat "$PID_FILE")) is still starting; waiting."
  pid="$(cat "$PID_FILE")"
else
  rm -f "$PID_FILE" "$STATE/reused.json"
  # Refuse to start when the participant ports are taken by something that is
  # not answering /livez (for example a sandbox that is half-way up).
  if command -v lsof >/dev/null && [ "$JSON_PORT" = 7575 ]; then
    for p in 6865 6866 7864 7865 7866 8864 8865 8866; do
      if lsof -nP -iTCP:"$p" -sTCP:LISTEN -t >/dev/null 2>&1; then
        echo "sandbox_up.sh: port $p is already in use but :$JSON_PORT/livez does not answer." >&2
        echo "  Another Canton may still be starting; check with make sandbox-status." >&2
        exit 1
      fi
    done
  fi
  # dpm reads the SDK version from daml.yaml in the working directory, so the
  # sandbox runs from the local build copy of the test package when it exists.
  RUN_DIR="$LOCAL_BUILD/test"
  if [ ! -d "$RUN_DIR" ]; then
    RUN_DIR="$LOCAL_BUILD"
    echo "note: $LOCAL_BUILD/test not found (run make build); starting from $RUN_DIR with dpm's default SDK."
  fi
  # Canton writes the port file itself; it goes to the run directory (outside
  # Drive) and is copied to build/sandbox/ports.json once the sandbox is ready.
  PORT_FILE="$RUN_DIR/canton-ports.json"
  export PATH="$(dirname "$DPM"):$PATH"
  CMD=("$DPM" sandbox --multi-sync --json-api-port "$JSON_PORT" --canton-port-file "$PORT_FILE")
  if [ "${SANDBOX_DRY_RUN:-0}" = 1 ]; then
    echo "dry run: (cd \"$RUN_DIR\" && nohup ${CMD[*]} > build/sandbox/sandbox.log 2>&1 &)"
    exit 0
  fi
  mkdir -p "$RUN_DIR"
  rm -f "$PORT_FILE"
  echo "starting: dpm sandbox --multi-sync --json-api-port $JSON_PORT (log: build/sandbox/sandbox.log)"
  : > "$LOG"
  ( cd "$RUN_DIR" && exec nohup "${CMD[@]}" >>"$LOG" 2>&1 </dev/null ) &
  pid=$!
  echo "$pid" > "$PID_FILE"
fi

# ---- 3. wait until ready ---------------------------------------------------------
deadline=$(( $(date +%s) + WAIT_SECS ))
while :; do
  if grep -qF "$READY_LINE" "$LOG" 2>/dev/null || livez "$JSON_PORT"; then
    break
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "sandbox_up.sh: the sandbox process exited during startup. Last log lines:" >&2
    tail -n 40 "$LOG" >&2 || true
    rm -f "$PID_FILE"
    exit 1
  fi
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "sandbox_up.sh: not ready after ${WAIT_SECS} s (pid $pid still running). Last log lines:" >&2
    tail -n 20 "$LOG" >&2 || true
    echo "  Check again with make sandbox-status; stop it with make sandbox-down." >&2
    exit 1
  fi
  sleep 2
done

if [ -n "${PORT_FILE:-}" ] && [ -f "$PORT_FILE" ]; then
  cp "$PORT_FILE" "$STATE/ports.json"
fi
echo "ready: pid $pid, JSON API http://$HOST:$JSON_PORT (ports in build/sandbox/ports.json)"
echo "next: upload DARs per synchronizer via POST /v2/dars?vetAllPackages=true&synchronizerId=<id> (never --dar with --multi-sync)"
