#!/usr/bin/env python3
"""Seed builder for etf-flow-tracker (Phase 1, run once; re-runnable).

Sources (all verified live on this VM 2026-11-17):
  - BTC per-fund daily flows: https://21btc.cc/etf/flows.csv
    (Farside Investors data redistributed as CSV; full history from
    2024-01-11. Blank cell = fund not yet reported (preliminary day),
    NOT zero. The 'total' column is the Farside published total.)
  - ETH daily TOTAL flows: a deployment-local data/eth_totals_farside.csv
    (NOT in git; when absent the builder warns and skips ETH totals) —
    transcribed 2026-11-17 from Farside's ethereum-etf-flow-all-data
    table (per-fund ETH history is not available as a machine-readable
    feed from this VM: Farside direct is Cloudflare-blocked, SoSoValue
    needs an API key). VALIDATION: sum of the 583 daily totals equals
    Farside's own cumulative Total row 11,543.8 exactly.
  - Prices: Binance Vision data-api.binance.vision daily klines
    (BTCUSDT / ETHUSDT), the verified source on this VM.

Outputs: data/btc_flows.csv (normalized long format), data/prices.csv,
data/seed.db (etf_flows_daily + prices tables).
"""
import csv
import io
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(BASE, "data")
BTC_CSV_URL = "https://21btc.cc/etf/flows.csv"
KLINE_URL = "https://data-api.binance.vision/api/v3/klines"
BTC_TICKERS = ["IBIT", "FBTC", "BITB", "ARKB", "BTCO", "EZBC", "BRRR",
               "HODL", "BTCW", "MSBT", "GBTC", "BTC"]


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 etf-flow-tracker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_btc():
    raw = http_get(BTC_CSV_URL).decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(raw)))
    out = []  # (date, ticker, flow_musd or None)
    totals = {}
    for row in rows:
        d = row["date"]
        tot = row.get("total")
        totals[d] = float(tot) if tot not in (None, "") else None
        for t in BTC_TICKERS:
            v = row.get(t)
            out.append((d, t, float(v) if v not in (None, "") else None))
    return out, totals


def fetch_prices(symbol, start="2024-01-01"):
    start_ms = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rows = []
    while True:
        url = f"{KLINE_URL}?symbol={symbol}&interval=1d&limit=1000&startTime={start_ms}"
        batch = json.loads(http_get(url))
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < 1000:
            break
        start_ms = batch[-1][0] + 86400000
    seen = {}
    for b in rows:
        d = datetime.fromtimestamp(b[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        seen[d] = {"date": d, "open": float(b[1]), "high": float(b[2]),
                   "low": float(b[3]), "close": float(b[4])}
    return [seen[k] for k in sorted(seen)]


def main():
    os.makedirs(DATA, exist_ok=True)
    btc_rows, btc_totals = fetch_btc()
    eth_path = os.path.join(DATA, "eth_totals_farside.csv")
    if os.path.exists(eth_path):
        eth = list(csv.DictReader(open(eth_path)))
    else:
        print("WARNING: eth_totals_farside.csv not found (deployment-local "
              "data, not in git); seed.db will have no ETH totals")
        eth = []
    eth_totals = {r["date"]: float(r["total_m"]) for r in eth}

    db = os.path.join(DATA, "seed.db")
    if os.path.exists(db):
        os.remove(db)
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE etf_flows_daily(
        date TEXT, asset TEXT, ticker TEXT, flow_musd REAL,
        PRIMARY KEY(date, asset, ticker))""")
    conn.execute("""CREATE TABLE etf_flow_totals(
        date TEXT, asset TEXT, total_musd REAL, status TEXT,
        PRIMARY KEY(date, asset))""")
    conn.execute("""CREATE TABLE prices(
        date TEXT, asset TEXT, open REAL, high REAL, low REAL, close REAL,
        PRIMARY KEY(date, asset))""")

    for d, t, v in btc_rows:
        if v is not None:
            conn.execute("INSERT OR REPLACE INTO etf_flows_daily VALUES (?,?,?,?)",
                         (d, "BTC", t, v))
    for d, tot in sorted(btc_totals.items()):
        if tot is None:
            continue
        # preliminary if any major fund blank that day
        blank = any(v is None and t in ("IBIT",) for dd, t, v in btc_rows if dd == d)
        conn.execute("INSERT OR REPLACE INTO etf_flow_totals VALUES (?,?,?,?)",
                     (d, "BTC", tot, "preliminary" if blank else "final"))
    for d, tot in sorted(eth_totals.items()):
        conn.execute("INSERT OR REPLACE INTO etf_flow_totals VALUES (?,?,?,?)",
                     (d, "ETH", tot, "final"))

    price_counts = {}
    with open(os.path.join(DATA, "prices.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "asset", "open", "high", "low", "close"])
        for asset, sym in [("BTC", "BTCUSDT"), ("ETH", "ETHUSDT")]:
            candles = fetch_prices(sym)
            price_counts[asset] = (len(candles), candles[0]["date"], candles[-1]["date"])
            for c in candles:
                conn.execute("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?,?)",
                             (c["date"], asset, c["open"], c["high"], c["low"], c["close"]))
                w.writerow([c["date"], asset, c["open"], c["high"], c["low"], c["close"]])
    conn.commit()

    # ---- validation / spot checks ----
    btc_dates = sorted(btc_totals)
    print(f"BTC totals: {len(btc_dates)} sessions {btc_dates[0]} -> {btc_dates[-1]}")
    print(f"BTC per-fund rows: {sum(1 for _,_,v in btc_rows if v is not None)}")
    print(f"ETH totals: {len(eth_totals)} sessions {min(eth_totals)} -> {max(eth_totals)}")
    print(f"ETH sum: {round(sum(eth_totals.values()),1)} (Farside Total row: 11543.8)")
    chk = conn.execute("SELECT total_musd FROM etf_flow_totals WHERE date='2026-11-13' AND asset='BTC'").fetchone()
    ibit = conn.execute("SELECT flow_musd FROM etf_flows_daily WHERE date='2026-11-13' AND ticker='IBIT'").fetchone()
    print(f"SPOT 2026-11-13 BTC total={chk[0]} (expect -185.4), IBIT={ibit[0]} (expect -143.5)")
    first = conn.execute("SELECT total_musd FROM etf_flow_totals WHERE date='2024-01-11' AND asset='BTC'").fetchone()
    print(f"SPOT 2024-01-11 BTC total={first[0]} (expect 655.3)")
    big = max(((tot, d) for d, tot in btc_totals.items() if tot is not None and d.startswith('2024-11')))
    print(f"SPOT biggest Nov-2024 BTC day: {big[1]} total={big[0]}M (expect ~+1.4B post-election)")
    cum_ibit = conn.execute("SELECT SUM(flow_musd) FROM etf_flows_daily WHERE ticker='IBIT'").fetchone()[0]
    print(f"IBIT cumulative: {round(cum_ibit,1)}M (Farside/CoinBoss ~ +64.19B thru 11-13 final)")
    for a, (n, d0, d1) in price_counts.items():
        print(f"prices {a}: {n} rows {d0} -> {d1}")
    conn.close()
    print("seed.db written:", db)


if __name__ == "__main__":
    main()
