#!/bin/bash
# Install the wool monitor as a systemd oneshot service + 2h timer.
# The unit must carry this machine's proxy + CA env vars: systemd
# services do not inherit the interactive shell env, and without the
# proxy this VM cannot reach Telegram / the deal feeds.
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
' "systemd/global-deal-hunter.service.template" > "/etc/systemd/system/global-deal-hunter.service"
cp "systemd/global-deal-hunter.timer" "/etc/systemd/system/global-deal-hunter.timer"
systemctl daemon-reload
systemctl enable global-deal-hunter.timer
systemctl start global-deal-hunter.timer
echo "installed: global-deal-hunter.timer (every 2h Asia/Shanghai, Persistent)"
systemctl list-timers global-deal-hunter.timer --no-pager || true
