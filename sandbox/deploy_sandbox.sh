#!/usr/bin/env bash
# One-click deployment of the robot-push fleet on a sandbox without
# systemd (e.g. an Altare Sandbox). Run from anywhere; the script finds
# the repo root from its own location.
#
#   ./sandbox/deploy_sandbox.sh
#
# What it does:
#   1. checks python3 / curl
#   2. vendors shared/common.py into every project (tools/sync_shared.py)
#   3. installs .env files: an existing project .env is never touched;
#      otherwise env/<project>.env from this copy is installed (chmod
#      600); otherwise the project's .env.example is copied as a stub
#      that you must fill in
#   4. if the local NLLB translation model is not present on this box,
#      appends TRANSLATE_LOCAL_FALLBACK=0 to each .env (MyMemory stays
#      the primary translator; the 600 MB local model is optional)
#   5. starts the 3 daemons + the CST scheduler via sandbox_ctl.py
#
# Set NO_START=1 to do steps 1-4 only (prepare, don't launch).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PROJECTS="polymarket-monitor breaking-alert first-shock-detector web3-radar global-deal-hunter market-calendar etf-flow-tracker"

echo "== robot-push sandbox deploy =="
echo "root: $ROOT"

# 1. prerequisites ------------------------------------------------------
command -v python3 >/dev/null || { echo "ERROR: python3 not found"; exit 1; }
python3 - <<'EOF'
import sys
assert sys.version_info >= (3, 9), f"python >= 3.9 required, got {sys.version}"
print(f"python: {sys.version.split()[0]}")
EOF
if command -v curl >/dev/null; then
  echo "curl: $(curl --version | head -1 | cut -d' ' -f1-2) (fleet http fallback ok)"
else
  echo "WARNING: curl not found — the fleet's http_get curl fallback will be unavailable"
fi

# 2. vendor shared/common.py -------------------------------------------
python3 tools/sync_shared.py

# 3. .env installation ---------------------------------------------------
NEEDS_FILL=""
for p in $PROJECTS; do
  if [ -f "$p/.env" ]; then
    echo "$p: .env already present, kept"
  elif [ -f "env/$p.env" ]; then
    cp "env/$p.env" "$p/.env" && chmod 600 "$p/.env"
    echo "$p: .env installed from env/$p.env"
  elif [ -f "$p/.env.example" ]; then
    cp "$p/.env.example" "$p/.env" && chmod 600 "$p/.env"
    NEEDS_FILL="$NEEDS_FILL $p"
    echo "$p: .env created from .env.example — FILL IT IN before starting"
  else
    NEEDS_FILL="$NEEDS_FILL $p"
    echo "$p: WARNING no .env and no template found"
  fi
done

# 4. local translation fallback -----------------------------------------
if [ -d "$HOME/workspace/translate-local" ] || [ -d "$HOME/translate-local" ]; then
  echo "translate-local model found on this box: local MT fallback stays enabled"
else
  for p in $PROJECTS; do
    if [ -f "$p/.env" ] && ! grep -q "^TRANSLATE_LOCAL_FALLBACK=" "$p/.env"; then
      echo "TRANSLATE_LOCAL_FALLBACK=0" >> "$p/.env"
    fi
  done
  echo "no translate-local model on this box: TRANSLATE_LOCAL_FALLBACK=0 set (MyMemory only)"
fi

mkdir -p .sandbox-runtime

if [ -n "$NEEDS_FILL" ]; then
  echo ""
  echo "STOP: these projects still need a real .env:$NEEDS_FILL"
  echo "Fill in $ROOT/<project>/.env (Telegram bot token + chat id), then re-run this script."
  exit 2
fi

# 5. start ----------------------------------------------------------------
if [ "${NO_START:-0}" = "1" ]; then
  echo "NO_START=1: prepared only. Start later with: python3 sandbox/sandbox_ctl.py start"
  exit 0
fi
python3 sandbox/sandbox_ctl.py start
echo ""
python3 sandbox/sandbox_ctl.py status
echo ""
echo "Done. Useful commands:"
echo "  python3 sandbox/sandbox_ctl.py status   # fleet status"
echo "  python3 sandbox/sandbox_ctl.py next     # remaining oneshot slots today (CST)"
echo "  tail -f .sandbox-runtime/scheduler.stdout.log"
echo "NOTE: processes do not survive a sandbox reboot — re-run this script after a restart."
echo "NOTE: never run the same project on two boxes at once (duplicate Telegram pushes)."
