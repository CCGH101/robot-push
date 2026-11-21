#!/bin/bash
# robot-push DAEMONS-ONLY ensure — keep-alive for the 4 resident bots only.
# Created 2026-11-20 per Anthony's order (restore + write keep-alive) after a
# VM replacement wiped all /etc systemd units at ~20:02 and the old
# robot-push-ensure Muse cron had been deleted in the Kaggle-only cleanup.
#
# SCOPE (important): only the 4 resident daemons —
#   polymarket-monitor / breaking-alert /
#   liquidity-leverage-alert (added 2026-11-21) /
#   polymarket-smart-money (added 2026-11-21)
# The 3 timed bots (market-calendar / etf-flow-tracker / web3-radar)
# were MIGRATED to Uppcoder stack tg-scheduled-bots on 2026-11-20.
# global-deal-hunter was DELETED entirely on 2026-11-20 — do not restore it.
# Do NOT reinstall the timed bots' local timers here — that would cause
# duplicate Telegram pushes. See ~/workspace/uppcoder-tg-scheduled-bots/MIGRATION.md
#
# Idempotent: missing units -> reinstall via project's systemd/install.sh;
# inactive service -> start (reinstall once if start fails); watchdog timer
# inactive -> enable + start. .env missing -> FAILED.
# Output: one line per project OK / REPAIRED ... / FAILED ..., then SUMMARY.
set -u
exec 9>/tmp/robot-push-daemons-ensure.lock
if ! flock -n 9; then echo "SKIP another ensure run is in progress"; exit 0; fi
BASE="${ROBOT_PUSH_DEST:-$HOME/workspace}"
# polymarket-smart-money PAUSED 2026-11-21 13:04 at Anthony's order
# （先停）: service + watchdog disabled; re-add it below and re-run its
# systemd/install.sh to resume. Do not resurrect it before that.
DAEMONS="polymarket-monitor breaking-alert liquidity-leverage-alert"
FAILED=0
reinstall() { ( cd "$BASE/$1" && bash systemd/install.sh ) >>"$BASE/$1/ensure.log" 2>&1; }
note() { echo "$1: $2"; case "$2" in FAILED*) FAILED=1;; esac; }
for p in $DAEMONS; do
  dir="$BASE/$p"
  if [ ! -f "$dir/.env" ]; then note "$p" "FAILED .env missing, cannot install"; continue; fi
  actions=""
  if [ ! -f "/etc/systemd/system/$p.service" ] || [ ! -f "/etc/systemd/system/$p-watchdog.timer" ]; then
    if reinstall "$p"; then actions="${actions} reinstalled-units"; else note "$p" "FAILED reinstall failed (see $dir/ensure.log)"; continue; fi
  fi
  if ! systemctl is-active --quiet "$p.service"; then
    systemctl start "$p.service" 2>/dev/null || reinstall "$p"
    if systemctl is-active --quiet "$p.service"; then actions="$actions started-service"; else note "$p" "FAILED service still not active after start+reinstall"; continue; fi
  fi
  if ! systemctl is-active --quiet "$p-watchdog.timer"; then
    systemctl enable "$p-watchdog.timer" >/dev/null 2>&1 || true
    if systemctl start "$p-watchdog.timer" 2>/dev/null && systemctl is-active --quiet "$p-watchdog.timer"; then actions="$actions started-watchdog-timer"; else note "$p" "FAILED watchdog timer not active"; continue; fi
  fi
  if [ -n "$actions" ]; then note "$p" "REPAIRED$actions"; else note "$p" "OK"; fi
done
if [ "$FAILED" = "1" ]; then echo "SUMMARY: failures present"; exit 1; fi
echo "SUMMARY: all ok or repaired"
exit 0
