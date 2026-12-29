#!/usr/bin/env bash
# The Claude session of ONE Clad project, run by dispatcher.py in tmux `clad-<slug>`: project-run.sh SLUG SESSION_ID NAME
# A crash (exit code not 0) is restarted with a growing pause. A clean exit or a wanted close ends the script.
export LC_COLLATE=C
[[ $# -eq 3 && $1 =~ ^[a-z0-9][a-z0-9-]*$ && $2 =~ ^[0-9a-fA-F-]{36}$ ]] || { echo "bad arguments" >&2; exit 64; }
SLUG=$1 ID=$2 NAME=$3
WORK=${DISPATCH_WORK:-$HOME/work}
cd "$WORK" || exit 1
MODE=dontAsk        # nobody sits at the terminal: what the managed settings do not allow is refused, never asked
CLAUDE=${DISPATCH_CLAUDE:-claude}
TRANSCRIPT=${DISPATCH_TRANSCRIPTS:-$HOME/.claude/projects/${WORK//[^A-Za-z0-9]/-}}/$ID.jsonl
AGENT=${DISPATCH_AGENT_FILE:-/opt/designer/PROJECT-AGENT.md}
CLOSE=${DISPATCH_STATE_DIR:-$HOME/state}/close/$SLUG
MIN=${PROJECT_RESTART_MIN:-15} MAX=${PROJECT_RESTART_MAX:-600} RESET=${PROJECT_RESTART_RESET:-300}
TASK="Read $AGENT and follow it. You serve only the Clad project \"$SLUG\". Start with \`clad inbox $SLUG\`."
trap 'exit 0' HUP TERM

pause=$MIN
while [[ ! -e $CLOSE ]]; do
  start=$SECONDS
  if [[ -f $TRANSCRIPT ]]; then
    "$CLAUDE" --resume "$ID" --permission-mode "$MODE" \
      "You were restarted (idle close, crash or reboot). $TASK Then look back: if you had read a request but not finished it (a crash also ends your subagents), continue it now, even when the inbox is empty."
  else
    "$CLAUDE" --session-id "$ID" --permission-mode "$MODE" -n "Clad: $NAME" "$TASK"
  fi
  E=$?
  [[ $E -eq 0 || -e $CLOSE ]] && break
  (( SECONDS - start >= RESET )) && pause=$MIN
  echo "claude exited ($E), restarting in ${pause}s..."; sleep "$pause"
  pause=$(( pause * 2 > MAX ? MAX : pause * 2 ))
done
exit 0
