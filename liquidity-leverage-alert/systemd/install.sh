#!/bin/bash
# Install the monitor as a systemd system service (auto-start + auto-restart).
# The unit must carry this machine's proxy + CA env vars: systemd services do
# not inherit the interactive shell env, and without the proxy this VM cannot
# reach Telegram / OKX. Re-run after a VM replacement to refresh.
# Usage: bash systemd/install.sh [--no-start]
set -e
cd "$(dirname "$0")/.."
PROXY_FILE="$(mktemp)"
trap 'rm -f "$PROXY_FILE"' EXIT
for v in http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY no_proxy NO_PROXY \
         SSL_CERT_FILE SSL_CERT_DIR REQUESTS_CA_BUNDLE CURL_CA_BUNDLE \
         GIT_SSL_CAINFO AWS_CA_BUNDLE NODE_EXTRA_CA_CERTS; do
  if [ -n "${!v:-}" ]; then
    echo "Environment=${v}=${!v}" >> "$PROXY_FILE"
  fi
done
awk -v pf="$PROXY_FILE" '
  /^# __PROXY_ENV__$/ { while ((getline line < pf) > 0) print line; close(pf); next }
  { print }
' "systemd/liquidity-leverage-alert.service.template" > "/etc/systemd/system/liquidity-leverage-alert.service"
awk -v pf="$PROXY_FILE" '
  /^# __PROXY_ENV__$/ { while ((getline line < pf) > 0) print line; close(pf); next }
  { print }
' "systemd/liquidity-leverage-alert.service.template" > "systemd/liquidity-leverage-alert.service"
cp "systemd/liquidity-leverage-alert-watchdog.service.template" "/etc/systemd/system/liquidity-leverage-alert-watchdog.service"
cp "systemd/liquidity-leverage-alert-watchdog.timer" "/etc/systemd/system/liquidity-leverage-alert-watchdog.timer"
systemctl daemon-reload
systemctl enable liquidity-leverage-alert.service
systemctl enable liquidity-leverage-alert-watchdog.timer
systemctl start liquidity-leverage-alert-watchdog.timer
if [ "${1:-}" != "--no-start" ]; then
  systemctl restart liquidity-leverage-alert.service
fi
echo "installed: liquidity-leverage-alert.service (enabled, WantedBy=default.target)"
systemctl is-active liquidity-leverage-alert.service || true
