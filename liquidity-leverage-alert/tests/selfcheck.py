#!/usr/bin/env python3
"""Selfcheck for liquidity-leverage-alert (v2 scope: BTC/ETH only;
source layer v3: OKX per-symbol + Hyperliquid + Deribit failover).

Part 1 (live): every source in the production chains must answer
and parse; the deleted OKX bulk endpoints must stay deleted.
Part 2 (unit): price resolver (cross-check / outlier rejection) and
OI-history masking (no cross-source OI comparison).
Part 3 (offline replay): synthetic snapshots must trigger each kept
alert family exactly, quiet data must trigger nothing, and the wall
state machine must walk its full lifecycle (candidate -> new ->
approach -> removed; eaten walls stay silent; book-source reset).

Run from the project root:  python3 tests/selfcheck.py
Exits non-zero on any failure.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import config as C          # noqa: E402
from src import engine, sources      # noqa: E402
from src.monitor import (WallTracker, book_stats, filter_levels,  # noqa: E402
                         mask_oi_hist, parse_vol)

failures = []


def check(name, cond, detail=""):
    print(f"{'OK ' if cond else 'FAIL'} {name} {detail}")
    if not cond:
        failures.append(name)


# ------------------------------------------------------------- live sources
# The unstable bulk endpoints must NOT come back.
for gone in ("tickers", "open_interest", "instruments", "books"):
    check(f"bulk/legacy fetcher '{gone}' deleted",
          not hasattr(sources, gone))

ctvals = {}
for sym in C.SYMBOLS:
    v = sources.safe(lambda: sources.ctval(C.inst_id(sym)))
    check(f"okx ctVal {sym} (single)", v is not None and v > 0, f"({v})")
    if v:
        ctvals[C.inst_id(sym)] = v

tick = sources.safe(lambda: sources.okx_ticker(C.inst_id("BTC")))
check("okx single ticker BTC", bool(tick and tick["price"] > 0),
      f"({tick})")
oi = sources.safe(lambda: sources.okx_oi_usd(C.inst_id("BTC")))
check("okx single OI BTC", oi is not None and oi > 1e8, f"({oi})")
book = sources.safe(lambda: sources.okx_book(
    C.inst_id("BTC"), ctvals.get(C.inst_id("BTC"), 0.01)))
check("okx book BTC (normalised)", bool(book and book["bids"]))
if book:
    sp, b1, a1, d1 = book_stats(book["bids"], book["asks"])
    check("okx depth calc", sp is not None and d1 > 0,
          f"(spread={sp:.2f}bp depth1=${d1:,.0f})")
    check("okx book USD sanity", 0 < book["bids"][0][1] < 1e8,
          f"(best bid level ${book['bids'][0][1]:,.0f})")

hl = sources.safe(sources.hl_ctxs, {})
check("hyperliquid ctxs", all(s in hl for s in C.SYMBOLS),
      f"({ {k: round(v['oi_usd'] / 1e9, 2) for k, v in hl.items()} } B OI)")
if tick and "BTC" in hl:
    dev = abs(hl["BTC"]["mark"] / tick["price"] - 1)
    check("HL vs OKX BTC price dev < 0.5%", dev < 0.005, f"({dev * 100:.3f}%)")
hlb = sources.safe(lambda: sources.hl_book("BTC"))
check("hyperliquid book BTC", bool(hlb and hlb["bids"] and hlb["asks"]))
hlv = sources.safe(lambda: sources.hl_vol("BTC"))
check("hyperliquid vol BTC", bool(hlv and hlv[1] > 0), f"({hlv})")

dbk = sources.safe(lambda: sources.deribit_book("BTC"))
check("deribit book BTC", bool(dbk and dbk["bids"] and dbk["last"] > 0))
if dbk:
    check("deribit OI is USD scale", 1e8 < dbk["oi_usd"] < 1e11,
          f"(${dbk['oi_usd']:,.0f})")
    check("deribit book USD sanity", 0 < dbk["bids"][0][1] < 1e8,
          f"(best bid level ${dbk['bids'][0][1]:,.0f})")
    if tick:
        dev = abs(dbk["last"] / tick["price"] - 1)
        check("Deribit vs OKX BTC price dev < 0.5%", dev < 0.005,
              f"({dev * 100:.3f}%)")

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

# ------------------------------------------------- unit: failover helpers
p, used, dev = sources.resolve_price(
    [("okx", 100.0), ("hyperliquid", 100.2), ("deribit", 99.9)])
check("resolver keeps healthy primary", p == 100.0 and used == "okx",
      f"({p}, {used})")
p, used, dev = sources.resolve_price(
    [("okx", 110.0), ("hyperliquid", 100.2), ("deribit", 99.9)])
check("resolver rejects outlier primary", used == "median" and p == 100.2,
      f"({p}, {used})")
p, used, dev = sources.resolve_price([("hyperliquid", 100.2)])
check("resolver single backup", p == 100.2 and used == "hyperliquid")
p, used, dev = sources.resolve_price([])
check("resolver empty", p is None and used is None)

hist = [{"ts": 1, "price": 100.0, "oi_usd": 1e9, "oi_src": "okx"},
        {"ts": 2, "price": 100.0, "oi_usd": 2e9, "oi_src": "hyperliquid"},
        {"ts": 3, "price": 100.0, "oi_usd": None, "oi_src": None}]
masked = mask_oi_hist(hist, "okx")
check("oi mask keeps same-source", masked[0]["oi_usd"] == 1e9)
check("oi mask blanks other-source", masked[1]["oi_usd"] is None)
check("oi mask leaves price alone", masked[1]["price"] == 100.0)
check("oi mask does not mutate input", hist[1]["oi_usd"] == 2e9)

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

# book-source switch reset: tracked walls for the symbol are dropped,
# other symbols untouched (monitor calls this on failover)
wt4 = WallTracker()
wt4.update("BTC", "bid", lv, 100.0, 1)
wt4.update("BTC", "bid", lv, 100.0, 2)
wt4.update("ETH", "bid", [(99.0, 3e6), (99.5, 1e6)], 100.0, 2)
wt4.reset_symbol("BTC")
check("wall reset drops symbol state",
      not any(k[0] == "BTC" for k in wt4.walls)
      and any(k[0] == "ETH" for k in wt4.cand))

# normalised-book helpers on a synthetic two-source-shaped book
sp, b1, a1, d1 = book_stats([(100.0, 5e5), (99.5, 5e5)],
                            [(100.5, 4e5), (101.0, 4e5)])
check("book_stats synthetic", sp is not None and d1 == 1.8e6,
      f"(depth1={d1})")
_mid, bl, al = filter_levels([(100.0, 1e5), (98.0, 1e5)],
                             [(100.5, 1e5), (103.0, 1e5)])
check("filter_levels drops >1% levels", len(bl) == 1 and len(al) == 1)

print()
if failures:
    print(f"SELFCHECK FAILED: {failures}")
    sys.exit(1)
print("SELFCHECK PASSED")
