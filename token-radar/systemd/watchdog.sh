#!/bin/bash
# Watchdog for a robot-push always-on daemon: Restart=always covers a
# crashed process, but NOT a live process that stopped making progress
# (hung fetch, deadlocked loop). This script is run every 5 minutes by
# the <project>-watchdog.timer:
#   - service not active          -> start it
#   - logs.txt stale > threshold  -> restart it (daemon logs every poll,
#     so a stale log means no poll has completed in that window)
# Usage: watchdog.sh <service> <max_stale_seconds> <logs.txt path>
set -u
SVC="${1:?service}"; MAX_AGE="${2:?max stale seconds}"; LOGF="${3:?logs.txt}"
WDLOG="$(dirname "$LOGF")/watchdog.log"
ts() { date '+%Y-%m-%d %H:%M:%S %Z'; }
if ! systemctl is-active --quiet "$SVC"; then
  echo "[$(ts)] watchdog: $SVC not active -> start" >> "$WDLOG"
  systemctl start "$SVC" 2>>"$WDLOG" || true
  exit 0
fi
if [ -f "$LOGF" ]; then AGE=$(( $(date +%s) - $(stat -c %Y "$LOGF") )); else AGE=999999; fi
if [ "$AGE" -gt "$MAX_AGE" ]; then
  echo "[$(ts)] watchdog: $SVC logs stale ${AGE}s > ${MAX_AGE}s -> restart" >> "$WDLOG"
  systemctl restart "$SVC" 2>>"$WDLOG" || true
fi
exit 0
