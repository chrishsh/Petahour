#!/usr/bin/env bash
# sandbox_down.sh: stop the Canton sandbox that `make sandbox-up` started
# (BUILD_SPEC a.2, `make sandbox-down`).
#
# Safety rules:
# - Only the process recorded in build/sandbox/pid is stopped. A sandbox that
#   sandbox_up.sh merely reused (someone else started it) has no pid file and
#   is never touched.
# - The recorded pid must still belong to a `dpm sandbox --multi-sync` command;
#   a recycled pid of an unrelated program is refused.
# - `dpm sandbox` launches Canton as a child JVM, so the whole process tree is
#   stopped: SIGTERM first (Canton shuts down its participants and
#   synchronizers cleanly), then SIGKILL for anything still alive after
#   SANDBOX_STOP_WAIT seconds (default 30).
#
# The log (build/sandbox/sandbox.log) and ports.json are kept for inspection.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE="$ROOT/build/sandbox"
PID_FILE="$STATE/pid"
HOST="${SANDBOX_HOST:-localhost}"
JSON_PORT="${SANDBOX_JSON_PORT:-7575}"
STOP_WAIT="${SANDBOX_STOP_WAIT:-30}"

if [ ! -f "$PID_FILE" ]; then
  if curl -sf -m 2 -o /dev/null "http://$HOST:$JSON_PORT/livez" 2>/dev/null; then
    echo "A sandbox answers on :$JSON_PORT but this project did not start it (no build/sandbox/pid). Leaving it running."
  else
    echo "No sandbox started by this project; nothing to stop."
  fi
  exit 0
fi

pid="$(tr -dc '0-9' < "$PID_FILE")"
if [ -z "$pid" ]; then
  echo "build/sandbox/pid is empty or malformed; removing it."
  rm -f "$PID_FILE"
  exit 0
fi
if ! kill -0 "$pid" 2>/dev/null; then
  echo "Recorded sandbox pid $pid is not running (stale pid file); removing it."
  rm -f "$PID_FILE"
  exit 0
fi
cmd="$(ps -o command= -p "$pid" 2>/dev/null || true)"
case "$cmd" in
  *sandbox*--multi-sync*) ;;   # `dpm sandbox --multi-sync ...`, as sandbox_up.sh starts it
  *) echo "sandbox_down.sh: pid $pid is not a sandbox process ('$cmd'); refusing to kill it." >&2
     echo "  Remove build/sandbox/pid by hand if the sandbox is already gone." >&2
     exit 1 ;;
esac

# All descendants (dpm -> java, plus anything they spawned), depth first.
descendants() {
  local child
  for child in $(pgrep -P "$1" 2>/dev/null || true); do
    descendants "$child"
    echo "$child"
  done
}
tree="$(descendants "$pid") $pid"

echo "stopping sandbox pid $pid (process tree: $(echo $tree))"
kill -TERM $tree 2>/dev/null || true

deadline=$(( $(date +%s) + STOP_WAIT ))
while :; do
  alive=""
  for p in $tree; do kill -0 "$p" 2>/dev/null && alive="$alive $p"; done
  [ -z "$alive" ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "still alive after ${STOP_WAIT} s:$alive; sending SIGKILL"
    kill -KILL $alive 2>/dev/null || true
    sleep 1
    break
  fi
  sleep 1
done

rm -f "$PID_FILE" "$STATE/reused.json"
if curl -sf -m 2 -o /dev/null "http://$HOST:$JSON_PORT/livez" 2>/dev/null; then
  echo "warning: :$JSON_PORT/livez still answers; another sandbox may be running." >&2
fi
echo "stopped. Log kept in build/sandbox/sandbox.log"
