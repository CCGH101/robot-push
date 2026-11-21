#!/usr/bin/env python3
"""Selfcheck for liquidity-leverage-alert (v2 scope: BTC/ETH only).

Part 1 (live): every data source must answer and both configured
symbols must exist on OKX with a known contract value.
Part 2 (offline replay): synthetic snapshots must trigger each kept
alert family exactly, quiet data must trigger nothing, and the wall
state machine must walk its full lifecycle (candidate -> new ->
approach -> removed; eaten walls stay silent).

Run from the project root:  python3 tests/selfcheck.py
Exits non-zero on any failure.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import config as C          # noqa: E402
from src import engine, sources      # noqa: E402
from src.monitor import WallTracker, depth_from_book, parse_vol  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"{'OK ' if cond else 'FAIL'} {name} {detail}")
    if not cond:
        failures.append(name)


# ------------------------------------------------------------- live sources
ctvals = sources.safe(sources.instruments, {})
check("okx instruments", len(ctvals) > 100, f"({len(ctvals)})")
for sym in C.SYMBOLS:
    check(f"ctVal {sym}", C.inst_id(sym) in ctvals,
          f"({ctvals.get(C.inst_id(sym))})")
tickers = sources.safe(sources.tickers, {})
check("okx tickers", all(C.inst_id(s) in tickers for s in C.SYMBOLS))
ois = sources.safe(sources.open_interest, {})
check("okx open interest", all(C.inst_id(s) in ois for s in C.SYMBOLS))
book = sources.safe(lambda: sources.books(C.inst_id("BTC")))
check("okx book BTC", bool(book and book.get("bids")))
if book:
    sp, b1, a1, d1 = depth_from_book(book, ctvals[C.inst_id("BTC")])
    check("depth calc", sp is not None and d1 > 0,
          f"(spread={sp:.2f}bp depth1=${d1:,.0f})")
groups = sources.safe(lambda: sources.liquidations("BTC"))
check("okx liquidations BTC", groups is not None,
      f"({len(groups or [])} groups)")
pr = sources.safe(lambda: sources.pos_ratio(C.inst_id("BTC")))
check("okx top-trader POS ratio BTC", pr is not None and 0.2 < pr < 5,
      f"(ratio={pr}, long share={pr / (1 + pr) * 100:.1f}%)" if pr else "")
check("okx top-trader acct ratio BTC",
      sources.safe(lambda: sources.acct_ratio_top(C.inst_id("BTC")))
      is not None)
tb = sources.safe(lambda: sources.taker_buy_share("BTC"))
check("okx taker buy share BTC", tb is not None and 0 <= tb <= 1,
      f"({tb})")
candles = sources.safe(lambda: sources.candles(C.inst_id("BTC")))
check("okx candles BTC", bool(candles) and parse_vol(candles) is not None)

# ---------------------------------------------------------- offline replay
NOW = 1_700_000_000.0


def hist_flat(price=100.0, oi=1e9, share=0.47, minutes=300):
    return [{"ts": NOW - (minutes - i) * 60, "price": price, "oi_usd": oi,
             "pos_share": share}
            for i in range(minutes)]


def types_of(alerts):
    return sorted(a["type"] for a in alerts)


base_cur = {"ts": NOW, "symbol": "BTC", "price": 100.0, "oi_usd": 1e9,
            "pos_ratio": 0.887, "pos_share": 0.47, "acct_top": 2.09,
            "taker_buy": 0.52}
no_liq = {"liq5_long": 0, "liq5_short": 0, "liq15_long": 0,
          "liq15_short": 0, "single_max": 0, "single_side": ""}

quiet = engine.evaluate("BTC", dict(base_cur), hist_flat(), no_liq, None, NOW)
check("replay quiet = no alerts", quiet == [], f"({types_of(quiet)})")

liq = dict(no_liq, liq5_long=6e6, liq5_short=1e6, liq15_long=8e6,
           liq15_short=1e6, single_max=2e6, single_side="long")
a = engine.evaluate("BTC", dict(base_cur), hist_flat(), liq, None, NOW)
check("replay liq 5m + single",
      types_of(a) == ["liq_5m", "liq_single"], f"({types_of(a)})")

# cascade: liq15 >= 15M*1.5, price -2.5% in 15m, OI -4% in 15m
h = hist_flat()
cur = dict(base_cur, price=97.5, oi_usd=0.96e9)
liq = dict(no_liq, liq5_long=10e6, liq15_long=24e6)
a = engine.evaluate("BTC", cur, h, liq, None, NOW)
check("replay cascade fires", "cascade" in types_of(a), f"({types_of(a)})")

cur = dict(base_cur, price=98.0)
a = engine.evaluate("BTC", cur, hist_flat(), no_liq, None, NOW)
check("replay price_15m", "price_15m" in types_of(a), f"({types_of(a)})")

cur = dict(base_cur, oi_usd=1.09e9)
a = engine.evaluate("BTC", cur, hist_flat(), no_liq, None, NOW)
check("replay oi surge", "oi_surge_1h" in types_of(a), f"({types_of(a)})")

# pos extreme: long share 55% (outside the 45-48% observed band)
cur = dict(base_cur, pos_share=0.55, pos_ratio=1.222)
a = engine.evaluate("BTC", cur, hist_flat(), no_liq, None, NOW)
check("replay pos extreme", types_of(a) == ["pos_extreme"],
      f"({types_of(a)})")

# pos shift: flat 47% history, now 48.5% (+1.5pt in 1h) -- no extreme
cur = dict(base_cur, pos_share=0.485, pos_ratio=0.942)
a = engine.evaluate("BTC", cur, hist_flat(), no_liq, None, NOW)
check("replay pos shift", types_of(a) == ["pos_shift"], f"({types_of(a)})")

a = engine.evaluate("BTC", dict(base_cur), hist_flat(), no_liq,
                    (9e6, 2e6), NOW)
check("replay vol needs price", "vol_spike" not in types_of(a),
      f"({types_of(a)})")
cur = dict(base_cur, price=101.0)
a = engine.evaluate("BTC", cur, hist_flat(), no_liq, (9e6, 2e6), NOW)
check("replay vol spike", "vol_spike" in types_of(a), f"({types_of(a)})")

# ------------------------------------------------------------- wall machine
# BTC book: side total $10M; a $3M level at 99.0 (30% share) = wall.
wt = WallTracker()
lv = [(99.5, 1e6), (99.0, 3e6), (98.5, 1e6)]
a1 = wt.update("BTC", "bid", lv, 100.0, 1)
check("wall poll1 = candidate only", a1 == [], f"({types_of(a1)})")
a2 = wt.update("BTC", "bid", lv, 100.0, 2)
check("wall poll2 = new wall", types_of(a2) == ["wall_new_bid"],
      f"({types_of(a2)})")
a3 = wt.update("BTC", "bid", lv, 99.2, 3)  # price within 0.25% of 99.0
check("wall approach fires once", types_of(a3) == ["wall_approach_bid"],
      f"({types_of(a3)})")
a4 = wt.update("BTC", "bid", lv, 99.2, 4)
check("wall approach not repeated", a4 == [], f"({types_of(a4)})")
lv_small = [(99.5, 1e6), (99.0, 0.5e6), (98.5, 1e6)]  # wall shrunk <30%
a5 = wt.update("BTC", "bid", lv_small, 99.2, 5)
check("wall shrink poll1 = silent", a5 == [], f"({types_of(a5)})")
a6 = wt.update("BTC", "bid", lv_small, 99.2, 6)
check("wall removed fires", types_of(a6) == ["wall_gone_bid"],
      f"({types_of(a6)})")

# eaten wall: price trades through the level as it vanishes -> silent
wt2 = WallTracker()
book_ask = [(101.0, 3e6), (101.5, 1e6), (102.0, 1e6)]
wt2.update("BTC", "ask", book_ask, 100.0, 1)
a = wt2.update("BTC", "ask", book_ask, 100.0, 2)
check("wall ask new", types_of(a) == ["wall_new_ask"], f"({types_of(a)})")
wt2.update("BTC", "ask", [(101.5, 1e6), (102.0, 1e6)], 100.6, 3)
a = wt2.update("BTC", "ask", [(101.5, 1e6), (102.0, 1e6)], 101.4, 4)
check("wall eaten = silent", a == [], f"({types_of(a)})")

# thin level below the USD floor never becomes a wall
wt3 = WallTracker()
small = [(99.0, 0.9e6), (99.5, 0.6e6)]
wt3.update("BTC", "bid", small, 100.0, 1)
a = wt3.update("BTC", "bid", small, 100.0, 2)
check("wall below floor ignored", a == [], f"({types_of(a)})")

print()
if failures:
    print(f"SELFCHECK FAILED: {failures}")
    sys.exit(1)
print("SELFCHECK PASSED")
