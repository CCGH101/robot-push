#!/bin/bash
# Install the monitor as a systemd system service (auto-start + auto-restart).
# The unit must carry this machine's proxy + CA env vars: systemd services do
# not inherit the interactive shell env, and without the proxy this VM cannot
# reach Telegram / Polymarket. Re-run after a VM replacement to refresh.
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
' "systemd/crypto-anomaly-monitor.service.template" > "/etc/systemd/system/crypto-anomaly-monitor.service"
awk -v pf="$PROXY_FILE" '
  /^# __PROXY_ENV__$/ { while ((getline line < pf) > 0) print line; close(pf); next }
  { print }
' "systemd/crypto-anomaly-monitor.service.template" > "systemd/crypto-anomaly-monitor.service"
cp "systemd/crypto-anomaly-monitor-watchdog.service.template" "/etc/systemd/system/crypto-anomaly-monitor-watchdog.service"
cp "systemd/crypto-anomaly-monitor-watchdog.timer" "/etc/systemd/system/crypto-anomaly-monitor-watchdog.timer"
systemctl daemon-reload
systemctl enable crypto-anomaly-monitor.service
systemctl enable crypto-anomaly-monitor-watchdog.timer
systemctl start crypto-anomaly-monitor-watchdog.timer
if [ "${1:-}" != "--no-start" ]; then
  systemctl restart crypto-anomaly-monitor.service
fi
echo "installed: crypto-anomaly-monitor.service (enabled, WantedBy=default.target)"
systemctl is-active crypto-anomaly-monitor.service || true
