#!/usr/bin/env python3
"""Liquidity / leverage / liquidation / price-volume alerter.

Resident poller (60s) over BTC/ETH perpetuals (scope v2, Anthony's
redesign 2026-11-21; source layer v3, 2026-11-21 evening), pushing
Telegram alerts in four tracks:

  流动性 liquidity   order-book WALLS only: a single price level
                     holding >= $1.5M (BTC) / $1.0M (ETH) and >= 20%
                     of its side's +/-1% depth, tracked as a state
                     machine -- new wall (seen in 2 straight polls),
                     wall removed (shrunk below 30% of peak for 2
                     straight polls without price trading through
                     it), price approaching (within 0.25%).
  杠杆 leverage      OI surges/drops, plus long/short POSITION-VALUE
                     comparison: OKX top-trader position ratio (top
                     5% by position value, long notional / short
                     notional -- the CoinGlass 多空额口径). Extremes
                     and 1h/4h shifts of the long share alert; the
                     top-trader account ratio and taker buy/sell
                     notional share ride along as cross-checks.
  强平 liquidations  REAL filled liquidation orders from OKX's public
                     feed: 5m/15m window totals, single whale prints,
                     and the cascade combo (liq spike + price move +
                     OI drop in the same 15m)
  价量 price-volume  5m/15m/1h price shocks, closed-5m-candle volume
                     spikes vs the previous 20 candles

Sources (v3, see src/sources.py header for the full probe table):
v2 depended on OKX's two BULK endpoints (all-SWAP tickers / OI),
whose large responses the egress proxy truncates -- ~30% success
over the 30 min before the swap, plus a 40-min blind window earlier
that day. Bulk is deleted. Price / book / OI / candles now run on
per-symbol small packets with cross-exchange failover
OKX -> Hyperliquid -> Deribit and a median cross-check on price.
Liquidations and the position-value LS ratio stay on OKX
per-symbol endpoints (probe 5/5; no free equivalent exists --
Binance fapi is still HTTP 451 and Bybit 403, both re-confirmed
2026-11-21; CoinGlass's official API needs a paid key), decoupled
so their failure degrades only their own track.

Rules live in src/config.py, snapshot evaluation in src/engine.py
(pure), wall state machine below. Dedup: per (symbol, alert type)
cooldown 45m warn / 90m severe / 120m cascade; a severity escalation
may re-push after 10m. Warmup honesty: rules that need local history
(OI change, pos-ratio shift, price change vs 1h ago) stay silent
until enough snapshots exist -- the first poll seeds, it does not
guess.

Usage:
  python3 -m src.monitor                 # resident loop (systemd)
  python3 -m src.monitor --once          # one poll, exit
  python3 -m src.monitor --once --dry-run
  python3 -m src.monitor --status        # snapshot table, no push
  python3 -m src.monitor --test-push     # one sample Telegram message
Stdlib only. Telegram credentials from ../.env (never committed).
"""
import hashlib
import json
import os
import sqlite3
import sys
import time

from . import config as C
from . import engine
from . import sources
from .common import now_cst, log, load_env, send_telegram

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")
SEV_EMOJI = {"warn": "🟡", "severe": "🔴", "cascade": "🚨"}


# --------------------------------------------------------------------- DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS snapshots(
        ts REAL, symbol TEXT, price REAL, oi_usd REAL, funding REAL,
        ls_ratio REAL, spread_bps REAL, bid1_usd REAL, ask1_usd REAL,
        depth1_usd REAL, hl_mark REAL,
        PRIMARY KEY(ts, symbol))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS liq_events(
        key TEXT PRIMARY KEY, ts REAL, symbol TEXT, pos_side TEXT,
        usd REAL, bk_px REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alerts_sent(
        key TEXT PRIMARY KEY, last_ts REAL, sev_rank INT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, source TEXT, ok INT, detail TEXT)""")
    # v2 migration: position-value LS columns (old ls_ratio / funding /
    # hl_mark columns stay in place, unused, for the v1 history rows)
    # v3 migration: oi_src tags which exchange an OI value came from;
    # pre-v3 rows are all OKX bulk, which is the same series family as
    # the v3 OKX single endpoint, so they are backfilled 'okx'.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)")}
    for col in ("pos_share REAL", "acct_top REAL", "taker_buy REAL",
                "oi_src TEXT"):
        if col.split()[0] not in cols:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {col}")
    conn.execute("UPDATE snapshots SET oi_src='okx' WHERE oi_src IS NULL")
    conn.commit()
    return conn


def fetch_log(conn, source, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), source, 1 if ok else 0,
                  str(detail)[:300]))
    conn.commit()


# ------------------------------------------------------------------ helpers
def book_stats(bids, asks):
    """(spread_bps, bid1, ask1, depth1) in USD from NORMALISED
    (price, usd) levels (sources.py already applied each exchange's
    unit conversion: OKX contracts x ctVal, Hyperliquid coin size,
    Deribit USD amounts)."""
    if not bids or not asks:
        return None, None, None, None
    mid = (bids[0][0] + asks[0][0]) / 2
    spread = (asks[0][0] - bids[0][0]) / mid * 10000 if mid else None
    bid1 = sum(u for p, u in bids if p >= mid * 0.99)
    ask1 = sum(u for p, u in asks if p <= mid * 1.01)
    return spread, bid1, ask1, bid1 + ask1


def filter_levels(bids, asks):
    """(mid, bids, asks) restricted to +/-1% of mid, levels already
    normalised to (price, usd), best-first order preserved."""
    if not bids or not asks:
        return None, [], []
    mid = (bids[0][0] + asks[0][0]) / 2
    return (mid,
            [(p, u) for p, u in bids if p >= mid * 0.99],
            [(p, u) for p, u in asks if p <= mid * 1.01])


def mask_oi_hist(hist, oi_src):
    """Copies of hist with oi_usd blanked wherever the row's OI came
    from a DIFFERENT exchange than the current snapshot. Absolute OI
    differs per exchange, so a cross-source comparison would fake a
    surge/drop; blanked rows are skipped by the engine's warmup
    logic exactly like missing data. Price/pos fields pass through
    untouched (price is cross-checked to <0.5% before storage)."""
    out = []
    for h in hist:
        h = dict(h)
        if h.get("oi_src") != oi_src:
            h["oi_usd"] = None
        out.append(h)
    return out


class WallTracker:
    """Stateful liquidity-wall tracker (one instance per process).

    A wall is a single price level inside +/-1% holding at least
    WALL_MIN_USD and WALL_MIN_SHARE of its side's +/-1% depth.
    Lifecycle: candidate (1st poll) -> tracked (2nd straight poll,
    fires wall_new) -> approached (price within WALL_APPROACH, fires
    once) -> gone (level below WALL_GONE_DROP of peak for
    WALL_GONE_POLLS straight polls: fires wall_gone UNLESS price
    traded through the level, which means it was eaten, not pulled).
    State is in-memory: a restart re-detects live walls as new within
    two polls, which is honest (they are new to this process)."""

    def __init__(self):
        self.cand = {}   # (sym, side, price) -> poll_no first seen
        self.walls = {}  # (sym, side, price) -> {peak, usd, approached, gone}

    def _key(self, symbol, side, price):
        return (symbol, side, round(price, 8))

    def reset_symbol(self, symbol):
        """Drop all state for one symbol. Called when the BOOK SOURCE
        switches exchange: a different venue's book is a different
        book, so carrying walls across would fake removals/new walls.
        Live walls on the new source re-detect within two polls."""
        self.cand = {k: v for k, v in self.cand.items() if k[0] != symbol}
        self.walls = {k: v for k, v in self.walls.items() if k[0] != symbol}

    def update(self, symbol, side, levels, price, poll_no,
               source_label="OKX 永续盘口"):
        """levels: [(price, usd)] for one side within +/-1%.
        Returns alert dicts (category 流动性). source_label names the
        exchange whose book produced these levels (alerts must say
        which venue's wall they describe)."""
        out = []
        side_total = sum(u for _p, u in levels) or 1.0
        by_price = {round(p, 8): u for p, u in levels}
        min_usd = C.WALL_MIN_USD[symbol]
        side_cn = "买" if side == "bid" else "卖"

        # --- new walls: qualify, persist, promote
        for p, u in levels:
            if u < min_usd or u < C.WALL_MIN_SHARE * side_total:
                continue
            key = self._key(symbol, side, p)
            if key in self.walls:
                w = self.walls[key]
                w["peak"] = max(w["peak"], u)
                w["usd"] = u
                w["gone"] = 0
            elif self.cand.get(key) is not None and \
                    poll_no - self.cand[key] < C.WALL_PERSIST_POLLS:
                self.walls[key] = {"peak": u, "usd": u,
                                   "approached": False, "gone": 0}
                del self.cand[key]
                sev = "severe" if u >= 2.5 * min_usd else "warn"
                out.append(engine._alert(
                    symbol, "流动性", f"wall_new_{side}", sev,
                    f"新{side_cn}墙 {engine.fmt_usd(u)} @ "
                    f"{engine.fmt_price(p)}",
                    f"单档挂单占{side_cn}侧±1%深度的 "
                    f"{u / side_total * 100:.0f}%（{side_cn}侧共 "
                    f"{engine.fmt_usd(side_total)}），距现价 "
                    f"{abs(p / price - 1) * 100:.2f}%（{source_label}）"))
            else:
                self.cand[key] = poll_no
        # prune candidates not re-seen this poll (persistence broken)
        seen = {self._key(symbol, side, p) for p, u in levels
                if u >= min_usd}
        for key in [k for k, pn in self.cand.items()
                    if k[0] == symbol and k[1] == side
                    and pn < poll_no and k not in seen]:
            del self.cand[key]

        # --- tracked walls: approach + removal
        for key in [k for k in self.walls
                    if k[0] == symbol and k[1] == side]:
            w = self.walls[key]
            p = key[2]
            cur_usd = by_price.get(key[2], 0.0)
            if cur_usd >= C.WALL_GONE_DROP * w["peak"]:
                w["gone"] = 0
                w["usd"] = cur_usd
                if not w["approached"]:
                    near = (price <= p * (1 + C.WALL_APPROACH)
                            if side == "bid"
                            else price >= p * (1 - C.WALL_APPROACH))
                    if near:
                        w["approached"] = True
                        out.append(engine._alert(
                            symbol, "流动性", f"wall_approach_{side}",
                            "warn",
                            f"价格逼近{side_cn}墙 @ {engine.fmt_price(p)}",
                            f"现价 {engine.fmt_price(price)} 距"
                            f"{side_cn}墙（{engine.fmt_usd(w['peak'])}）"
                            f"仅 {abs(price / p - 1) * 100:.2f}%"
                            f"（{source_label}）"))
            else:
                w["gone"] += 1
                if w["gone"] >= C.WALL_GONE_POLLS:
                    crossed = (price < p if side == "bid"
                               else price > p)
                    if not crossed:
                        sev = "severe" if w["peak"] >= 2 * min_usd \
                            else "warn"
                        out.append(engine._alert(
                            symbol, "流动性", f"wall_gone_{side}", sev,
                            f"{side_cn}墙撤除 @ {engine.fmt_price(p)}",
                            f"原挂单峰值 {engine.fmt_usd(w['peak'])}，"
                            f"现仅剩 {engine.fmt_usd(cur_usd)}，且价格"
                            f"未触及该价位——挂单被主动撤走，不是被吃掉"
                            f"（{source_label}）"))
                    del self.walls[key]
        return out


def liq_windows(conn, symbol, now):
    def agg(secs):
        row = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN pos_side='long' THEN usd END),0),"
            " COALESCE(SUM(CASE WHEN pos_side='short' THEN usd END),0)"
            " FROM liq_events WHERE symbol=? AND ts>=?",
            (symbol, now - secs)).fetchone()
        return row[0], row[1]
    l5, s5 = agg(300)
    l15, s15 = agg(900)
    row = conn.execute(
        "SELECT usd, pos_side FROM liq_events WHERE symbol=? AND ts>=?"
        " ORDER BY usd DESC LIMIT 1", (symbol, now - 300)).fetchone()
    return {"liq5_long": l5, "liq5_short": s5,
            "liq15_long": l15, "liq15_short": s15,
            "single_max": row[0] if row else 0.0,
            "single_side": row[1] if row else ""}


def store_liquidations(conn, symbol, groups, ctvals):
    """Insert new filled liquidation orders; returns count of new rows."""
    inst = C.inst_id(symbol)
    ctval = ctvals.get(inst)
    if ctval is None:
        return 0
    new = 0
    for group in groups or []:
        gid = group.get("instId") or inst
        if gid != inst:
            continue
        for d in group.get("details") or []:
            try:
                bk = float(d["bkPx"])
                sz = float(d["sz"])
                ts = float(d.get("ts") or d.get("time")) / 1000.0
            except (KeyError, ValueError, TypeError):
                continue
            raw = f"{inst}|{d.get('ts')}|{bk}|{sz}|{d.get('posSide')}|{d.get('side')}"
            key = hashlib.sha256(raw.encode()).hexdigest()
            cur = conn.execute(
                "INSERT OR IGNORE INTO liq_events VALUES (?,?,?,?,?,?)",
                (key, ts, symbol, d.get("posSide") or "", bk * sz * ctval, bk))
            new += cur.rowcount
    conn.commit()
    return new


def cooldown_ok(conn, alert, now):
    key = f"{alert['symbol']}:{alert['type']}"
    row = conn.execute("SELECT last_ts, sev_rank FROM alerts_sent WHERE key=?",
                       (key,)).fetchone()
    if not row:
        return True
    rank = engine.SEV_RANK[alert["severity"]]
    cd = C.COOLDOWN_MIN[alert["severity"]] * 60
    if now - row[0] >= cd:
        return True
    # escalation may break a warn cooldown early, never instantly
    return rank > row[1] and now - row[0] >= 600


def mark_sent(conn, alert, now):
    conn.execute("INSERT OR REPLACE INTO alerts_sent VALUES (?,?,?)",
                 (f"{alert['symbol']}:{alert['type']}", now,
                  engine.SEV_RANK[alert["severity"]]))
    conn.commit()


def format_message(alerts, prices):
    head = "🚨 市场微观结构预警" if any(
        a["severity"] == "cascade" for a in alerts) else "⚠️ 市场微观结构预警"
    lines = [f"{head} · {now_cst().strftime('%m-%d %H:%M CST')}"]
    for a in alerts:
        lines.append(f"{SEV_EMOJI[a['severity']]} {a['symbol']} · "
                     f"{a['category']} · {a['title']}")
        lines.append(f"  {a['detail']}")
    btc = prices.get("BTC")
    eth = prices.get("ETH")
    foot = []
    if btc:
        foot.append(f"BTC ${btc:,.0f}")
    if eth:
        foot.append(f"ETH ${eth:,.0f}")
    lines.append("数据：价格/盘口/持仓 OKX单币→Hyperliquid→Deribit "
                 "多源交叉比对 + OKX 精英持仓额（CoinGlass 同口径）"
                 " + OKX 实盘强平单" +
                 (f" · {' / '.join(foot)}" if foot else ""))
    return "\n".join(lines)


# --------------------------------------------------------------------- poll
class Alerter:
    def __init__(self, conn, env, dry_run=False):
        self.conn = conn
        self.env = env
        self.dry_run = dry_run
        self.ctvals = {}
        self.ctvals_ts = 0.0
        self.poll_no = 0
        self.slow_cache = {}  # symbol -> {pos_ratio, pos_share, acct_top, taker_buy, vol}
        self.fail_streak = 0      # consecutive polls with no price at all
        self.outage_since = None  # epoch when the current outage began
        self.outage_notified = False
        self.walls = WallTracker()
        self.book_src = {}        # symbol -> exchange feeding its book
        self.price_src = {}       # symbol -> source of last stored price

    def refresh_ctvals(self, now):
        """Per-symbol ctVal (OKX single instruments call -- the bulk
        list was deleted with the other bulk endpoints). Needed for
        OKX book / liquidation size conversion only."""
        if now - self.ctvals_ts < 6 * 3600 and len(self.ctvals) >= len(C.SYMBOLS):
            return
        got = {}
        for symbol in C.SYMBOLS:
            inst = C.inst_id(symbol)
            v = sources.safe(lambda: sources.ctval(inst))
            if v:
                got[inst] = v
        if got:
            self.ctvals.update(got)
            if len(self.ctvals) >= len(C.SYMBOLS):
                self.ctvals_ts = now
            fetch_log(self.conn, "okx_ctval", True, f"{len(got)} symbols")
        else:
            fetch_log(self.conn, "okx_ctval", False, "failed")

    # ------------------------------------------------------- source chains
    def gather_symbol(self, symbol, hl_ctxs, deribit_cache):
        """Fetch price/book/OI for one symbol down the failover
        chains. Returns dict(price, price_src, book, book_src,
        oi_usd, oi_src, open24h) with Nones where every source in a
        chain failed. Every chain step is fetch_log'd; a non-primary
        source winning any chain is a log line (source switch)."""
        inst = C.inst_id(symbol)
        out = {"price": None, "price_src": None, "book": None,
               "book_src": None, "oi_usd": None, "oi_src": None,
               "open24h": None}

        # ---- price: collect every quote, cross-check, then choose
        cands = []
        t = sources.safe(lambda: sources.okx_ticker(inst))
        fetch_log(self.conn, "price_okx", t is not None, symbol)
        if t:
            cands.append(("okx", t["price"]))
            out["open24h"] = t["open24h"]
        hl = (hl_ctxs or {}).get(symbol)
        if hl:
            cands.append(("hyperliquid", hl["mark"]))
        dbook = deribit_cache.get(symbol)
        if dbook:
            cands.append(("deribit", dbook["last"]))
        price, used, dev = sources.resolve_price(cands)
        if price is not None:
            out["price"], out["price_src"] = price, used
            if dev and dev > 0.002:
                log(f"{symbol} price cross-check: sources "
                    f"{[(s, round(p, 2)) for s, p in cands]} "
                    f"max_dev={dev * 100:.3f}% -> using {used}")
            if used != "okx":
                log(f"{symbol} price failover: primary okx "
                    f"{'missing' if not t else 'rejected as outlier'}, "
                    f"using {used}={price:.2f}")

        # ---- book: OKX -> Deribit -> Hyperliquid
        book = None
        if self.ctvals.get(inst):
            book = sources.safe(lambda: sources.okx_book(
                inst, self.ctvals[inst]))
            if book:
                out["book_src"] = "okx"
        fetch_log(self.conn, "book_okx", book is not None, symbol)
        if book is None and dbook:
            book = {"bids": dbook["bids"], "asks": dbook["asks"]}
            out["book_src"] = "deribit"
        if book is None:
            book = sources.safe(lambda: sources.hl_book(symbol))
            if book:
                out["book_src"] = "hyperliquid"
            fetch_log(self.conn, "book_hl", book is not None, symbol)
        out["book"] = book
        if book is not None and out["book_src"] != "okx":
            log(f"{symbol} book failover: using {out['book_src']}")

        # ---- OI: OKX single -> Hyperliquid ctx -> Deribit book
        oi = sources.safe(lambda: sources.okx_oi_usd(inst))
        fetch_log(self.conn, "oi_okx", oi is not None, symbol)
        if oi is not None:
            out["oi_usd"], out["oi_src"] = oi, "okx"
        elif hl:
            out["oi_usd"], out["oi_src"] = hl["oi_usd"], "hyperliquid"
            log(f"{symbol} OI failover: using hyperliquid")
        elif dbook:
            out["oi_usd"], out["oi_src"] = dbook["oi_usd"], "deribit"
            log(f"{symbol} OI failover: using deribit")
        return out

    def poll(self):
        self.poll_no += 1
        now = time.time()
        self.refresh_ctvals(now)
        slow = (self.poll_no - 1) % C.SLOW_EVERY == 0

        # Shared cross-source snapshots: one HL call covers both
        # symbols (price + OI); Deribit books double as price/OI/book
        # backup, fetched once per poll and reused per symbol.
        hl_ctxs = sources.safe(sources.hl_ctxs, {})
        fetch_log(self.conn, "hl_ctxs", bool(hl_ctxs),
                  f"{len(hl_ctxs)} symbols")
        deribit_cache = {}
        for symbol in C.SYMBOLS:
            d = sources.safe(lambda: sources.deribit_book(symbol))
            if d:
                deribit_cache[symbol] = d
            fetch_log(self.conn, "deribit_book", d is not None, symbol)

        gathered = {s: self.gather_symbol(s, hl_ctxs, deribit_cache)
                    for s in C.SYMBOLS}
        priced = [s for s, g in gathered.items() if g["price"] is not None]
        if not priced:
            # Total outage across ALL price sources (v2 counted OKX
            # bulk failures here). The 2026-11-21 incident ran ~40 min
            # blind while the log-stall watchdog never fired, so the
            # streak -> Telegram notification logic is kept verbatim.
            self.fail_streak += 1
            if self.outage_since is None:
                self.outage_since = now
            log("poll: no price from any source (okx/hyperliquid/"
                f"deribit), skipping evaluation (streak={self.fail_streak})")
            if self.fail_streak == 5 and not self.dry_run:
                ok, _mid = send_telegram(
                    self.env,
                    "⚠️ 流动性预警数据源中断：OKX / Hyperliquid / "
                    "Deribit 三个价格源已连续 5 分钟全部拉不到，预警"
                    "暂停评估（进程仍在每分钟重试）。恢复后会再发一条"
                    "通知。")
                self.outage_notified = bool(ok)
            return
        if self.outage_since is not None:
            mins = (now - self.outage_since) / 60.0
            if self.outage_notified and not self.dry_run:
                send_telegram(
                    self.env,
                    f"✅ 流动性预警数据源已恢复，本次中断约 {mins:.0f} "
                    "分钟，评估恢复正常。")
            self.fail_streak = 0
            self.outage_since = None
            self.outage_notified = False

        alerts = []
        prices = {}
        for symbol in C.SYMBOLS:
            inst = C.inst_id(symbol)
            g = gathered[symbol]
            price = g["price"]
            if price is None:
                log(f"poll: {symbol} has no price from any source, "
                    "skipping this symbol only")
                continue
            prices[symbol] = price
            self.price_src[symbol] = g["price_src"]

            spread = bid1 = ask1 = depth1 = None
            if g["book"]:
                # A book-source switch invalidates tracked walls:
                # another venue's book is a different book.
                if self.book_src.get(symbol) not in (None, g["book_src"]):
                    log(f"{symbol} book source switched "
                        f"{self.book_src[symbol]} -> {g['book_src']}; "
                        "wall state reset (re-detects in 2 polls)")
                    self.walls.reset_symbol(symbol)
                self.book_src[symbol] = g["book_src"]
                spread, bid1, ask1, depth1 = book_stats(
                    g["book"]["bids"], g["book"]["asks"])
                _mid, bids_lvl, asks_lvl = filter_levels(
                    g["book"]["bids"], g["book"]["asks"])
                label = {"okx": "OKX 永续盘口",
                         "deribit": "Deribit 永续盘口",
                         "hyperliquid": "Hyperliquid 永续盘口"}[
                             g["book_src"]]
                alerts.extend(self.walls.update(
                    symbol, "bid", bids_lvl, price, self.poll_no,
                    source_label=label))
                alerts.extend(self.walls.update(
                    symbol, "ask", asks_lvl, price, self.poll_no,
                    source_label=label))

            groups = sources.safe(lambda: sources.liquidations(symbol))
            if groups is not None:
                store_liquidations(self.conn, symbol, groups, self.ctvals)

            cache = self.slow_cache.setdefault(symbol, {})
            if slow:
                pr = sources.safe(lambda: sources.pos_ratio(inst))
                cache["pos_ratio"] = pr
                cache["pos_share"] = (pr / (1 + pr)
                                      if pr is not None else None)
                cache["acct_top"] = sources.safe(
                    lambda: sources.acct_ratio_top(inst))
                cache["taker_buy"] = sources.safe(
                    lambda: sources.taker_buy_share(symbol))
                rows = sources.safe(lambda: sources.candles(inst))
                vol = parse_vol(rows)
                if vol is None:
                    vol = sources.safe(lambda: sources.hl_vol(symbol))
                    if vol is not None:
                        log(f"{symbol} vol failover: using hyperliquid "
                            "candles")
                cache["vol"] = vol
                fetch_log(self.conn, "okx_pos_ratio",
                          cache["pos_share"] is not None,
                          f"{symbol} share={cache['pos_share']}")

            cur = {"ts": now, "symbol": symbol, "price": price,
                   "oi_usd": g["oi_usd"], "oi_src": g["oi_src"],
                   "pos_ratio": cache.get("pos_ratio"),
                   "pos_share": cache.get("pos_share"),
                   "acct_top": cache.get("acct_top"),
                   "taker_buy": cache.get("taker_buy"),
                   "spread_bps": spread, "bid1_usd": bid1,
                   "ask1_usd": ask1, "depth1_usd": depth1}
            self.conn.execute(
                "INSERT OR REPLACE INTO snapshots(ts, symbol, price,"
                " oi_usd, spread_bps, bid1_usd, ask1_usd, depth1_usd,"
                " pos_share, acct_top, taker_buy, oi_src)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (now, symbol, price, cur["oi_usd"], spread, bid1, ask1,
                 depth1, cur["pos_share"], cur["acct_top"],
                 cur["taker_buy"], cur["oi_src"]))
            self.conn.commit()

            hist = [dict(zip(
                ("ts", "price", "oi_usd", "pos_share", "oi_src"), r))
                for r in self.conn.execute(
                    "SELECT ts, price, oi_usd, pos_share, oi_src"
                    " FROM snapshots WHERE symbol=? AND ts<?"
                    " ORDER BY ts DESC LIMIT 480", (symbol, now))]
            hist.reverse()
            hist = mask_oi_hist(hist, cur["oi_src"])
            liq = liq_windows(self.conn, symbol, now)
            alerts.extend(engine.evaluate(
                symbol, cur, hist, liq, cache.get("vol"), now))

        # prune
        cutoff = now - C.RETENTION_HOURS * 3600
        self.conn.execute("DELETE FROM snapshots WHERE ts<?", (cutoff,))
        self.conn.execute("DELETE FROM liq_events WHERE ts<?", (cutoff,))
        self.conn.commit()

        fresh = [a for a in alerts if cooldown_ok(self.conn, a, now)]
        fresh.sort(key=lambda a: -engine.SEV_RANK[a["severity"]])
        fresh = fresh[:C.MAX_ALERTS_PER_POLL]
        src_note = ",".join(
            f"{s}:{self.price_src.get(s)}" for s in prices)
        log(f"poll #{self.poll_no}: {len(prices)} symbols ({src_note}), "
            f"{len(alerts)} raw alerts, {len(fresh)} to push")
        if fresh:
            msg = format_message(fresh, prices)
            ok, _mid = send_telegram(self.env, msg, dry_run=self.dry_run)
            if ok:
                for a in fresh:
                    mark_sent(self.conn, a, now)
            else:
                log("telegram send failed; alerts stay unmarked for retry")

    # ---------------------------------------------------------------- status
    def status_table(self):
        now = time.time()
        lines = [f"📊 微观结构快照 · {now_cst().strftime('%m-%d %H:%M CST')}",
                 "币    现价      24h%    持仓量     多头额占比  精英账户比  主动买占  15m强平   追踪中墙"]
        hl_ctxs = sources.safe(sources.hl_ctxs, {})
        for symbol in C.SYMBOLS:
            inst = C.inst_id(symbol)
            t = sources.safe(lambda: sources.okx_ticker(inst))
            price = t["price"] if t else None
            open24h = t["open24h"] if t else None
            oi = sources.safe(lambda: sources.okx_oi_usd(inst))
            oi_src = "okx"
            if price is None and symbol in hl_ctxs:
                price = hl_ctxs[symbol]["mark"]
            if oi is None and symbol in hl_ctxs:
                oi, oi_src = hl_ctxs[symbol]["oi_usd"], "hyperliquid"
            if price is None:
                lines.append(f"{symbol:<5} 数据缺失")
                continue
            chg = price / open24h - 1 if open24h else 0
            pr = sources.safe(lambda: sources.pos_ratio(inst))
            share = pr / (1 + pr) if pr is not None else None
            acct = sources.safe(lambda: sources.acct_ratio_top(inst))
            tb = sources.safe(lambda: sources.taker_buy_share(symbol))
            liq = liq_windows(self.conn, symbol, now)
            tot15 = liq["liq15_long"] + liq["liq15_short"]
            nwalls = sum(1 for k in self.walls.walls if k[0] == symbol)
            lines.append(
                f"{symbol:<5} {engine.fmt_price(price):>9} {chg * 100:+5.1f}%  "
                f"{engine.fmt_usd(oi):>9}  "
                f"{(share * 100 if share is not None else 0):5.1f}%     "
                f"{(acct if acct is not None else 0):.2f}     "
                f"{(tb * 100 if tb is not None else 0):4.0f}%   "
                f"{engine.fmt_usd(tot15):>8}  {nwalls}")
        return "\n".join(lines)


def parse_vol(rows):
    """(last closed 5m quote vol, mean of previous 20) or None."""
    if not rows:
        return None
    closed = [r for r in rows if len(r) > 8 and str(r[8]) == "1"]
    if len(closed) < 21:
        return None
    try:
        vols = [float(r[7]) for r in closed]
    except (ValueError, IndexError):
        return None
    prev = vols[1:21]
    if not prev or sum(prev) <= 0:
        return None
    return vols[0], sum(prev) / len(prev)


# ---------------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env(BASE)
    conn = db_connect()
    alerter = Alerter(conn, env, dry_run=dry_run)
    alerter.refresh_ctvals(time.time())

    if "--test-push" in args:
        msg = ("🧪 流动性/杠杆/强平/价量预警器上线测试\n"
               "🟡 BTC · 流动性 · 新买墙 $200.0万 @ $58,000\n"
               "  单档挂单占买侧±1%深度的 24%（样例，非真实行情）")
        ok, mid = send_telegram(env, msg, dry_run=dry_run)
        log(f"test-push ok={ok} message_id={mid}")
        return 0 if ok else 1
    if "--status" in args:
        print(alerter.status_table())
        return 0
    if "--once" in args:
        alerter.poll()
        return 0
    log(f"liquidity-leverage-alert starting, poll={C.POLL_SECONDS}s, "
        f"symbols={','.join(C.SYMBOLS)}")
    while True:
        start = time.time()
        try:
            alerter.poll()
        except Exception as exc:  # never let one bad poll kill the daemon
            log(f"poll crashed (contained): {exc!r}")
        time.sleep(max(5, C.POLL_SECONDS - (time.time() - start)))


if __name__ == "__main__":
    sys.exit(main())
