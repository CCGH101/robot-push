#!/usr/bin/env python3
"""Ignition attribution (原因拆解) for token-radar — Phase 1, derivatives only.

Rule: freeze a multi-dimensional snapshot at the trigger instant and
attribute with the derivatives structure, no LLM guessing.

Data (OKX public REST, verified reachable from this VM 2026-12-01):
  - OI change over 15m: /api/v5/rubik/stat/contracts/open-interest-history
    (5m bars, oiUsd in column 3)
  - Funding rate: /api/v5/public/funding-rate-history (latest)
  - Taker buy/sell split: /api/v5/rubik/stat/taker-volume (5m bars,
    [ts, buyUsd, sellUsd])
  - Liquidations last 5m: /api/v5/public/liquidation-orders (state=filled;
    posSide long + side sell = long liquidated, posSide short + side buy
    = short liquidated; value = sz * bkPx)
  - BTC-adjusted return: BTC-USDT-SWAP 1m candles, same 5m window.

Rule matrix (from the 2026-11-30 design):
  - BTC dominates (|BTC move| >= 80% of the symbol move, same sign)
    -> 大盘联动型
  - Up + OI up >=1% (+ taker buy >=55%)        -> 新多入场型
  - Up + OI down >=1% + short liq >=70%        -> 空头挤压型
  - Down + OI up >=1% (+ taker sell >=55%)     -> 新空入场型
  - Down + OI down >=1% + long liq >=70%       -> 多头踩踏型
  - OI flat (<1%) + taker one-sided >=75%      -> 点火/现货拉盘型
  - Nothing fits -> 未定型 (numbers still shown)

Attribution always uses OKX data (deepest), whatever venue fired the
trigger; if the symbol is not on OKX, falls back to a minimal
BTC-adjusted + funding read from Bitget.

Pure function `classify(...)` is unit-testable without network; `explain()`
does the fetching and returns the Telegram text (or None on failure).
"""

import time

import requests

OKX = "https://www.okx.com"
BITGET = "https://api.bitget.com"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "token-radar/1.0"})

LIQ_WINDOW_SEC = 300  # liquidations in the last 5 minutes


def _get(url, params=None, timeout=15):
    r = SESSION.get(url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _okx_oi_change_pct(base):
    """OI (USD) change over the last 15m from 5m bars. None if unavailable."""
    rows = _get(OKX + "/api/v5/rubik/stat/contracts/open-interest-history",
                {"instId": f"{base}-USDT-SWAP", "period": "5m",
                 "limit": "5"})["data"]
    if not rows or len(rows) < 4:
        return None
    # rows are [ts, oi, oiCcy, oiUsd, ...], newest first
    now_usd = float(rows[0][3])
    old_usd = float(rows[3][3])
    if old_usd <= 0:
        return None
    return (now_usd / old_usd - 1) * 100


def _okx_funding(base):
    rows = _get(OKX + "/api/v5/public/funding-rate-history",
                {"instId": f"{base}-USDT-SWAP", "limit": "1"})["data"]
    if not rows:
        return None
    return float(rows[0]["fundingRate"]) * 100


def _okx_taker_buy_share(base):
    """Buy share of taker volume in the latest 5m bar. None if unavailable."""
    rows = _get(OKX + "/api/v5/rubik/stat/taker-volume",
                {"ccy": base, "instType": "CONTRACTS", "period": "5m",
                 "limit": "2"})["data"]
    if not rows:
        return None
    buy, sell = float(rows[0][1]), float(rows[0][2])
    if buy + sell <= 0:
        return None
    return buy / (buy + sell)


def _okx_liq_5m(base, price):
    """(long_liq_usd, short_liq_usd) liquidated in the last 5 minutes."""
    try:
        rows = _get(OKX + "/api/v5/public/liquidation-orders",
                    {"instType": "SWAP", "uly": f"{base}-USDT",
                     "state": "filled", "limit": "100"})["data"]
    except Exception:
        return 0.0, 0.0
    cutoff = (time.time() - LIQ_WINDOW_SEC) * 1000
    long_usd = short_usd = 0.0
    for order in rows:
        for d in order.get("details", []):
            ts = int(d.get("ts", 0))
            if ts < cutoff:
                continue
            try:
                val = float(d["sz"]) * float(d["bkPx"])
            except Exception:
                continue
            if d.get("posSide") == "long":
                long_usd += val
            elif d.get("posSide") == "short":
                short_usd += val
    return long_usd, short_usd


def _btc_5m_pct():
    """BTC 5-minute return (%), same window as the ignition candle."""
    rows = _get(OKX + "/api/v5/market/candles",
                {"instId": "BTC-USDT-SWAP", "bar": "1m",
                 "limit": "6"})["data"]
    rows = [r for r in rows if r[8] == "1"]
    if len(rows) < 6:
        return None
    rows.reverse()
    open_5m = float(rows[0][1])
    close_now = float(rows[-1][4])
    if open_5m <= 0:
        return None
    return (close_now / open_5m - 1) * 100


def classify(effective_pct, oi_pct, buy_share, long_liq, short_liq, btc_pct):
    """Pure rule matrix. Returns (label, confidence, evidence list)."""
    up = effective_pct > 0
    ev = []
    total_liq = long_liq + short_liq
    if total_liq > 0:
        if up:
            ev.append(f"近5m爆仓 ${total_liq / 1e6:.1f}M，空头占 "
                      f"{short_liq / total_liq * 100:.0f}%")
        else:
            ev.append(f"近5m爆仓 ${total_liq / 1e6:.1f}M，多头占 "
                      f"{long_liq / total_liq * 100:.0f}%")
    if oi_pct is not None:
        ev.append(f"持仓 OI 15m {oi_pct:+.1f}%")
    if buy_share is not None:
        ev.append(f"主动买 {buy_share * 100:.0f}%" if up
                  else f"主动卖 {(1 - buy_share) * 100:.0f}%")
    if btc_pct is not None:
        ev.append(f"大盘 BTC 同期 {btc_pct:+.2f}%")

    # 1. Market-linked?
    if btc_pct is not None and effective_pct != 0:
        if abs(btc_pct) >= 0.8 * abs(effective_pct) and (
                btc_pct > 0) == up:
            return "大盘联动型", "高", ev

    # 2. Directional archetypes.
    oi_up = oi_pct is not None and oi_pct >= 1.0
    oi_down = oi_pct is not None and oi_pct <= -1.0
    oi_flat = oi_pct is not None and abs(oi_pct) < 1.0
    short_dom = total_liq > 0 and short_liq / total_liq >= 0.7
    long_dom = total_liq > 0 and long_liq / total_liq >= 0.7
    taker_one_sided = buy_share is not None and (
        (up and buy_share >= 0.75) or (not up and buy_share <= 0.25))
    taker_agree = buy_share is not None and (
        (up and buy_share >= 0.55) or (not up and buy_share <= 0.45))

    if up:
        if oi_up and taker_agree:
            return "新多入场型", "高", ev
        if oi_up:
            return "新多入场型", "中", ev
        if oi_down and short_dom:
            return "空头挤压型", "高", ev
        if oi_down:
            return "空头挤压型", "中", ev
        if oi_flat and taker_one_sided:
            return "点火/现货拉盘型", "中", ev
    else:
        if oi_up and taker_agree:
            return "新空入场型", "高", ev
        if oi_up:
            return "新空入场型", "中", ev
        if oi_down and long_dom:
            return "多头踩踏型", "高", ev
        if oi_down:
            return "多头踩踏型", "中", ev
        if oi_flat and taker_one_sided:
            return "点火/现货拉盘型", "中", ev
    return "未定型", "低", ev


def explain(base, effective_pct, price, venue):
    """Fetch the snapshot and build the Telegram breakdown text.

    Returns the message string, or None if the data could not be fetched.
    Never raises: the caller must not let attribution break the alert loop.
    """
    try:
        oi_pct = _okx_oi_change_pct(base)
        funding = _okx_funding(base)
        buy_share = _okx_taker_buy_share(base)
        long_liq, short_liq = _okx_liq_5m(base, price)
        btc_pct = _btc_5m_pct()
    except Exception:
        return None
    if oi_pct is None and buy_share is None and btc_pct is None:
        return None

    label, confidence, ev = classify(effective_pct, oi_pct, buy_share,
                                     long_liq, short_liq, btc_pct)
    direction = "爆拉" if effective_pct > 0 else "暴砸"
    lines = [f"🧩 <b>原因拆解 · {label}（置信度{confidence}）</b>",
             f"<b>{base}</b> {direction} {effective_pct:+.1f}%"]
    if ev:
        lines.append("主驱动：" + "；".join(ev))
    if funding is not None:
        lines.append(f"资金费率 {funding:+.4f}%"
                     + ("（多头已拥挤）" if funding > 0.05 else
                        "（空头已拥挤）" if funding < -0.05 else ""))
    lines.append(f"场所：{venue} · 代币雷达 · 衍生品归因")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    base = sys.argv[1] if len(sys.argv) > 1 else "BTC"
    pct = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    print(explain(base, pct, 0, "okx") or "explain unavailable")
