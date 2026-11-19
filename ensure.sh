#!/bin/bash
# robot-push ensure — anti-drop巡检修复（幂等，可反复跑）。
#
# 为什么需要它：systemd 单元装在 /etc/systemd/system，VM 一被替换就全没了
# （2026-11-19 就发生过：7 个项目在 17:56 后集体掉线、没人发现）。
# Restart / Persistent 这些单元内设置只能管「单元还在」的情况，管不了
# 「单元本身没了」。本脚本住在持久化的 ~/workspace 里，由 Muse 的定时
# 任务（robot-push-ensure，每 30 分钟）调用，把缺失/停掉的单元补回来。
# 手动跑也完全安全：bash ~/workspace/robot-push/ensure.sh
#
# 做什么（逐个项目，能修就修，修不动才报 FAILED）：
#   常驻型（polymarket-monitor / breaking-alert / first-shock-detector）：
#     - 单元文件缺失 → 用项目自己的 systemd/install.sh 重装
#       （install.sh 会把调用者环境里的代理变量重新烘焙进单元，
#        所以调用本脚本的 shell 必须带代理环境，Muse 的 exec 天然带）
#     - 服务没在跑 → systemctl start；start 不动 → 重装一次再 start
#     - 看门狗 timer 没在跑 → start
#   定时型（market-calendar / etf-flow-tracker / web3-radar /
#           global-deal-hunter）：
#     - timer 单元缺失 → 重装；timer 没在跑 → enable + start
#   .env 缺失的项目直接报 FAILED（凭据不在 git 里，脚本变不出来）。
#
# 输出：每个项目一行 OK / REPAIRED <动作> / FAILED <原因>，
# 最后一行 SUMMARY。全部 OK 时调用方应保持沉默、不打扰用户。
set -u
exec 9>/tmp/robot-push-ensure.lock
if ! flock -n 9; then echo "SKIP another ensure run is in progress"; exit 0; fi

BASE="${ROBOT_PUSH_DEST:-$HOME/workspace}"
DAEMONS="polymarket-monitor breaking-alert first-shock-detector"
TIMERS="market-calendar etf-flow-tracker web3-radar global-deal-hunter"
FAILED=0

reinstall() { # $1 = project
  ( cd "$BASE/$1" && bash systemd/install.sh ) >>"$BASE/$1/ensure.log" 2>&1
}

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
    if systemctl start "$p-watchdog.timer" 2>/dev/null && systemctl is-active --quiet "$p-watchdog.timer"; then
      actions="$actions started-watchdog-timer"
    else note "$p" "FAILED watchdog timer not active"; continue; fi
  fi
  if [ -n "$actions" ]; then note "$p" "REPAIRED$actions"; else note "$p" "OK"; fi
done

for p in $TIMERS; do
  dir="$BASE/$p"
  if [ ! -f "$dir/.env" ]; then note "$p" "FAILED .env missing, cannot install"; continue; fi
  actions=""
  if [ ! -f "/etc/systemd/system/$p.timer" ]; then
    if reinstall "$p"; then actions="${actions} reinstalled-units"; else note "$p" "FAILED reinstall failed (see $dir/ensure.log)"; continue; fi
  fi
  if ! systemctl is-active --quiet "$p.timer"; then
    systemctl enable "$p.timer" >/dev/null 2>&1 || true
    if systemctl start "$p.timer" 2>/dev/null && systemctl is-active --quiet "$p.timer"; then
      actions="$actions started-timer"
    else note "$p" "FAILED timer not active"; continue; fi
  fi
  if [ -n "$actions" ]; then note "$p" "REPAIRED$actions"; else note "$p" "OK"; fi
done

if [ "$FAILED" = "1" ]; then echo "SUMMARY: failures present"; exit 1; fi
echo "SUMMARY: all ok or repaired"
exit 0
