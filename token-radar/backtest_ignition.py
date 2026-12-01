#!/usr/bin/env python3
"""
Validate the IGNITION fast-track rule on 2026-11-29/30 Bitget 1m candles:
fire when a single 1m candle has quote volume >= MULT x trailing-60m
median AND |1m change| >= PCT AND minute volume >= MIN_USD.
30-min per-symbol cooldown (any direction). FIGHT must fire at its
ignition candle; majors should stay (near) silent.
"""
import json
import os
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta

CST = timezone(timedelta(hours=8))
START = int(datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
END = int(datetime(2026, 11, 30, 2, 35, tzinfo=timezone.utc).timestamp() * 1000)
MULT = float(os.environ.get("IG_MULT", 20))
PCT = float(os.environ.get("IG_PCT", 3.0))
MIN_USD = float(os.environ.get("IG_MINUSD", 15000))
COOLDOWN = 30 * 60000


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def fetch_candles(symbol, start, end):
    out = {}
    cur_end = end
    while cur_end > start:
        url = ("https://api.bitget.com/api/v2/mix/market/history-candles"
               f"?symbol={symbol}&productType=usdt-futures&granularity=1m"
               f"&startTime={start}&endTime={cur_end}&limit=200")
        rows = get(url).get("data") or []
        if not rows:
            break
        for r in rows:
            out[int(r[0])] = (float(r[4]), float(r[6]))
        nxt = min(int(r[0]) for r in rows) - 60000
        if nxt >= cur_end:
            break
        cur_end = nxt
        time.sleep(0.12)
    return {t: v for t, v in out.items() if start <= t <= end}


def scan(symbol, series):
    times = sorted(series)
    fires = []
    last_fire = -10**15
    for i, t in enumerate(times):
        if i < 60:
            continue
        prev = [series[times[j]][1] for j in range(i - 60, i)]
        med = statistics.median(prev)
        if med <= 0:
            continue
        vol, px = series[t][1], series[t][0]
        chg = (px / series[times[i - 1]][0] - 1) * 100
        if vol >= MULT * med and abs(chg) >= PCT and vol >= MIN_USD:
            if t - last_fire < COOLDOWN:
                continue
            last_fire = t
            fires.append((t, px, chg, vol / med, vol))
    return fires


def fmt(ms):
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%m-%d %H:%M")


def main():
    cache = json.load(open("backtest_cache.json"))
    fight = {int(k): tuple(v) for k, v in cache["fight"].items()}
    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "XRPUSDT",
               "ZECUSDT", "BLURUSDT", "EVAAUSDT", "WLFIUSDT", "BTWUSDT"]
    print(f"rule: vol >= {MULT:.0f}x trailing-60m median, |1m| >= {PCT}%, "
          f"minute >= ${MIN_USD:,.0f}, cooldown 30m")
    f = scan("FIGHTUSDT", fight)
    print(f"\nFIGHT: {len(f)} fires")
    for t, px, chg, mult, vol in f:
        print(f"  🔥 {fmt(t)} px={px:g} 1m {chg:+.1f}% 量 {mult:.0f}x ${vol:,.0f}")
    total = 0
    for sym in symbols:
        data = fetch_candles(sym, START, END)
        fires = scan(sym, data)
        total += len(fires)
        print(f"\n{sym}: {len(fires)} fires ({len(data)} candles)")
        for t, px, chg, mult, vol in fires[:6]:
            print(f"  🔥 {fmt(t)} px={px:g} 1m {chg:+.1f}% 量 {mult:.0f}x ${vol:,.0f}")
    print(f"\ncontrol total: {total} fires / {len(symbols)} symbols / ~2.1 days")


if __name__ == "__main__":
    main()
