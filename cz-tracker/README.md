# cz-tracker

CZ / Changpeng Zhao (@cz_binance, Binance founder) statement tracker,
built 2026-12-04 at the user's order ("CZ也加上言论追踪器"), as a
sibling of musk-tracker.

- Polls public RSSHub instances (twitter/user route, failover list
  in `src/config.py`) every 60s. Woodland instance live-verified for
  cz_binance on 2026-12-04. X has no free usable API and
  Nitter/scrapers are bot-walled from this VM - RSSHub is the route
  that works. Coverage is partial: instances cache and the route can
  miss posts; a total source outage is logged as an outage, never
  as silence.
- Every post seen is stored in `data/store.db`. Classification:
  tier 1 (market-sensitive: a named coin / $ticker, BTC/ETH/BNB,
  Binance listing/delisting, regulators/legal, hacks, stablecoins,
  ETF...) pushes immediately with a Chinese translation; tier 2
  (Binance / Web3 / ecosystem) pushes with a lower-key header;
  tier 3 is DB-only.
- First poll seeds (no flood). Pushes go through the shared
  robot-push Telegram bot (`.env`, chmod 600, never committed).
- Ops: systemd `cz-tracker.service` (Restart=always) +
  `cz-tracker-watchdog.timer` (logs stale >600s -> restart);
  covered by `~/workspace/robot-push/ensure-local.sh`.
- Self-check: `python3 tests/selfcheck.py`.
