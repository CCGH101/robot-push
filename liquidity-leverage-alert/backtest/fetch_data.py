#!/usr/bin/env python3
"""Fetch historical data for the liquidity-leverage-alert backtest.

Window: 2026-11-06 .. 2026-11-19 (14 days, the newest Binance Vision
daily archives published as of 2026-11-21; the 11-20 files 404).

Sources (all free, no key):
- Binance Vision futures daily klines 5m   -> OHLC + quote volume
- Binance Vision futures daily metrics     -> OI (USD) + long/short
  account ratio (count_long_short_ratio), 5m cadence
- Binance Vision futures daily bookDepth   -> cumulative notional at
  the -1% / +1% levels = +/-1% book depth, ~30s cadence, downsampled
  to the last print inside each 5m bar
- OKX funding-rate-history (the live bot's own exchange) -> funding

Output: backtest/data/<SYM>.csv on a unified 5m grid:
ts,open,high,low,close,qvol,oi_usd,ls_ratio,funding,bid1,ask1
Missing values are left empty (never invented); the backtest treats
empty as "rule stays silent", same as the live bot's warmup logic.
"""
import csv
import io
import json
import os
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")
VISION = "https://data.binance.vision/data/futures/um/daily"
OKX = "https://www.okx.com"
SYMBOLS = ["BTC", "ETH", "SOL", "XRP", "BNB", "DOGE",
           "ADA", "LINK", "AVAX", "SUI", "ARB", "LTC"]
DAYS = [f"2026-11-{d:02d}" for d in range(6, 20)]


def fetch_zip(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
    z = zipfile.ZipFile(io.BytesIO(raw))
    return z.read(z.namelist()[0]).decode("utf-8", "ignore").splitlines()


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def day_ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d")
               .replace(tzinfo=timezone.utc).timestamp() * 1000)


def main():
    os.makedirs(OUT, exist_ok=True)
    todo = [s for s in (sys.argv[1:] or SYMBOLS)
            if not os.path.exists(os.path.join(OUT, f"{s}.csv"))]
    print("fetching:", todo, flush=True)
    for sym in todo:
        pair = sym + "USDT"
        bars = {}     # ts -> [o,h,l,c,qvol]
        metrics = {}  # ts -> (oi_usd, ls_ratio)
        depth = {}    # 5m bucket ts -> [bid1, ask1] (last print wins)
        for day in DAYS:
            for ln in fetch_zip(f"{VISION}/klines/{pair}/5m/{pair}-5m-{day}.zip"):
                if ln.startswith("open_time"):
                    continue
                f = ln.split(",")
                bars[int(f[0])] = [float(f[1]), float(f[2]), float(f[3]),
                                   float(f[4]), float(f[7])]
            for ln in fetch_zip(f"{VISION}/metrics/{pair}/{pair}-metrics-{day}.zip"):
                if ln.startswith("create_time"):
                    continue
                f = ln.split(",")
                ts = int(datetime.strptime(f[0], "%Y-%m-%d %H:%M:%S")
                         .replace(tzinfo=timezone.utc).timestamp() * 1000)
                metrics[ts] = (float(f[3]), float(f[6]))
            for ln in fetch_zip(f"{VISION}/bookDepth/{pair}/{pair}-bookDepth-{day}.zip"):
                if ln.startswith("timestamp"):
                    continue
                f = ln.split(",")
                pct = float(f[1])
                if pct not in (-1.0, 1.0):
                    continue
                ts = int(datetime.strptime(f[0], "%Y-%m-%d %H:%M:%S")
                         .replace(tzinfo=timezone.utc).timestamp() * 1000)
                bucket = ts - ts % 300_000
                row = depth.setdefault(bucket, [None, None])
                row[0 if pct < 0 else 1] = float(f[3])
        # funding from OKX history (limit 100 covers ~33 days)
        fund = []
        d = fetch_json(f"{OKX}/api/v5/public/funding-rate-history"
                       f"?instId={sym}-USDT-SWAP&limit=100")
        for row in d.get("data") or []:
            fund.append((int(row["fundingTime"]), float(row["fundingRate"])))
        fund.sort()

        mts = sorted(metrics)
        out_path = os.path.join(OUT, f"{sym}.csv")
        n = 0
        with open(out_path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["ts", "open", "high", "low", "close", "qvol",
                        "oi_usd", "ls_ratio", "funding", "bid1", "ask1"])
            mi = fi = 0
            last_m = last_f = None
            for ts in sorted(bars):
                while mi < len(mts) and mts[mi] <= ts + 150_000:
                    last_m = metrics[mts[mi]]
                    mi += 1
                while fi < len(fund) and fund[fi][0] <= ts:
                    last_f = fund[fi][1]
                    fi += 1
                o, h, l, c, qv = bars[ts]
                dep = depth.get(ts) or [None, None]
                w.writerow([ts, o, h, l, c, qv,
                            last_m[0] if last_m else "",
                            last_m[1] if last_m else "",
                            last_f if last_f is not None else "",
                            dep[0] if dep[0] is not None else "",
                            dep[1] if dep[1] is not None else ""])
                n += 1
        print(f"{sym}: {n} bars -> {out_path}", flush=True)
    print("DONE")


if __name__ == "__main__":
    sys.exit(main())
