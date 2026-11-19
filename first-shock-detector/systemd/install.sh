#!/bin/bash
# Install the first-shock detector as a systemd always-on service.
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
' "systemd/first-shock-detector.service.template" > "/etc/systemd/system/first-shock-detector.service"
cp "systemd/first-shock-detector-watchdog.service.template" "/etc/systemd/system/first-shock-detector-watchdog.service"
cp "systemd/first-shock-detector-watchdog.timer" "/etc/systemd/system/first-shock-detector-watchdog.timer"
systemctl daemon-reload
systemctl enable first-shock-detector.service
systemctl enable first-shock-detector-watchdog.timer
systemctl start first-shock-detector-watchdog.timer
systemctl restart first-shock-detector.service
echo "installed: first-shock-detector.service (always-on, 5-min poll)"
systemctl --no-pager --lines=0 status first-shock-detector.service || true
