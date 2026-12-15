#!/bin/bash
# Install the musk-tracker as a systemd always-on service.
# The unit must carry this machine's proxy + CA env vars: systemd
# services do not inherit the interactive shell env, and without the
# proxy this VM cannot reach Telegram / Nasdaq / Yahoo / Binance.
# Re-run after a VM replacement to refresh the baked-in env.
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
' "systemd/musk-tracker.service.template" > "/etc/systemd/system/musk-tracker.service"
cp "systemd/musk-tracker-watchdog.service.template" "/etc/systemd/system/musk-tracker-watchdog.service"
cp "systemd/musk-tracker-watchdog.timer" "/etc/systemd/system/musk-tracker-watchdog.timer"
systemctl daemon-reload
systemctl enable musk-tracker.service
systemctl enable musk-tracker-watchdog.timer
systemctl start musk-tracker-watchdog.timer
systemctl restart musk-tracker.service
echo "installed: musk-tracker.service (always-on, 60s poll)"
systemctl --no-pager --lines=0 status musk-tracker.service || true
