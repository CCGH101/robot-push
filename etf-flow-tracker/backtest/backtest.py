#!/usr/bin/env python3
"""Backtest for etf-flow-tracker (Phase 2). De-clustered episodes, no look-ahead.

Data: data/seed.db (etf_flow_totals final sessions only; BTC preliminary
2026-11-16 excluded because IBIT had not reported) + Binance Vision daily
closes. Forward horizons are CALENDAR days (crypto trades every day):
fwd_h = close[date+h] / close[date] - 1, sessions with incomplete forward
window are dropped per-horizon.

Hypotheses (from plan doc):
  H1  outflow streak >=5 sessions: forward returns vs baseline.
      Variant H1b: the streak-BREAK day (first inflow after >=5 outflow
      sessions) as the conservative entry candidate.
  H2  7-session cumulative flow sign flips (neg->pos / pos->neg).
  H3  BTC only: IBIT leader divergence —
      (a) rotation days: total<0 but IBIT>0;
      (b) IBIT-led outflow: total<0 and IBIT accounts for >=50% of it.
  EXT single-day |flow| extremes (>=90th / >=95th pct of |flow|), by sign.
Every result: n, mean/median forward return, win rate, baseline comparison,
and mean worst drawdown within 30d after the signal.
"""
import json
import os
import sqlite3
from statistics import mean, median

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(BASE, "data", "seed.db")
HORIZONS = [7, 30, 90]


def pct(x):
    return round(x * 100, 1)


def load(asset):
    conn = sqlite3.connect(DB)
    totals = conn.execute(
        "SELECT date, total_musd FROM etf_flow_totals WHERE asset=? AND status='final' ORDER BY date",
        (asset,)).fetchall()
    prices = {d: c for d, c in conn.execute(
        "SELECT date, close FROM prices WHERE asset=?", (asset,))}
    funds = {}
    if asset == "BTC":
        for d, t, v in conn.execute(
                "SELECT date, ticker, flow_musd FROM etf_flows_daily WHERE asset='BTC'"):
            funds.setdefault(d, {})[t] = v
    conn.close()
    return totals, prices, funds


def fwd_stats(idxs, dates, prices):
    """idxs: indices into dates list. Returns per-horizon stats + excursion30."""
    out = {}
    for h in HORIZONS:
        rets = []
        for i in idxs:
            d0 = dates[i]
            # find price h calendar days later via date arithmetic on price dict keys
            from datetime import date, timedelta
            y, m, dd = map(int, d0.split("-"))
            d1 = (date(y, m, dd) + timedelta(days=h)).isoformat()
            if d0 in prices and d1 in prices:
                rets.append(prices[d1] / prices[d0] - 1)
        out[h] = ({"n": len(rets), "mean_pct": pct(mean(rets)),
                   "median_pct": pct(median(rets)),
                   "win_pct": pct(sum(1 for r in rets if r > 0) / len(rets))}
                  if rets else {"n": 0})
    # excursion: worst drawdown within 30 calendar days (close-based approx via daily closes)
    from datetime import date, timedelta
    dds = []
    for i in idxs:
        d0 = dates[i]
        y, m, dd = map(int, d0.split("-"))
        base = prices.get(d0)
        if not base:
            continue
        worst = 0.0
        ok = False
        for k in range(1, 31):
            dk = (date(y, m, dd) + timedelta(days=k)).isoformat()
            if dk in prices:
                ok = True
                worst = min(worst, prices[dk] / base - 1)
        if ok:
            dds.append(worst)
    out["exc30"] = {"n": len(dds), "mean_worst_dd_pct": pct(mean(dds)) if dds else None}
    return out


def run_asset(asset):
    totals, prices, funds = load(asset)
    dates = [d for d, _ in totals]
    flow = [t for _, t in totals]
    n = len(dates)
    res = {"asset": asset, "sessions": n, "from": dates[0], "to": dates[-1]}

    # baseline: every session
    res["baseline"] = fwd_stats(list(range(n)), dates, prices)

    # ---- H1: streak episodes ----
    def streak_episodes(min_len, sign):
        eps, run = [], 0
        armed = True
        for i, f in enumerate(flow):
            hit = (f < 0) if sign < 0 else (f > 0)
            run = run + 1 if hit else 0
            if not hit:
                armed = True
            if hit and run >= min_len and armed:
                eps.append(i)
                armed = False
        return eps

    def streak_break_episodes(min_len):
        eps, run = [], 0
        for i, f in enumerate(flow):
            if f < 0:
                run += 1
            else:
                if run >= min_len and f > 0:
                    eps.append(i)
                run = 0
        return eps

    res["H1_outflow_streak5"] = fwd_stats(streak_episodes(5, -1), dates, prices)
    res["H1_inflow_streak5"] = fwd_stats(streak_episodes(5, +1), dates, prices)
    res["H1b_streak_break"] = fwd_stats(streak_break_episodes(5), dates, prices)
    res["H1_episodes"] = {
        "outflow5": [dates[i] for i in streak_episodes(5, -1)],
        "inflow5": [dates[i] for i in streak_episodes(5, +1)],
        "break": [dates[i] for i in streak_break_episodes(5)],
    }

    # ---- H2: cum7 flips ----
    cum7 = [sum(flow[max(0, i - 6):i + 1]) if i >= 6 else None for i in range(n)]
    flips_up, flips_dn = [], []
    for i in range(7, n):
        if cum7[i - 1] is None or cum7[i] is None:
            continue
        if cum7[i - 1] <= 0 < cum7[i]:
            flips_up.append(i)
        elif cum7[i - 1] >= 0 > cum7[i]:
            flips_dn.append(i)
    res["H2_flip_up"] = fwd_stats(flips_up, dates, prices)
    res["H2_flip_down"] = fwd_stats(flips_dn, dates, prices)
    res["H2_episodes"] = {"up": [dates[i] for i in flips_up],
                          "down": [dates[i] for i in flips_dn]}

    # ---- Extremes ----
    absflow = sorted(abs(f) for f in flow)
    def pctile(p):
        return absflow[min(n - 1, int(p * n))]
    ext = {}
    for name, thr in [("p90", pctile(0.90)), ("p95", pctile(0.95))]:
        for sname, cond in [("inflow", lambda f, t=thr: f >= t),
                            ("outflow", lambda f, t=thr: f <= -t)]:
            eps, prev = [], False
            for i, f in enumerate(flow):
                hit = cond(f)
                if hit and not prev:
                    eps.append(i)
                prev = hit
            ext[f"{name}_{sname}"] = {"thr_m": round(thr, 1),
                                      "stats": fwd_stats(eps, dates, prices),
                                      "episodes": [dates[i] for i in eps]}
    res["EXT"] = ext

    # ---- H3 (BTC only) ----
    if asset == "BTC":
        rot, led, plain_out = [], [], []
        state = {"rot": False, "led": False}
        for i, d in enumerate(dates):
            ibit = funds.get(d, {}).get("IBIT")
            tot = flow[i]
            is_rot = tot < 0 and ibit is not None and ibit > 0
            is_led = tot < 0 and ibit is not None and ibit <= 0.5 * tot
            if is_rot and not state["rot"]:
                rot.append(i)
            if is_led and not state["led"]:
                led.append(i)
            state["rot"], state["led"] = is_rot, is_led
            if tot < 0:
                plain_out.append(i)
        res["H3_rotation_ibit_pos_total_neg"] = fwd_stats(rot, dates, prices)
        res["H3_ibit_led_outflow"] = fwd_stats(led, dates, prices)
        res["H3_all_outflow_days_ref"] = fwd_stats(plain_out, dates, prices)
        res["H3_episodes"] = {"rotation": [dates[i] for i in rot],
                              "ibit_led": [dates[i] for i in led]}
    return res


def fmt(name, s, base):
    cells = []
    for h in HORIZONS:
        st = s[h]
        if st["n"]:
            b = base[h]["mean_pct"] if base[h]["n"] else 0
            cells.append(f"{h}d n={st['n']} mean {st['mean_pct']:+.1f}% (base {b:+.1f}) "
                         f"med {st['median_pct']:+.1f}% win {st['win_pct']:.0f}%")
        else:
            cells.append(f"{h}d n=0")
    exc = s.get("exc30", {})
    return f"{name}: " + " | ".join(cells) + f" | exc30 worstDD {exc.get('mean_worst_dd_pct')}%"


def main():
    out = {}
    for asset in ["BTC", "ETH"]:
        r = run_asset(asset)
        out[asset] = r
        print(f"\n===== {asset}  {r['sessions']} sessions {r['from']} -> {r['to']} =====")
        base = r["baseline"]
        print(fmt("BASELINE any-day", base, base))
        print(fmt("H1 outflow streak>=5", r["H1_outflow_streak5"], base))
        print(fmt("H1 inflow  streak>=5", r["H1_inflow_streak5"], base))
        print(fmt("H1b streak-break (first inflow after >=5 out)", r["H1b_streak_break"], base))
        print(fmt("H2 cum7 flip neg->pos", r["H2_flip_up"], base))
        print(fmt("H2 cum7 flip pos->neg", r["H2_flip_down"], base))
        for k, v in r["EXT"].items():
            print(fmt(f"EXT {k} (|flow|>={v['thr_m']}M)", v["stats"], base))
        if asset == "BTC":
            print(fmt("H3 rotation (total<0, IBIT>0)", r["H3_rotation_ibit_pos_total_neg"], base))
            print(fmt("H3 IBIT-led outflow (>=50%)", r["H3_ibit_led_outflow"], base))
            print(fmt("REF all outflow days", r["H3_all_outflow_days_ref"], base))
    with open(os.path.join(BASE, "backtest", "backtest_result.json"), "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print("\nwrote backtest/backtest_result.json")


if __name__ == "__main__":
    main()
