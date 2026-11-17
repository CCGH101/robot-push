#!/bin/bash
# Install the daily digest as a systemd oneshot service + 08:00 CST timer.
# The unit must carry this machine's proxy + CA env vars: systemd services do
# not inherit the interactive shell env, and without the proxy this VM cannot
# reach Telegram / Fed / DeFiLlama. Re-run after a VM replacement to refresh.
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
' "systemd/market-calendar.service.template" > "/etc/systemd/system/market-calendar.service"
cp "systemd/market-calendar.timer" "/etc/systemd/system/market-calendar.timer"
systemctl daemon-reload
systemctl enable market-calendar.timer
systemctl start market-calendar.timer
echo "installed: market-calendar.timer (daily 08:00 Asia/Shanghai, Persistent)"
systemctl list-timers market-calendar.timer --no-pager || true
