#!/usr/bin/env python3
"""Backtest for liquidity-leverage-alert: replay the LIVE thresholds
(src/config.py) over 2026-11-06..19 historical 5m data and grade every
alert by what the market did next.

Method (full text in REPORT.md):
- Replay grid is 5m bars (live bot polls 1m snapshots; thresholds are
  applied unchanged, cooldown minutes unchanged).
- Directional alerts (price_*, vol_spike): graded by a 4h race --
  SUCCESS if price first travels >= tier-15m-threshold in the alert
  direction, FAIL if it first travels >= 0.7x that against. Bars that
  touch both sides in one 5m bar are AMBIGUOUS and excluded.
- Crowding alerts (funding / ls extremes): the bet is reversal against
  the crowded side within 24h, race at the tier-1h threshold.
- Volatility alerts (oi_*, ls_shift, depth_drop, imbalance): SUCCESS
  if the max excursion within 4h (either side) reaches the tier-1h
  threshold. Baseline = the same statistic over ALL bars, so the
  report shows lift over random timing, not raw percentages alone.
- NOT backtested (no free historical data exists, verified 2026-11-21):
  liquidations + cascade (Binance discontinued its liquidation
  archive; OKX's feed is realtime-only), spread (no historical book
  spread archive), cross-exchange gap (single-exchange history).
- LS extreme adaptation: Binance's account ratio runs structurally
  higher than OKX's (BTC ~3.6 vs ~2.8), so the absolute 3.2 line is
  reported as a spam-check only; grading uses a rolling 95th/5th
  percentile of the trailing 7d (min 24h warmup) -- the honest
  exchange-relative version of the same idea.

Usage: python3 run_backtest.py   (reads data/<SYM>.csv, writes
results.json + REPORT.md next to this script)
"""
import csv
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from src import config as C          # noqa: E402

BAR_MS = 300_000
H4 = 48        # bars in 4h
H24 = 288      # bars in 24h


def load(sym):
    path = os.path.join(HERE, "data", f"{sym}.csv")
    rows = []
    with open(path) as fh:
        for r in csv.DictReader(fh):
            def num(k):
                v = r[k]
                return float(v) if v not in ("", None) else None
            rows.append({"ts": int(r["ts"]), "o": float(r["open"]),
                         "h": float(r["high"]), "l": float(r["low"]),
                         "c": float(r["close"]), "qv": float(r["qvol"]),
                         "oi": num("oi_usd"), "ls": num("ls_ratio"),
                         "fund": num("funding"), "bid1": num("bid1"),
                         "ask1": num("ask1")})
    rows.sort(key=lambda x: x["ts"])
    return rows


def chg(rows, i, field, bars):
    if i < bars:
        return None
    a, b = rows[i - bars].get(field), rows[i].get(field)
    if a is None or b is None or not a:
        return None
    return b / a - 1.0


def pctile(vals, q):
    if not vals:
        return None
    s = sorted(vals)
    return s[min(len(s) - 1, max(0, int(q * len(s))))]


SEV_RANK = {"warn": 1, "severe": 2, "cascade": 3}


class Cooldown:
    def __init__(self):
        self.last = {}  # (sym, type) -> (bar_idx, rank)

    def ok(self, sym, typ, sev, i):
        prev = self.last.get((sym, typ))
        if not prev:
            return True
        cd_bars = C.COOLDOWN_MIN[sev] * 60_000 // BAR_MS
        if i - prev[0] >= cd_bars:
            return True
        return SEV_RANK[sev] > prev[1] and i - prev[0] >= 2

    def mark(self, sym, typ, sev, i):
        self.last[(sym, typ)] = (i, SEV_RANK[sev])


def replay(sym, rows):
    """Returns raw alerts: dicts with i (bar idx), type, severity,
    direction (+1/-1/0), family (directional/crowding/volatility)."""
    tier = C.SYMBOLS[sym]
    out = []
    for i, r in enumerate(rows):
        if i < 12:
            continue
        price = r["c"]
        p5, p15, p1h = (chg(rows, i, "c", 1), chg(rows, i, "c", 3),
                        chg(rows, i, "c", 12))
        # ---- price moves (directional)
        for typ, val, thr in (("price_5m", p5, C.PRICE_MOVE[tier][0]),
                              ("price_15m", p15, C.PRICE_MOVE[tier][1]),
                              ("price_1h", p1h, C.PRICE_MOVE[tier][2])):
            if val is not None and abs(val) >= thr:
                out.append({"i": i, "type": typ, "family": "directional",
                            "direction": 1 if val > 0 else -1,
                            "severity": "severe" if abs(val) >= thr * 1.8
                            else "warn"})
        # ---- volume spike (directional, same gate as live engine)
        if i >= 21 and p5 is not None:
            prev = [rows[j]["qv"] for j in range(i - 20, i)]
            mean = sum(prev) / len(prev)
            if mean > 0:
                ratio = rows[i]["qv"] / mean
                if ratio >= C.VOL_SPIKE_WARN and \
                        abs(p5) >= C.PRICE_MOVE[tier][0] * 0.6:
                    out.append({"i": i, "type": "vol_spike",
                                "family": "directional",
                                "direction": 1 if p5 > 0 else -1,
                                "severity": "severe" if ratio >=
                                C.VOL_SPIKE_SEVERE else "warn"})
        # ---- funding (crowding)
        f = r["fund"]
        if f is not None and abs(f) >= C.FUNDING_WARN:
            out.append({"i": i, "type": "funding", "family": "crowding",
                        "direction": -1 if f > 0 else 1,
                        "severity": "severe" if abs(f) >= C.FUNDING_SEVERE
                        else "warn"})
        # ---- OI (volatility)
        oi1h, oi15 = chg(rows, i, "oi", 12), chg(rows, i, "oi", 3)
        if oi1h is not None and oi1h >= C.OI_SURGE_1H[tier]:
            out.append({"i": i, "type": "oi_surge_1h", "family": "volatility",
                        "direction": 0, "severity": "warn"})
        elif oi1h is not None and oi1h <= -C.OI_DROP_1H[tier]:
            out.append({"i": i, "type": "oi_drop_1h", "family": "volatility",
                        "direction": 0, "severity": "warn"})
        if oi15 is not None and oi15 >= C.OI_SURGE_15M[tier]:
            out.append({"i": i, "type": "oi_surge_15m",
                        "family": "volatility", "direction": 0,
                        "severity": "warn"})
        # ---- LS ratio (crowding extreme / volatility shift)
        ls = r["ls"]
        if ls is not None:
            if i >= H24:
                window = [rows[j]["ls"] for j in range(max(0, i - 2016), i)
                          if rows[j]["ls"] is not None]
                hi, lo = pctile(window, 0.95), pctile(window, 0.05)
                if hi and ls >= hi:
                    out.append({"i": i, "type": "ls_extreme",
                                "family": "crowding", "direction": -1,
                                "severity": "warn"})
                elif lo and ls <= lo:
                    out.append({"i": i, "type": "ls_extreme",
                                "family": "crowding", "direction": 1,
                                "severity": "warn"})
            ls1h = chg(rows, i, "ls", 12)
            if ls1h is not None and abs(ls1h) >= C.LS_SHIFT_1H:
                out.append({"i": i, "type": "ls_shift",
                            "family": "volatility", "direction": 0,
                            "severity": "warn"})
        # ---- depth (volatility): drop vs trailing-1h median, imbalance
        if r["bid1"] and r["ask1"]:
            depth = r["bid1"] + r["ask1"]
            samples = [rows[j]["bid1"] + rows[j]["ask1"]
                       for j in range(i - 12, i)
                       if rows[j]["bid1"] and rows[j]["ask1"]]
            if len(samples) >= 10:
                med = statistics.median(samples)
                if med > 0 and depth <= med * (1 - C.DEPTH_DROP_WARN):
                    drop = 1 - depth / med
                    out.append({"i": i, "type": "depth_drop",
                                "family": "volatility", "direction": 0,
                                "severity": "severe" if drop >=
                                C.DEPTH_DROP_SEVERE else "warn"})
            if depth >= C.IMBALANCE_MIN_DEPTH[tier]:
                ratio = r["bid1"] / r["ask1"]
                if ratio >= C.IMBALANCE_RATIO or \
                        ratio <= 1 / C.IMBALANCE_RATIO:
                    out.append({"i": i, "type": "imbalance",
                                "family": "volatility", "direction": 0,
                                "severity": "warn"})
    return out


def race(rows, i, direction, horizon, up_thr, dn_thr):
    """First-passage race from the close of bar i.
    Returns 'hit' / 'miss' / 'ambig' / None (ran out of data)."""
    p0 = rows[i]["c"]
    up_px, dn_px = p0 * (1 + up_thr), p0 * (1 - dn_thr)
    for j in range(i + 1, min(len(rows), i + 1 + horizon)):
        hit_up = rows[j]["h"] >= up_px
        hit_dn = rows[j]["l"] <= dn_px
        if hit_up and hit_dn:
            return "ambig"
        if hit_up:
            return "hit" if direction > 0 else "miss"
        if hit_dn:
            return "hit" if direction < 0 else "miss"
    return None


def max_excursion(rows, i, horizon):
    p0 = rows[i]["c"]
    seg = rows[i + 1:i + 1 + horizon]
    if not seg:
        return None
    return max(max(x["h"] for x in seg) / p0 - 1,
               1 - min(x["l"] for x in seg) / p0)


def fwd_ret(rows, i, horizon):
    if i + horizon >= len(rows):
        return None
    return rows[i + horizon]["c"] / rows[i]["c"] - 1


def grade(sym, rows, alerts):
    tier = C.SYMBOLS[sym]
    thr15, thr1h = C.PRICE_MOVE[tier][1], C.PRICE_MOVE[tier][2]
    for a in alerts:
        i = a["i"]
        a["fwd1h"] = fwd_ret(rows, i, 12)
        a["fwd4h"] = fwd_ret(rows, i, H4)
        if a["family"] == "directional":
            # favorable barrier = tier-15m threshold, adverse = 0.7x;
            # race() takes (up_thr, dn_thr), so swap for short alerts
            if a["direction"] > 0:
                a["result"] = race(rows, i, 1, H4, thr15, thr15 * 0.7)
            else:
                a["result"] = race(rows, i, -1, H4, thr15 * 0.7, thr15)
        elif a["family"] == "crowding":
            if a["direction"] < 0:   # bet on a fall
                a["result"] = race(rows, i, -1, H24, thr1h, thr1h)
            else:
                a["result"] = race(rows, i, 1, H24, thr1h, thr1h)
            a["fwd24h"] = fwd_ret(rows, i, H24)
        else:  # volatility
            exc = max_excursion(rows, i, H4)
            a["exc4h"] = exc
            a["result"] = None if exc is None else \
                ("hit" if exc >= thr1h else "miss")
    return alerts


def summarize(alerts):
    graded = [a for a in alerts if a.get("result") in ("hit", "miss")]
    hits = sum(1 for a in graded if a["result"] == "hit")
    ambig = sum(1 for a in alerts if a.get("result") == "ambig")
    dir_alerts = [a for a in alerts if a["family"] == "directional"]
    signed = [a["direction"] * a["fwd1h"] for a in dir_alerts
              if a.get("fwd1h") is not None]
    return {"n": len(alerts), "graded": len(graded), "hits": hits,
            "ambig": ambig,
            "hit_rate": (hits / len(graded)) if graded else None,
            "mean_signed_fwd1h": (sum(signed) / len(signed)) if signed
            else None}


def main():
    all_alerts = {}
    baselines = {}
    cd = Cooldown()
    for sym in C.SYMBOLS:
        rows = load(sym)
        tier = C.SYMBOLS[sym]
        raw = replay(sym, rows)
        kept = []
        for a in sorted(raw, key=lambda x: x["i"]):
            if cd.ok(sym, a["type"], a["severity"], a["i"]):
                cd.mark(sym, a["type"], a["severity"], a["i"])
                a["sym"] = sym
                kept.append(a)
        grade(sym, rows, kept)
        all_alerts[sym] = kept
        # unconditional baseline: 4h excursion + long-race hit rate
        excs, race_hits, race_n = [], 0, 0
        for i in range(12, len(rows) - H4):
            e = max_excursion(rows, i, H4)
            if e is not None:
                excs.append(e)
            r = race(rows, i, 1, H4, C.PRICE_MOVE[tier][1],
                     C.PRICE_MOVE[tier][1] * 0.7)
            if r in ("hit", "miss"):
                race_n += 1
                race_hits += r == "hit"
        baselines[sym] = {
            "vol_hit_rate": sum(1 for e in excs
                                if e >= C.PRICE_MOVE[tier][2]) / len(excs),
            "median_exc4h": statistics.median(excs),
            "long_race_hit_rate": race_hits / race_n if race_n else None}
        print(f"{sym}: {len(kept)} alerts after cooldown "
              f"(raw {len(raw)})", flush=True)

    flat = [a for v in all_alerts.values() for a in v]
    by_type, by_family = {}, {}
    for a in flat:
        by_type.setdefault(a["type"], []).append(a)
        by_family.setdefault(a["family"], []).append(a)
    results = {
        "window": "2026-11-06..2026-11-19 (14d, 5m bars)",
        "total_alerts": len(flat),
        "alerts_per_day_all_symbols": len(flat) / 14,
        "by_type": {k: summarize(v) for k, v in sorted(by_type.items())},
        "by_family": {k: summarize(v)
                      for k, v in sorted(by_family.items())},
        "by_symbol": {k: summarize(v) for k, v in all_alerts.items()},
        "baseline": {
            "vol_hit_rate": statistics.mean(
                b["vol_hit_rate"] for b in baselines.values()),
            "median_exc4h": statistics.mean(
                b["median_exc4h"] for b in baselines.values()),
            "long_race_hit_rate": statistics.mean(
                b["long_race_hit_rate"] for b in baselines.values())},
        "alerts": [{k: a.get(k) for k in
                    ("sym", "i", "type", "family", "severity", "direction",
                     "result", "fwd1h", "fwd4h", "fwd24h", "exc4h")}
                   for a in flat],
    }
    with open(os.path.join(HERE, "results.json"), "w") as fh:
        json.dump(results, fh, indent=1, ensure_ascii=False)
    print(json.dumps({k: results[k] for k in
                      ("total_alerts", "alerts_per_day_all_symbols",
                       "by_type", "by_family", "baseline")},
                     indent=1, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
