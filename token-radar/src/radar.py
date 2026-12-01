#!/usr/bin/env python3
"""
Token Anomaly Radar (token-radar) — ignition channel only.

Full-market scan every 60s of OKX + Bitget USDT perpetuals. Fires on the
ignition candle itself: a single minute whose quote volume bursts to a
large multiple of the trailing median, with a real price move in the
same direction, verified on completed 1m candles.

Design notes (fix applied 2026-11-30 after the BTW miss, where the old
scan-sample price gate missed the 18:17 ignition candle and only fired
at 18:35):
  - The cheap stage-1 filter still uses the rolling-24h quote-volume
    difference between scans to approximate the last minute's volume.
  - The price gate NO LONGER uses scan-sampled prices. It is computed
    from completed 1m candles: the burst candle's close/open move, and
    the two-candle cumulative move (burst close vs previous candle
    open). Whichever is larger (same direction) is the effective move.
    This aligns the gate with candle boundaries instead of scan phase.
  - Candle verification: burst candle volume >= verify multiple of the
    median volume of the preceding candles, and no >65% wick retracement.
  - Cumulative path (added 2026-12-01 after the JCT miss): a stair-step
    ignition whose every candle moves <3% (JCT 17:05: +1.7/+0.7/+1.9...)
    never passes the single/two-candle gate, so it fired 10 minutes late.
    Verification now also accepts a >=3% cumulative move over a 3-6
    candle window ending at the latest completed candle, provided EVERY
    candle in the window burst (>= verify multiple of the median) — a
    slow drift on normal volume still cannot qualify.

Sources (verified reachable from this VM 2026-11-30):
  OKX    REST tickers (all SWAP, 1 call) + 1m candles per candidate
  Bitget REST futures tickers (all USDT-FUTURES, 1 call) + 1m candles
Binance/Bybit are geo-blocked from this egress (451/403).

Telegram: sends via the shared @nora492bot (token/chat in .env).
This service never polls getUpdates (crypto-anomaly-monitor owns it).
"""

import json
import os
import sys
import time
from collections import deque

import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
STATE_PATH = os.path.join(BASE_DIR, "state.json")
OKX = "https://www.okx.com"
BITGET = "https://api.bitget.com"

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "token-radar/1.0"})

DEFAULT_CONFIG = {
    "scan_interval_sec": 60,
    # Ignition: fire on the ignition candle itself. Single-candle signal,
    # so the bar is an extreme relative burst, not persistence.
    "ignition_min_minute_usd": 15000,   # absolute floor for the burst minute
    "ignition_mult": 15,                # x trailing-60m median minute volume (lowered 20->15 on 2026-11-30: BTW's 18:17 ignition candle was 19.4x and missed the 20x cliff)
    "ignition_mult_cold": 30,           # stricter while baseline is a proxy
    "ignition_min_1m_pct": 3.0,         # effective candle move, see verify_ignition
    "ignition_floor_24h_usd": 200000,   # universe floor for this channel
    "ignition_cooldown_min": 30,
    "ignition_verify_mult": 12,         # candle-verified burst multiple
    "ignition_cum_max_span": 5,         # cumulative path: look back at most this many candles before the latest (window = span+1)
    "ignition_max_per_hour": 6,
}

CFG = dict(DEFAULT_CONFIG)
if os.path.exists(CONFIG_PATH):
    try:
        with open(CONFIG_PATH) as f:
            saved = json.load(f)
        CFG.update({k: saved[k] for k in saved if k in CFG})
    except Exception:
        pass


def log(msg):
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    print(f"[{ts}] {msg}", flush=True)


def now_cst():
    return time.strftime("%H:%M:%S", time.localtime())


def tg_send(text):
    if not BOT_TOKEN or not CHAT_ID:
        log("TG not configured, skip send")
        return False
    try:
        r = SESSION.post(
            TG_API + "/sendMessage",
            json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True},
            timeout=15,
        )
        return bool(r.ok and r.json().get("ok"))
    except Exception as e:
        log(f"TG send failed: {e}")
        return False


def http_get(url, params=None, timeout=15):
    r = SESSION.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


# ---------------- Universe snapshots ----------------

def fetch_okx_tickers():
    """base -> {price, vol24q} for OKX USDT swaps."""
    out = {}
    data = http_get(OKX + "/api/v5/market/tickers", {"instType": "SWAP"})["data"]
    for t in data:
        inst = t["instId"]
        if not inst.endswith("-USDT-SWAP"):
            continue
        base = inst.split("-")[0]
        try:
            last = float(t["last"])
            volq = float(t["volCcy24h"]) * last
        except Exception:
            continue
        out[base] = {"price": last, "vol24q": volq}
    return out


def fetch_bitget_tickers():
    """base -> {price, vol24q} for Bitget USDT futures."""
    out = {}
    data = http_get(BITGET + "/api/v2/mix/market/tickers",
                    {"productType": "USDT-FUTURES"})["data"]
    for t in data:
        sym = t["symbol"]
        if not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        try:
            out[base] = {
                "price": float(t["lastPr"]),
                "vol24q": float(t.get("quoteVolume") or 0),
            }
        except Exception:
            continue
    return out


# ---------------- Per-minute volume history (stage-1 filter) ----------------

class VolHistory:
    """(venue, base) -> deque[(ts, minute_quote_vol_usd)] from vol24q diffs."""

    def __init__(self):
        self.vold = {}

    def add(self, venue, base, ts, minute_vol):
        dq = self.vold.setdefault((venue, base), deque(maxlen=200))
        dq.append((ts, max(0.0, minute_vol)))

    def median(self, venue, base, n=60):
        dq = self.vold.get((venue, base))
        if not dq or len(dq) < 2:
            return None, 0
        vals = sorted(v for _, v in list(dq)[:-1][-n:])
        return vals[len(vals) // 2], len(dq) - 1


HIST = VolHistory()


# ---------------- Candle verification + candle-based price gate ----------------

def fetch_candles_full(base, venue):
    """(ts, o, h, l, c, quote_vol) oldest-first, completed candles only."""
    try:
        if venue == "okx":
            rows = http_get(OKX + "/api/v5/market/candles",
                            {"instId": f"{base}-USDT-SWAP", "bar": "1m",
                             "limit": "90"})["data"]
            rows = [r for r in rows if r[8] == "1"]
            rows.reverse()
            return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]),
                     float(r[4]), float(r[7])) for r in rows]
        rows = http_get(BITGET + "/api/v2/mix/market/candles",
                        {"symbol": f"{base}USDT", "productType": "usdt-futures",
                         "granularity": "1m", "limit": "90"})["data"]
        rows = sorted(rows, key=lambda r: int(r[0]))
        return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]),
                 float(r[4]), float(r[6])) for r in rows[:-1]]
    except Exception as e:
        log(f"candles-full {base}@{venue} failed: {e}")
        return []


def cumulative_effective(candles, med):
    """Stair-step ignition check (see design notes at the top).

    Returns the cumulative % move — latest completed close vs the open
    `span` candles earlier — for the SHORTEST qualifying window, or None.
    A window (span 2..ignition_cum_max_span, i.e. 3..6 candles ending at
    the latest completed candle) qualifies only when:
      - |cumulative move| >= ignition_min_1m_pct, and
      - EVERY candle in the window burst: quote volume >=
        ignition_verify_mult x the trailing median (sustained burst —
        a slow drift on normal volume must not qualify), and
      - the latest candle moves in the cumulative direction and did not
        retrace >65% of its range (same wick rule as the burst candle).
    """
    need_vol = CFG["ignition_verify_mult"] * med
    _, l_o, l_h, l_l, l_c, _ = candles[-1]
    if l_h <= l_l or l_o <= 0:
        return None
    for span in range(2, CFG["ignition_cum_max_span"] + 1):
        if len(candles) < span + 1:
            break
        window = candles[-span - 1:]
        start_open = window[0][1]
        if start_open <= 0:
            continue
        cum = (l_c / start_open - 1) * 100
        if abs(cum) < CFG["ignition_min_1m_pct"]:
            continue
        up = cum > 0
        if (l_c >= l_o) != up:
            continue
        wick = (l_h - l_c) / (l_h - l_l) if up else (l_c - l_l) / (l_h - l_l)
        if wick > 0.65:
            continue
        if any(c[5] < need_vol for c in window):
            continue
        return cum
    return None


def verify_ignition(base, venue):
    """Confirm a burst minute on completed candles and compute the price
    move from those candles (not from scan samples).

    Returns (burst_mult, effective_pct, burst_candle) or (None, None, None).
    effective_pct is the larger-magnitude, same-direction move of:
      - the burst candle's own close vs its open, and
      - the two-candle cumulative move: burst close vs previous open.
    A burst whose close retraced >65% of its range (wick) is rejected.
    """
    candles = fetch_candles_full(base, venue)
    if len(candles) < 62:
        return None, None, None
    prev = sorted(c[5] for c in candles[:-2][-58:])
    med = prev[len(prev) // 2]
    if med <= 0:
        return None, None, None
    burst_idx = max(range(len(candles) - 2, len(candles)),
                    key=lambda i: candles[i][5])
    burst = candles[burst_idx]
    mult = burst[5] / med
    if mult < CFG["ignition_verify_mult"]:
        return None, None, None
    _, o, h, l, c, _ = burst
    if h <= l or o <= 0:
        return None, None, None
    up = c >= o
    wick = (h - c) / (h - l) if up else (c - l) / (h - l)
    if wick > 0.65:
        return None, None, None
    r_close = (c / o - 1) * 100
    effective = r_close
    if burst_idx >= 1:
        prev_open = candles[burst_idx - 1][1]
        if prev_open > 0:
            r_2 = (c / prev_open - 1) * 100
            if abs(r_2) > abs(effective) and (r_2 > 0) == up:
                effective = r_2
    if abs(effective) < CFG["ignition_min_1m_pct"]:
        # A strong intra-candle excursion with a >=2% close still counts:
        # e.g. close -2.3% but low -3.0% vs open on a 20x burst candle.
        r_extreme = ((l / o - 1) if not up else (h / o - 1)) * 100
        if abs(r_close) >= 2.0 and abs(r_extreme) >= CFG["ignition_min_1m_pct"]:
            effective = r_extreme
        else:
            # Stair-step path: no single/two-candle move qualifies, but
            # a sustained-burst window may have accumulated >= the gate.
            cum = cumulative_effective(candles, med)
            if cum is None:
                return None, None, None
            effective = cum
    return mult, effective, burst


# ---------------- State (ignition cooldowns + hourly cap only) ----------------

def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH) as f:
                raw = json.load(f)
            return {"ignition": raw.get("ignition", {}),
                    "ig_push_ts": raw.get("ig_push_ts", [])}
        except Exception:
            pass
    return {"ignition": {}, "ig_push_ts": []}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


# ---------------- Main scan cycle ----------------

def run_service():
    st = load_state()
    prev_vol = {}  # (venue, base) -> last rolling-24h quote volume
    tg_send("📡 <b>代币异动雷达已启动（仅点火通道）</b>\n"
            "全市场扫描 OKX + Bitget 永续，只抓单根爆量点火："
            "量能达平时 15 倍 + K 线涨跌达标 + K 线核验后立即推送。\n"
            f"⏱ {now_cst()} · 代币雷达")
    log("radar started (ignition only)")
    while True:
        cycle_start = time.time()
        try:
            okx_t = fetch_okx_tickers()
            bg_t = fetch_bitget_tickers()
            now = time.time()
            tickers = {"okx": okx_t, "bitget": bg_t}
            for venue, tick in tickers.items():
                for base, t in tick.items():
                    key = (venue, base)
                    prev = prev_vol.get(key)
                    if prev is not None:
                        HIST.add(venue, base, now, t["vol24q"] - prev)
                    prev_vol[key] = t["vol24q"]

            # Merge venues by symbol for the ignition scan.
            bases = set(okx_t) | set(bg_t)
            fired = []
            for base in bases:
                if base == "BTC":
                    continue
                last_ig = st["ignition"].get(base)
                if last_ig and now - last_ig["ts"] < CFG["ignition_cooldown_min"] * 60:
                    continue
                venues = [v for v in ("okx", "bitget") if base in tickers[v]]
                for venue in venues:
                    dq = HIST.vold.get((venue, base))
                    if not dq:
                        continue
                    minute_vol = dq[-1][1]
                    v24 = tickers[venue][base]["vol24q"]
                    price = tickers[venue][base]["price"]
                    if v24 < CFG["ignition_floor_24h_usd"] and minute_vol < 100000:
                        continue
                    med, nsamp = HIST.median(venue, base)
                    if nsamp >= 20 and med:
                        baseline, need = med, CFG["ignition_mult"]
                    else:
                        baseline, need = v24 / 1440.0, CFG["ignition_mult_cold"]
                    if not baseline or minute_vol < max(
                            CFG["ignition_min_minute_usd"], need * baseline):
                        continue
                    mult, effective, burst = verify_ignition(base, venue)
                    if mult is None:
                        log(f"ignition {base}@{venue} rejected at candle verify "
                            f"(delta {minute_vol / baseline:.0f}x)")
                        continue
                    st["ig_push_ts"] = [t for t in st["ig_push_ts"] if now - t < 3600]
                    if len(st["ig_push_ts"]) >= CFG["ignition_max_per_hour"]:
                        log(f"ignition {base} suppressed by hourly cap")
                        continue
                    arrow = "🔥 点火报警（爆拉）" if effective > 0 else "🔥 点火报警（暴砸）"
                    text = (f"{arrow} · <b>{base}</b>\n"
                            f"现价 {price:g} · 点火根涨跌 {effective:+.1f}%（K线口径）\n"
                            f"点火分钟成交 ${minute_vol:,.0f}，约平时中位数的 "
                            f"{minute_vol / baseline:.0f} 倍（K线核验 {mult:.0f} 倍）\n"
                            f"场所：{venue} · 24h 成交额 ${v24 / 1e6:.1f}M\n"
                            f"⏱ {now_cst()} · 代币雷达 · 点火通道：单根爆量信号，"
                            f"未经持续确认，波动剧烈")
                    if tg_send(text):
                        st["ignition"][base] = {"ts": now, "price": price}
                        st["ig_push_ts"].append(now)
                        fired.append(base)
                        # Phase 1 attribution (2026-12-01): second message with
                        # the derivatives breakdown. Never allowed to break
                        # the alert loop — failures are logged, not raised.
                        try:
                            try:
                                from src.explain import explain as _explain
                            except ImportError:
                                from explain import explain as _explain
                            breakdown = _explain(base, effective, price, venue)
                            if breakdown:
                                tg_send(breakdown)
                                log(f"ignition explain sent: {base}")
                        except Exception as e:
                            log(f"ignition explain failed ({base}): {e}")
                    break
            if fired:
                log(f"IGNITION PUSHED: {', '.join(fired)}")
            save_state(st)
            log(f"cycle ok: universe={len(bases)} pushed={len(fired)}")
        except Exception as e:
            log(f"cycle failed: {e}")
        elapsed = time.time() - cycle_start
        time.sleep(max(5, CFG["scan_interval_sec"] - elapsed))


if __name__ == "__main__":
    run_service()
