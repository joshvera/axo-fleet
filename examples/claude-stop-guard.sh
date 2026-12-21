#!/bin/sh
# Claude Code Stop hook for an orchestrator session.
#
# Refuses to end a turn while the watch inbox has unhandled events, or while
# no listener is running. Every other session passes through unchanged.
#
# Configure with environment variables in the hook command:
#   FLEET_ORCHESTRATOR_SESSION  Claude session id that owns the inbox (required)
#   FLEET_STATE                 axo-fleet --state directory (optional)
#   FLEET_LISTENER_PATTERN      pgrep -f pattern for the listener
#                               (default: "axo-fleet watch run")
#   FLEET_PYTHON                interpreter with axo-fleet installed (default: python3)
set -u
input=$(cat)
py=${FLEET_PYTHON:-python3}
session=$(printf '%s' "$input" | "$py" -c 'import json,sys; print(json.load(sys.stdin).get("session_id", ""))' 2>/dev/null)
[ -n "${FLEET_ORCHESTRATOR_SESSION:-}" ] && [ "$session" = "$FLEET_ORCHESTRATOR_SESSION" ] || exit 0

block() {
  "$py" -c 'import json,sys; print(json.dumps({"decision": "block", "reason": sys.argv[1]}))' "$1"
  exit 0
}

state=""
[ -n "${FLEET_STATE:-}" ] && state="--state $FLEET_STATE"
# shellcheck disable=SC2086
pending=$("$py" -m axo_fleet $state watch pending 2>/dev/null | "$py" -c 'import json,sys; print(len(json.load(sys.stdin)["pending"]))' 2>/dev/null) \
  || block "axo-fleet watch pending failed; check the inbox before ending the turn."
[ "${pending:-0}" -gt 0 ] && block "$pending unhandled inbox events. Handle each, ack its exact ID, then end the turn."

pgrep -f "${FLEET_LISTENER_PATTERN:-axo-fleet watch run}" >/dev/null \
  || block "No watch listener is running. Start it in the background, then end the turn."
exit 0
