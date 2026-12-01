#!/usr/bin/env python3
"""Replay BTW through the CURRENT live ignition logic (radar.py as of
2026-11-30 18:49, ignition-only + candle-based price gate).

Live logic being mirrored:
  stage-1  minute_vol >= max($15k, 20 x median of trailing 60 minute vols)
           and 24h quote vol >= $200k (cold-baseline 30x case does not
           apply in replay: we start with >60 candles of warm history)
  verify   burst = max-vol of last 2 completed candles; burst_vol >= 12 x
           median of preceding 58 candle vols; wick retracement <= 65%
  price    effective move = larger of (burst close/open, burst close /
           previous candle open), same direction; >= 3.0%. Fallback:
           close >= 2% and intra-candle extreme >= 3% also counts.
  limits   30-min per-symbol cooldown, max 6 pushes/hour.
Venue order mirrors live: OKX first, Bitget second (cooldown is per
symbol, so a fire on either blocks both for 30 min).

Approximation: live stage-1 minute volume comes from the rolling-24h
quote-volume difference between 60s scans; replay uses the completed
candle's quote volume directly. The two are close but not identical.
"""
import json
import statistics
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

CST = timezone(timedelta(hours=8))
CFG = {
    "ignition_min_minute_usd": 15000,
    "ignition_mult": 15,
    "ignition_min_1m_pct": 3.0,
    "ignition_floor_24h_usd": 200000,
    "ignition_cooldown_min": 30,
    "ignition_verify_mult": 12,
    "ignition_max_per_hour": 6,
}
S = requests.Session()
S.headers.update({"User-Agent": "token-radar-backtest/1.0"})


def fmt_ts(ms):
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%H:%M")


def fetch_okx(start_ms, end_ms):
    out = {}
    after = end_ms
    while after > start_ms:
        r = S.get("https://www.okx.com/api/v5/market/history-candles",
                  params={"instId": "BTW-USDT-SWAP", "bar": "1m",
                          "limit": "300", "after": str(after)}, timeout=20)
        rows = r.json().get("data") or []
        if not rows:
            break
        for x in rows:
            if x[8] != "1":
                continue
            out[int(x[0])] = (int(x[0]), float(x[1]), float(x[2]),
                              float(x[3]), float(x[4]), float(x[7]))
        nxt = min(int(x[0]) for x in rows)
        if nxt >= after:
            break
        after = nxt
        time.sleep(0.1)
    return [out[k] for k in sorted(out) if start_ms <= k <= end_ms]


def fetch_bitget(start_ms, end_ms):
    out = {}
    cur_end = end_ms
    while cur_end > start_ms:
        r = S.get("https://api.bitget.com/api/v2/mix/market/history-candles",
                  params={"symbol": "BTWUSDT", "productType": "usdt-futures",
                          "granularity": "1m", "startTime": str(start_ms),
                          "endTime": str(cur_end), "limit": "200"}, timeout=20)
        rows = r.json().get("data") or []
        if not rows:
            break
        for x in rows:
            out[int(x[0])] = (int(x[0]), float(x[1]), float(x[2]),
                              float(x[3]), float(x[4]), float(x[6]))
        nxt = min(int(x[0]) for x in rows) - 60000
        if nxt >= cur_end:
            break
        cur_end = nxt
        time.sleep(0.1)
    return [out[k] for k in sorted(out) if start_ms <= k <= end_ms]


def verify(candles_slice):
    """Exact copy of radar.py verify_ignition logic (minus the fetch)."""
    if len(candles_slice) < 62:
        return None, None, None
    prev = sorted(c[5] for c in candles_slice[:-2][-58:])
    med = prev[len(prev) // 2]
    if med <= 0:
        return None, None, None
    burst_idx = max(range(len(candles_slice) - 2, len(candles_slice)),
                    key=lambda i: candles_slice[i][5])
    burst = candles_slice[burst_idx]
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
        prev_open = candles_slice[burst_idx - 1][1]
        if prev_open > 0:
            r_2 = (c / prev_open - 1) * 100
            if abs(r_2) > abs(effective) and (r_2 > 0) == up:
                effective = r_2
    if abs(effective) < CFG["ignition_min_1m_pct"]:
        r_extreme = ((l / o - 1) if not up else (h / o - 1)) * 100
        if abs(r_close) >= 2.0 and abs(r_extreme) >= CFG["ignition_min_1m_pct"]:
            effective = r_extreme
        else:
            return None, None, None
    return mult, effective, burst


def replay(name, candles, day_start_idx):
    """Simulate live scans: at each candle close after day_start_idx,
    run stage-1 on that candle then verify on candles up to it."""
    fires = []
    last_fire_ts = -10**15
    push_ts = []
    near_misses = []
    for i in range(day_start_idx, len(candles)):
        cd = candles[i]
        if i < 60:
            continue
        trailing = [c[5] for c in candles[i - 60:i]]
        baseline = statistics.median(trailing)
        minute_vol = cd[5]
        if baseline <= 0:
            continue
        v24 = sum(c[5] for c in candles[max(0, i - 1439):i + 1])
        if v24 < CFG["ignition_floor_24h_usd"] and minute_vol < 100000:
            continue
        if minute_vol < max(CFG["ignition_min_minute_usd"],
                            CFG["ignition_mult"] * baseline):
            continue
        # stage-1 passed; this is where live would fetch candles + verify
        mult, effective, burst = verify(candles[:i + 1])
        scan_time = fmt_ts(cd[0] + 60000)
        if mult is None:
            near_misses.append((scan_time, cd, minute_vol / baseline))
            continue
        if cd[0] - last_fire_ts < CFG["ignition_cooldown_min"] * 60000:
            near_misses.append((scan_time + " (冷却中)", cd, minute_vol / baseline))
            continue
        push_ts = [t for t in push_ts if cd[0] - t < 3600_000]
        if len(push_ts) >= CFG["ignition_max_per_hour"]:
            near_misses.append((scan_time + " (小时上限)", cd, minute_vol / baseline))
            continue
        last_fire_ts = cd[0]
        push_ts.append(cd[0])
        fires.append({
            "venue": name, "scan_time": scan_time, "burst_time": fmt_ts(burst[0]),
            "price": cd[4], "effective": effective, "minute_vol": minute_vol,
            "baseline": baseline, "stage1_mult": minute_vol / baseline,
            "verify_mult": mult, "v24": v24, "burst": burst,
        })
    return fires, near_misses


def main():
    day = datetime(2026, 11, 30, 0, 0, tzinfo=CST)
    warm_start = int((day - timedelta(hours=3)).timestamp() * 1000)
    end = int(datetime.now(CST).timestamp() * 1000)
    okx = fetch_okx(warm_start, end)
    bg = fetch_bitget(warm_start, end)
    day_ms = int(day.timestamp() * 1000)
    okx_i = next(i for i, c in enumerate(okx) if c[0] >= day_ms)
    bg_i = next(i for i, c in enumerate(bg) if c[0] >= day_ms)
    print(f"OKX candles: {len(okx)} ({fmt_ts(okx[0][0])}..{fmt_ts(okx[-1][0])}), "
          f"today from idx {okx_i}")
    print(f"Bitget candles: {len(bg)} ({fmt_ts(bg[0][0])}..{fmt_ts(bg[-1][0])})")

    okx_fires, okx_nm = replay("okx", okx, okx_i)
    # Live cooldown is per-symbol across venues: Bitget can only fire
    # outside OKX's cooldown windows. Approximate by replaying Bitget
    # standalone and then dropping its fires inside an OKX cooldown.
    bg_fires, bg_nm = replay("bitget", bg, bg_i)
    okx_fire_ms = []
    for f in okx_fires:
        bt = datetime.strptime(f["burst_time"], "%H:%M").replace(
            year=2026, month=11, day=30, tzinfo=CST)
        okx_fire_ms.append(int(bt.timestamp() * 1000))
    bg_kept = []
    for f in bg_fires:
        bt = datetime.strptime(f["burst_time"], "%H:%M").replace(
            year=2026, month=11, day=30, tzinfo=CST)
        ms = int(bt.timestamp() * 1000)
        if any(0 <= ms - t < CFG["ignition_cooldown_min"] * 60000
               for t in okx_fire_ms):
            continue
        bg_kept.append(f)

    all_fires = sorted(okx_fires + bg_kept,
                       key=lambda f: f["burst_time"])
    print(f"\n===== BTW 今日点火推送轨迹（现行代码回放）: {len(all_fires)} 条 =====")
    for n, f in enumerate(all_fires, 1):
        arrow = "🔥 点火报警（爆拉）" if f["effective"] > 0 else "🔥 点火报警（暴砸）"
        print(f"\n--- 第{n}条 · 扫描 {f['scan_time']} 触发（点火根 {f['burst_time']}, {f['venue']}) ---")
        print(f"{arrow} · BTW")
        print(f"现价 {f['price']:g} · 点火根涨跌 {f['effective']:+.1f}%（K线口径）")
        print(f"点火分钟成交 ${f['minute_vol']:,.0f}，约平时中位数的 "
              f"{f['stage1_mult']:.0f} 倍（K线核验 {f['verify_mult']:.0f} 倍）")
        print(f"场所：{f['venue']} · 24h 成交额 ${f['v24'] / 1e6:.1f}M")
    print(f"\n--- 被拦下的 stage-1 候选（量够但核验/冷却未过）: "
          f"OKX {len(okx_nm)} 次, Bitget {len(bg_nm)} 次 ---")
    for t, cd, m in (okx_nm + bg_nm)[:20]:
        print(f"  {t} 价 {cd[4]:g} 量 {m:.0f}x")


if __name__ == "__main__":
    main()
