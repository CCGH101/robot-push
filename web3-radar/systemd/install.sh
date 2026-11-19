#!/bin/bash
# Install web3-radar as a systemd oneshot service + 2h timer.
# The unit must carry this machine's proxy + CA env vars: systemd
# services do not inherit the interactive shell env, and without the
# proxy this VM cannot reach Telegram / DeFiLlama.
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
' "systemd/web3-radar.service.template" > "/etc/systemd/system/web3-radar.service"
cp "systemd/web3-radar.timer" "/etc/systemd/system/web3-radar.timer"
systemctl daemon-reload
systemctl enable web3-radar.timer
systemctl start web3-radar.timer
echo "installed: web3-radar.timer (every 2h Asia/Shanghai, Persistent)"
systemctl list-timers web3-radar.timer --no-pager || true
