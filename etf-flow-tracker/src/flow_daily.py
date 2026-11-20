#!/usr/bin/env python3
"""Institutional fund-flow TRACKER - ONE Telegram digest per day (09:30 CST).

Scope history: built 2026-11-17 as a crypto-ETF follow-score system
(backtest-gated BTC Follow Score). On 2026-11-18 the user CANCELLED all
follow functionality ("取消所有跟单功能，只跟踪") and widened the scope:
this is now a pure tracking digest — facts only, no scores, no tiers,
no action language. Panels:
  L1 crypto spot ETF daily flows (BTC/ETH, per-fund, final sessions)
  L2 stablecoin supply (DefiLlama): total + USDT/USDC, Δ day/week/month
  L3 US equity background: SPY/QQQ/IWM closes + BTC-QQQ rolling
     correlation (coincident risk-appetite gauge; measured lead-lag
     at daily frequency is ~0 both ways, so it is NOT a signal)
(An L4 13F quarterly-holdings panel was added and removed again on
2026-11-18 — the user judged the 45-day disclosure lag too stale.)
Later the same day the user asked for five timely capital panels,
all facts-only like the rest:
  L4 derivatives leverage: OKX funding rates, Binance perp open
     interest (Vision metrics archive), Deribit quarterly basis
     (Binance fapi is HTTP 451 and Bybit 403 from this VM)
  L5 Deribit options: DVOL, approx 25-delta skew, put/call volume
  L6 spot demand proxies: Coinbase premium, Korean kimchi premium
  L7 corporate treasury buys: Strategy's weekly 8-K BTC table (EDGAR)
  L8 macro: Fed net liquidity from FRED (WALCL - WTREGEN - RRPONTSYD)
No intraday pushes, no auto-trading, no recommendations.

Data (verified live on this VM 2026-11-17):
  - BTC per-fund history + daily updates: 21btc.cc/etf/flows.csv
    (Farside data as CSV). Blank fund cell = not yet reported.
  - BTC final-day patch + cross-check: bitcoinalmanack.com/api/etf-flows
    (Farside-finalized latest session; catches late IBIT reports, e.g.
    2026-11-16 preliminary -68.6M -> final +7.9M after IBIT +76.5M).
  - ETH: seed totals transcribed from Farside's all-data table
    (583 sessions, sum validated = Farside cumulative 11,543.8M);
    daily updates from TheBitGuard public snapshot (Farside-synced:
    per-fund yesterday/7d/30d + ~200d total history, insert-only so it
    never overwrites the Farside seed).
  - Prices (context only): Binance Vision daily klines.
Storage: SQLite data/store.db, seeded once from data/seed.db.
Telegram credentials from ../.env (@nora492bot, chmod 600, never logged).
Stdlib only.
"""
import csv
import gzip
import html as htmlmod
import http.client
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from .common import now_cst, log, load_env, rows

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")
SEED_DB = os.path.join(BASE, "data", "seed.db")
BTC_CSV_URL = "https://21btc.cc/etf/flows.csv"
ALMANACK_URL = "https://bitcoinalmanack.com/api/etf-flows"
BITGUARD_URL = "https://api.thebitguard.com/api/public/etf/snapshot"
KLINE_URL = "https://data-api.binance.vision/api/v3/klines"
BTC_TICKERS = ["IBIT", "FBTC", "BITB", "ARKB", "BTCO", "EZBC", "BRRR",
               "HODL", "BTCW", "MSBT", "GBTC", "BTC"]
WEEKDAYS = "一二三四五六日"


def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS etf_flows_daily(
        date TEXT, asset TEXT, ticker TEXT, flow_musd REAL,
        PRIMARY KEY(date, asset, ticker))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS etf_flow_totals(
        date TEXT, asset TEXT, total_musd REAL, status TEXT,
        PRIMARY KEY(date, asset))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS signals_log(
        date TEXT, asset TEXT, score INTEGER, tier TEXT, detail TEXT,
        PRIMARY KEY(date, asset))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS digests_sent(
        date TEXT PRIMARY KEY, sent_at TEXT, chars INTEGER)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, source TEXT, ok INTEGER, detail TEXT)""")
    return conn


def seed_if_empty(conn):
    n = conn.execute("SELECT COUNT(*) FROM etf_flow_totals").fetchone()[0]
    if n or not os.path.exists(SEED_DB):
        return
    seed = sqlite3.connect(SEED_DB)
    for d, a, t, v in seed.execute("SELECT date, asset, ticker, flow_musd FROM etf_flows_daily"):
        conn.execute("INSERT OR REPLACE INTO etf_flows_daily VALUES (?,?,?,?)", (d, a, t, v))
    for d, a, tot, st in seed.execute("SELECT date, asset, total_musd, status FROM etf_flow_totals"):
        conn.execute("INSERT OR REPLACE INTO etf_flow_totals VALUES (?,?,?,?)", (d, a, tot, st))
    seed.close()
    conn.commit()
    log("store seeded from seed.db")


def http_get(url, timeout=25, headers=None):
    """urllib first (2 attempts), curl fallback on failure.

    House patch (added 2026-11-20, same pattern as web3-radar /
    global-deal-hunter): the egress proxy intermittently truncates
    urllib responses (IncompleteRead at random offsets — on
    2026-11-20 every refresh source failed this way and the digest
    went out on stale seed data), while curl through the same proxy
    delivers the bodies intact.
    """
    hdrs = headers or {"User-Agent": "Mozilla/5.0 etf-flow-tracker"}
    last_exc = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except Exception as exc:  # noqa: BLE001 - fall through to curl
            last_exc = exc
            if attempt == 0:
                time.sleep(2)
    try:
        cmd = ["curl", "-s", "--compressed", "--max-time", str(timeout)]
        for k, v in hdrs.items():
            if k.lower() != "accept-encoding":
                cmd += ["-H", f"{k}: {v}"]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True,
                             timeout=timeout + 10)
        if out.returncode == 0 and out.stdout:
            return out.stdout
    except Exception as exc:  # noqa: BLE001
        last_exc = exc
    raise last_exc


def http_json(url, timeout=25):
    return json.loads(http_get(url, timeout=timeout))


def http_json_sec(url, timeout=30):
    """JSON GET with the declared SEC EDGAR user agent."""
    return json.loads(http_get(url, timeout=timeout, headers=SEC_UA_HEADERS))


def fetch_log(conn, source, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), source, 1 if ok else 0, str(detail)[:200]))
    conn.commit()


def upsert_total(conn, date, asset, total, status):
    """Never downgrade a final row back to preliminary."""
    row = conn.execute("SELECT status FROM etf_flow_totals WHERE date=? AND asset=?",
                       (date, asset)).fetchone()
    if row and row[0] == "final" and status != "final":
        return
    conn.execute("INSERT OR REPLACE INTO etf_flow_totals VALUES (?,?,?,?)",
                 (date, asset, total, status))


def upsert_fund(conn, date, asset, ticker, value):
    if value is None:
        return
    conn.execute("INSERT OR REPLACE INTO etf_flows_daily VALUES (?,?,?,?)",
                 (date, asset, ticker, value))


def refresh_btc(conn):
    """21btc CSV (full history, cheap to re-pull) + Almanack final patch."""
    try:
        raw = http_get(BTC_CSV_URL).decode("utf-8")
        rows = list(csv.DictReader(io.StringIO(raw)))
        for row in rows:
            d = row["date"]
            for t in BTC_TICKERS:
                v = row.get(t)
                if v not in (None, ""):
                    upsert_fund(conn, d, "BTC", t, float(v))
            tot = row.get("total")
            if tot not in (None, ""):
                prelim = row.get("IBIT") in (None, "")
                upsert_total(conn, d, "BTC", float(tot),
                             "preliminary" if prelim else "final")
        conn.commit()
        fetch_log(conn, "21btc_csv", True, f"{len(rows)} rows")
        log(f"21btc refresh ok: {len(rows)} rows")
    except Exception as exc:
        fetch_log(conn, "21btc_csv", False, exc)
        log(f"WARNING: 21btc refresh failed (digest continues on stored data): {exc}")
    # Almanack: finalized sessions (rolling 30 + latest) patch late reporters.
    try:
        data = http_json(ALMANACK_URL)
        summ = data.get("summary", {})
        patched = 0
        for row in summ.get("rollingFinalRows", []):
            d = row["date"]
            for t, v in (row.get("funds") or {}).items():
                upsert_fund(conn, d, "BTC", t, v)
            upsert_total(conn, d, "BTC", row["total"], "final")
            patched += 1
        lf = summ.get("latestFinal") or {}
        if lf.get("date"):
            for t, v in (lf.get("funds") or {}).items():
                upsert_fund(conn, lf["date"], "BTC", t, v)
            upsert_total(conn, lf["date"], "BTC", lf["total"], "final")
            patched += 1
        conn.commit()
        fetch_log(conn, "almanack", True, f"{patched} final rows patched")
        log(f"almanack patch ok: {patched} final rows")
    except Exception as exc:
        fetch_log(conn, "almanack", False, exc)
        log(f"WARNING: almanack patch failed: {exc}")


def refresh_eth_and_xcheck(conn):
    """BitGuard snapshot: ETH daily totals (insert-only) + per-fund latest
    for both assets (upsert), BTC total cross-check logged."""
    try:
        data = http_json(BITGUARD_URL)["data"]
        asof = data.get("asOfDate")
        eth = data.get("eth") or {}
        added = 0
        # The asOfDate entry in dailyHistory is a 0 placeholder until
        # Farside publishes that session (verified 2026-11-20: asof
        # 2026-11-19 listed as 0 while per-fund still showed the prior
        # session). Totals are insert-only, so storing the placeholder
        # as "final" would block the real value forever — skip it, and
        # skip the asof-total insert below for the same date.
        asof_unreported = any(
            e.get("date") == asof and e.get("netFlowUsd") == 0
            for e in eth.get("dailyHistory", []))
        for e in eth.get("dailyHistory", []):
            if e["date"] == asof and asof_unreported:
                continue
            cur = conn.execute("SELECT 1 FROM etf_flow_totals WHERE date=? AND asset='ETH'",
                               (e["date"],)).fetchone()
            if not cur:
                conn.execute("INSERT INTO etf_flow_totals VALUES (?,?,?,?)",
                             (e["date"], "ETH", e["netFlowUsd"] / 1e6, "final"))
                added += 1
        for asset_key, asset in [("eth", "ETH"), ("btc", "BTC")]:
            blk = data.get(asset_key) or {}
            for f in blk.get("perEtf", []):
                if asof and f.get("netFlowYesterdayUsd") is not None:
                    val = f["netFlowYesterdayUsd"] / 1e6
                    # BitGuard reports a not-yet-reported fund as 0; never
                    # let that overwrite a real (e.g. Almanack-final) value.
                    existing = conn.execute(
                        "SELECT flow_musd FROM etf_flows_daily WHERE date=? AND asset=? AND ticker=?",
                        (asof, asset, f["ticker"])).fetchone()
                    if existing and existing[0] != 0 and val == 0:
                        continue
                    upsert_fund(conn, asof, asset, f["ticker"], val)
            if asset == "ETH" and asof and not asof_unreported:
                cur = conn.execute("SELECT 1 FROM etf_flow_totals WHERE date=? AND asset='ETH'",
                                   (asof,)).fetchone()
                if not cur and blk.get("netFlowYesterdayUsd") is not None:
                    conn.execute("INSERT INTO etf_flow_totals VALUES (?,?,?,?)",
                                 (asof, "ETH", blk["netFlowYesterdayUsd"] / 1e6, "final"))
                    added += 1
        conn.commit()
        btc = data.get("btc") or {}
        detail = f"asof={asof}, eth totals added={added}"
        if asof and btc.get("netFlowYesterdayUsd") is not None:
            ours = conn.execute("SELECT total_musd, status FROM etf_flow_totals WHERE date=? AND asset='BTC'",
                                (asof,)).fetchone()
            if ours:
                detail += (f"; BTC {asof} ours={ours[0]} ({ours[1]}) vs "
                           f"bitguard={btc['netFlowYesterdayUsd']/1e6}")
        fetch_log(conn, "bitguard", True, detail)
        log(f"bitguard refresh ok: {detail}")
    except Exception as exc:
        fetch_log(conn, "bitguard", False, exc)
        log(f"WARNING: bitguard refresh failed (digest continues on stored data): {exc}")


def fetch_price(asset):
    sym = "BTCUSDT" if asset == "BTC" else "ETHUSDT"
    try:
        rows = http_json(f"{KLINE_URL}?symbol={sym}&interval=1d&limit=2")
        return float(rows[-1][4])
    except Exception:
        return None


# ---------------- signals (pure functions, self-checkable) ----------------

def signed_streak(flows):
    """flows: chronological totals. Returns signed run length of last value
    (+ inflow streak, - outflow streak, 0 if last is exactly 0)."""
    if not flows:
        return 0
    last = flows[-1]
    if last == 0:
        return 0
    sign = 1 if last > 0 else -1
    run = 0
    for f in reversed(flows):
        if f != 0 and (f > 0) == (sign > 0):
            run += 1
        else:
            break
    return sign * run


def cum(flows, k):
    return sum(flows[-k:]) if flows else 0.0


def flow_percentile(flows, window=365):
    """Percentile rank (0-100) of the latest flow within the trailing
    window: 0 = biggest outflow day, 100 = biggest inflow day."""
    hist = flows[-window:]
    if len(hist) < 30:
        return None
    return 100.0 * sum(1 for f in hist if f <= hist[-1]) / len(hist)


def pearson(xs, ys):
    """Pearson correlation of two equal-length series (None if degenerate)."""
    n = len(xs)
    if n < 10 or n != len(ys):
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return num / den if den else None


# ---------------- digest ----------------


def fmt_m(v):
    if v is None:
        return "未报"
    sign = "+" if v > 0 else ""
    if abs(v) >= 1000:
        return f"{sign}{v/1000:.2f}B"
    return f"{sign}{v:.1f}M"


def asset_block(conn, asset):
    tots = rows(conn, "SELECT * FROM etf_flow_totals WHERE asset=? AND status='final' ORDER BY date",
                (asset,))
    prelim = rows(conn, "SELECT * FROM etf_flow_totals WHERE asset=? AND status='preliminary' ORDER BY date DESC LIMIT 1",
                  (asset,))
    flows = [t["total_musd"] for t in tots]
    latest = tots[-1]
    d = latest["date"]
    funds = {r["ticker"]: r["flow_musd"] for r in rows(
        conn, "SELECT * FROM etf_flows_daily WHERE asset=? AND date=?", (asset, d))}
    streak = signed_streak(flows)
    c7, c30 = cum(flows, 7), cum(flows, 30)
    return {"date": d, "total": latest["total_musd"], "funds": funds,
            "flows": flows, "streak": streak, "cum7": c7, "cum30": c30,
            "prelim": prelim[0] if prelim else None}


def streak_text(streak):
    if streak > 0:
        return f"流入 streak {streak} 日"
    if streak < 0:
        return f"流出 streak {-streak} 日"
    return "streak 0 日（昨日零流量）"


def latest_divergence(conn):
    """Latest BitGuard cross-check divergence for BTC, parsed from
    fetch_log. Returns (date, ours, bitguard) or None. BitGuard lags
    unreported funds, so a big gap means 'final may still be revised',
    not that our number is wrong — the digest says exactly that."""
    row = conn.execute(
        "SELECT detail FROM fetch_log WHERE source='bitguard' AND ok=1 "
        "ORDER BY ts DESC LIMIT 1").fetchone()
    if not row:
        return None
    m = re.search(r"BTC (\d{4}-\d{2}-\d{2}) ours=(-?[\d.]+).*?vs bitguard=(-?[\d.]+)",
                  row[0] or "")
    if not m:
        return None
    return m.group(1), float(m.group(2)), float(m.group(3))


LLAMA_STABLECOINS_URL = "https://stablecoins.llama.fi/stablecoins?includePrices=false"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1y&interval=1d"


def fmt_b(v):
    """USD value -> $X.XXB string."""
    return f"${v / 1e9:.2f}B"


def fmt_delta(v):
    sign = "+" if v >= 0 else "-"
    return f"{sign}${abs(v) / 1e9:.2f}B"


def stablecoin_lines():
    """DefiLlama: total USD-stablecoin supply + USDT/USDC, with
    prev-day / prev-week / prev-month deltas from ONE request (the
    /stablecoins list carries all four snapshots per asset).
    Returns [] on any failure — panel is optional."""
    data = http_json(LLAMA_STABLECOINS_URL, timeout=25)
    assets = [a for a in data.get("peggedAssets", [])
              if a.get("pegType") == "peggedUSD"]

    def tot(key):
        return sum((a.get(key) or {}).get("peggedUSD", 0) or 0 for a in assets)

    now, wk, mo = tot("circulating"), tot("circulatingPrevWeek"), tot("circulatingPrevMonth")
    lines = ["\n【稳定币供应】（DefiLlama，全 USD 稳定币）",
             f"总供应 {fmt_b(now)}｜7日 {fmt_delta(now - wk)}｜30日 {fmt_delta(now - mo)}"]
    by_sym = {a["symbol"]: a for a in assets}
    parts = []
    for sym in ("USDT", "USDC"):
        a = by_sym.get(sym)
        if a:
            cur = (a.get("circulating") or {}).get("peggedUSD", 0)
            prev_m = (a.get("circulatingPrevMonth") or {}).get("peggedUSD", 0)
            parts.append(f"{sym} {fmt_b(cur)}（30日 {fmt_delta(cur - prev_m)}）")
    if parts:
        lines.append("，".join(parts))
    return lines


def yahoo_closes(sym):
    """{date: close} for the last ~1y from Yahoo's chart API (verified
    reachable from this VM 2026-11-18; Stooq is JS-challenge blocked)."""
    raw = http_get(YAHOO_CHART_URL.format(sym=sym), timeout=25)
    res = json.loads(raw)["chart"]["result"][0]
    out = {}
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c:
            d = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
            out[d] = float(c)
    return out


def btc_closes(limit=400):
    raw = http_get(f"{KLINE_URL}?symbol=BTCUSDT&interval=1d&limit={limit}", timeout=25)
    out = {}
    for k in json.loads(raw):
        d = datetime.fromtimestamp(k[0] / 1000, timezone.utc).strftime("%Y-%m-%d")
        out[d] = float(k[4])
    return out


def us_equity_lines():
    """SPY/QQQ/IWM latest closes + BTC-QQQ rolling correlation.
    Background panel only: measured 2026-11-18 on 2024-2026 data —
    BTC-QQQ daily-return correlation 0.40 full / 0.49 (90d) / 0.63 (30d),
    R² ≈ 0.16, and lead-lag ≈ 0 in BOTH directions, so US equities are
    a coincident risk-appetite gauge, never a leading indicator here."""
    closes = {s: yahoo_closes(s) for s in ("SPY", "QQQ", "IWM")}
    parts = []
    for s in ("SPY", "QQQ", "IWM"):
        ds = sorted(closes[s])
        last, prev = closes[s][ds[-1]], closes[s][ds[-2]]
        parts.append(f"{s} ${last:,.2f}（{100 * (last / prev - 1):+.2f}%）")
    lines = ["\n【美股背景】" + "｜".join(parts)]
    btc = btc_closes()
    qqq = closes["QQQ"]
    dates = sorted(set(btc) & set(qqq))
    if len(dates) > 100:
        rb = [math.log(btc[dates[i]] / btc[dates[i - 1]]) for i in range(1, len(dates))]
        rq = [math.log(qqq[dates[i]] / qqq[dates[i - 1]]) for i in range(1, len(dates))]
        c90, c30 = pearson(rb[-90:], rq[-90:]), pearson(rb[-30:], rq[-30:])
        if c90 is not None and c30 is not None:
            lines.append(f"BTC 与 QQQ 相关性：90日 {c90:.2f}｜30日 {c30:.2f}"
                         "（同步风险偏好参考；日频领先/滞后相关实测≈0，非领先指标）")
    return lines


OKX_API = "https://www.okx.com/api/v5"
DERIBIT_API = "https://www.deribit.com/api/v2/public"
SEC_UA_HEADERS = {"User-Agent": "etf-flow-tracker admin@etf-flow-tracker.local"}


def okx_funding(inst):
    """(current_rate, avg_24h, avg_7d) as decimals per 8h, or None.
    Binance fapi is HTTP 451 and Bybit 403 from this VM (verified
    2026-11-18); OKX public API works and is a top-3 perp venue."""
    try:
        cur = http_json(f"{OKX_API}/public/funding-rate?instId={inst}")
        rate = float(cur["data"][0]["fundingRate"])
        hist = http_json(
            f"{OKX_API}/public/funding-rate-history?instId={inst}&limit=21")
        rates = [float(x["realizedRate"]) for x in hist["data"]]
        avg24 = sum(rates[:3]) / len(rates[:3]) if rates else rate
        avg7 = sum(rates) / len(rates) if rates else rate
        return rate, avg24, avg7
    except Exception:
        return None


def vision_oi_value(date_str):
    """Binance BTCUSDT sum_open_interest_value (USD) at end of day from
    the Binance Vision daily metrics archive; None if not published."""
    try:
        url = (f"https://data.binance.vision/data/futures/um/daily/metrics/"
               f"BTCUSDT/BTCUSDT-metrics-{date_str}.zip")
        raw = http_get(url, timeout=25)
        zf = zipfile.ZipFile(io.BytesIO(raw))
        rows = list(csv.DictReader(io.StringIO(zf.read(zf.namelist()[0]).decode())))
        return float(rows[-1]["sum_open_interest_value"])
    except Exception:
        return None


def leverage_lines(target):
    """Funding rates (OKX), Binance perp open interest (Vision archive,
    T-1/T-2), Deribit dated-futures annualized basis. Facts only."""
    parts = []
    f = okx_funding("BTC-USDT-SWAP")
    if f:
        rate, avg24, avg7 = f
        parts.append(f"BTC 资金费率（OKX 永续，/8h）当前 {rate * 100:+.3f}%"
                     f"｜24h 均 {avg24 * 100:+.3f}%｜7日均 {avg7 * 100:+.3f}%"
                     f"（7日均年化 {avg7 * 3 * 365 * 100:+.1f}%）")
    fe = okx_funding("ETH-USDT-SWAP")
    if fe:
        parts.append(f"ETH 资金费率 {fe[0] * 100:+.3f}%/8h（7日均 {fe[2] * 100:+.3f}%）")
    oi_now = oi_prev = None
    for back in (1, 2, 3):
        d = (target - timedelta(days=back)).strftime("%Y-%m-%d")
        oi_now = vision_oi_value(d)
        if oi_now:
            oi_prev = vision_oi_value(
                (target - timedelta(days=back + 7)).strftime("%Y-%m-%d"))
            break
    if oi_now:
        dtxt = f"（7日 {100 * (oi_now / oi_prev - 1):+.1f}%）" if oi_prev else ""
        parts.append(f"BTC 未平仓量（Binance 合约）${oi_now / 1e9:.1f}B{dtxt}")
    try:
        summ = http_json(
            f"{DERIBIT_API}/get_book_summary_by_currency?currency=BTC&kind=future")["result"]
        spot = next(x["estimated_delivery_price"] for x in summ
                    if x["instrument_name"] == "BTC-PERPETUAL")
        cands = []
        for x in summ:
            m = re.match(r"BTC-(\d{1,2})([A-Z]{3})(\d{2})$", x["instrument_name"])
            if m:
                exp = datetime.strptime(
                    f"{m.group(1)} {m.group(2)} 20{m.group(3)}", "%d %b %Y").date()
                days = (exp - target).days
                if 20 <= days <= 120:
                    cands.append((days, x["mark_price"]))
        if cands:
            days, mark = min(cands)
            basis = (mark / spot - 1) * 365 / days * 100
            parts.append(f"季度基差（Deribit {days} 天到期）年化 {basis:+.1f}%")
    except Exception:
        pass
    if not parts:
        return []
    return ["\n【衍生品杠杆】"] + parts


def premium_lines():
    """Coinbase premium (US spot demand proxy) + Korean kimchi premium.
    Both are spot-price snapshots vs Binance, in %."""
    parts = []
    bn = fetch_price("BTC")
    if bn:
        cb = http_json(
            "https://api.exchange.coinbase.com/products/BTC-USD/ticker", timeout=20)
        prem = (float(cb["price"]) / bn - 1) * 100
        parts.append(f"Coinbase 溢价 {prem:+.2f}%")
    try:
        up = http_json("https://api.upbit.com/v1/ticker?markets=KRW-BTC",
                                 timeout=20)
        fx = http_json(
            "https://api.frankfurter.app/latest?from=USD&to=KRW", timeout=20)
        if bn:
            kimchi = (float(up[0]["trade_price"]) / float(fx["rates"]["KRW"]) / bn - 1) * 100
            parts.append(f"韩国溢价 {kimchi:+.2f}%")
    except Exception:
        pass
    if not parts:
        return []
    return ["\n【现货需求代理】" + "｜".join(parts) + "（相对 Binance 现货价）"]


STRATEGY_CIK = 1050446  # Strategy Inc (formerly MicroStrategy), verified via EDGAR submissions 2026-11-18


def treasury_lines(target):
    """Strategy's weekly 8-K BTC-purchase table (Item 8.01): timely
    (days, not the 45-day 13F lag). Scans up to 8 recent 8-Ks for the
    'BTC Purchased' table; [] when none found."""
    data = http_json_sec(
        f"https://data.sec.gov/submissions/CIK{STRATEGY_CIK:010d}.json")
    recent = data["filings"]["recent"]
    filings = [(recent["filingDate"][i], recent["accessionNumber"][i].replace("-", ""))
               for i in range(len(recent["form"])) if recent["form"][i] == "8-K"][:8]
    for fdate, acc in filings:
        idx = http_json_sec(
            f"https://www.sec.gov/Archives/edgar/data/{STRATEGY_CIK}/{acc}/index.json")
        names = [it["name"] for it in idx["directory"]["item"]
                 if it["name"].lower().endswith(".htm")
                 and "index" not in it["name"].lower()
                 and not it["name"].startswith("R")]
        for name in names:
            raw = http_get(
                f"https://www.sec.gov/Archives/edgar/data/{STRATEGY_CIK}/{acc}/{name}",
                headers=SEC_UA_HEADERS)
            text = htmlmod.unescape(re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "ignore")))
            text = re.sub(r"\s+", " ", text)
            pos = text.find("BTC Purchased")
            if pos < 0:
                continue
            m = re.search(r"([\d,]+)\s+\$\s*([\d.]+)\s+\$\s*([\d,]+)\s+"
                          r"([\d,]+)\s+\$\s*([\d.]+)\s+\$\s*([\d,]+)", text[pos:])
            if not m:
                continue
            bought, agg_m, avg_p, holdings = (m.group(1), m.group(2),
                                              m.group(3), m.group(4))
            per = re.findall(r"During Period ([A-Z][a-z]+ \d{1,2}, \d{4}) to "
                             r"([A-Z][a-z]+ \d{1,2}, \d{4})", text[max(0, pos - 2000):pos])
            ptxt = ""
            if per:
                try:
                    d1 = datetime.strptime(per[-1][0], "%B %d, %Y").strftime("%m-%d")
                    d2 = datetime.strptime(per[-1][1], "%B %d, %Y").strftime("%m-%d")
                    ptxt = f"，统计期 {d1} → {d2}"
                except ValueError:
                    ptxt = f"，统计期 {per[-1][0]} → {per[-1][1]}"
            if int(bought.replace(",", "")) > 0:
                body = (f"Strategy 8-K（{fdate} 披露{ptxt}）：购入 {bought} BTC"
                        f"（${agg_m}M，均价 ${avg_p}）｜累计持有 {holdings} BTC")
            else:
                body = (f"Strategy 8-K（{fdate} 披露{ptxt}）：本期未购入 BTC"
                        f"｜累计持有 {holdings} BTC")
            return ["\n【财库买盘】" + body]
        time.sleep(0.2)
    return []


def options_lines():
    """Deribit: DVOL index, approx 25-delta skew (IV of ~0.9x put minus
    ~1.1x call at the ~30d expiry), put/call volume ratio. Facts only."""
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    dvol = http_json(
        f"{DERIBIT_API}/get_volatility_index_data?currency=BTC"
        f"&start_timestamp={now_ms - 14 * 86400000}&end_timestamp={now_ms}"
        f"&resolution=43200")["result"]["data"]
    last_close = dvol[-1][4]
    prev_close = dvol[-15][4] if len(dvol) > 15 else dvol[0][4]
    summ = http_json(
        f"{DERIBIT_API}/get_book_summary_by_currency?currency=BTC&kind=option")["result"]
    put_vol = sum(x.get("volume_usd") or 0 for x in summ
                  if x["instrument_name"].endswith("-P"))
    call_vol = sum(x.get("volume_usd") or 0 for x in summ
                   if x["instrument_name"].endswith("-C"))
    pc = put_vol / call_vol if call_vol else None
    spot = summ[0].get("estimated_delivery_price")
    by_exp = {}
    for x in summ:
        m = re.match(r"BTC-(\d{1,2})([A-Z]{3})(\d{2})-(\d+)-([CP])$", x["instrument_name"])
        if m and x.get("mark_iv"):
            exp = datetime.strptime(f"{m.group(1)} {m.group(2)} 20{m.group(3)}",
                                     "%d %b %Y").date()
            by_exp.setdefault(exp, []).append(
                (int(m.group(4)), m.group(5), float(x["mark_iv"])))
    skew_txt = ""
    if spot and by_exp:
        today = datetime.now(timezone.utc).date()
        exps = sorted(by_exp, key=lambda e: abs((e - today).days - 30))
        rows = by_exp[exps[0]]
        puts = [(k, iv) for k, t, iv in rows if t == "P"]
        calls = [(k, iv) for k, t, iv in rows if t == "C"]
        if puts and calls:
            piv = min(puts, key=lambda kv: abs(kv[0] - 0.9 * spot))[1]
            civ = min(calls, key=lambda kv: abs(kv[0] - 1.1 * spot))[1]
            skew_txt = (f"｜25Δ 偏斜（近似，{(exps[0] - today).days} 天到期）"
                        f"{piv - civ:+.1f} 点（看跌 IV − 看涨 IV）")
    pctxt = f"｜Put/Call 成交量比 {pc:.2f}" if pc is not None else ""
    return ["\n【期权情绪】（Deribit）"
            f"DVOL 波动率指数 {last_close:.1f}（7日 {last_close - prev_close:+.1f}）"
            f"{skew_txt}{pctxt}"]


def fred_series(sid, timeout=30):
    # NOTE: fredgraph stalls indefinitely on this project's usual UA
    # (verified 2026-11-18: >200 s no response) but answers in ~3 s
    # with a plain curl UA. Keep this dedicated fetch.
    raw = http_get(
        f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}",
        timeout=timeout,
        headers={"User-Agent": "curl/8.5.0", "Accept": "*/*"}).decode()
    out = []
    for line in raw.strip().split("\n")[1:]:
        d, v = line.split(",")
        if v not in (".", ""):
            out.append((d, float(v)))
    return out


def macro_lines():
    """Fed net liquidity = WALCL - TGA(WTREGEN) - ON RRP(RRPONTSYD),
    FRED weekly/daily public CSVs. Slow background variable."""
    walcl = fred_series("WALCL")          # $M, weekly
    tga = fred_series("WTREGEN")          # $M, weekly
    rrp = fred_series("RRPONTSYD")        # $B, daily

    def on_or_before(rows, d):
        val = None
        for rd, rv in rows:
            if rd <= d:
                val = rv
            else:
                break
        return val

    def netliq(d):
        w = on_or_before(walcl, d)
        t = on_or_before(tga, d)
        r = on_or_before(rrp, d)
        if None in (w, t, r):
            return None
        return (w - t - r * 1000) / 1e6  # $T

    d_last = walcl[-1][0]
    nl_last = netliq(d_last)
    d_prev = walcl[-5][0] if len(walcl) > 5 else walcl[0][0]
    nl_prev = netliq(d_prev)
    if nl_last is None:
        return []
    dtxt = ""
    if nl_prev is not None:
        dv = (nl_last - nl_prev) * 1000
        dtxt = f"｜近 4 周 {'+' if dv >= 0 else '-'}${abs(dv):.0f}B"
    return ["\n【宏观流动性】"
            f"美联储净流动性 ${nl_last:.2f}T（资产负债表 − 财政部账户 − 隔夜逆回购，"
            f"截至 {d_last}）{dtxt}"]


def panel(name, fn, *args):
    """Optional digest panel guard: any failure logs a warning and
    skips the panel instead of killing the whole digest. (Core BTC/ETH
    panels do NOT go through here — they must fail loudly.)"""
    try:
        return fn(*args)
    except Exception as exc:
        log(f"WARNING: {name} panel failed: {exc}")
        return []


def build_digest(conn, target):
    wd = WEEKDAYS[target.weekday()]
    lines = [f"📊 资金跟踪日报 · {target.strftime('%m月%d日')} 周{wd}"]
    blocks = {}
    for asset in ["BTC", "ETH"]:
        b = asset_block(conn, asset)
        blocks[asset] = b
        price = fetch_price(asset)
        ptxt = f"｜现价 ${price:,.0f}" if price else ""
        lines.append(f"\n【{asset} ETF】数据截至 {b['date']}（定版）{ptxt}")
        lag = (target - datetime.strptime(b["date"], "%Y-%m-%d").date()).days
        if lag > 4:
            lines.append(f"⚠️ 定版数据已滞后 {lag} 天（源站未更新或长假），以下读数可能过期")
        pct = flow_percentile(b["flows"])
        ptxt2 = f"｜近一年分位 {pct:.0f}%（0=最大流出日）" if pct is not None and b["total"] < 0 else ""
        lines.append(f"昨日净流量 {fmt_m(b['total'])}｜{streak_text(b['streak'])}{ptxt2}")
        lines.append(f"7日累计 {fmt_m(b['cum7'])}｜30日累计 {fmt_m(b['cum30'])}")
        top = [kv for kv in sorted(b["funds"].items(), key=lambda kv: -abs(kv[1]))
               if kv[1] != 0][:4]
        if top:
            lines.append("主要基金：" + "，".join(f"{t} {fmt_m(v)}" for t, v in top))
        if b["prelim"] and b["prelim"]["date"] > b["date"]:
            lines.append(f"另：{b['prelim']['date']} 初步 {fmt_m(b['prelim']['total_musd'])}"
                         "（有基金未报，定版可能反转，仅供参考）")
        if asset == "BTC":
            dates30 = [r[0] for r in conn.execute(
                "SELECT date FROM etf_flow_totals WHERE asset='BTC' AND status='final' "
                "ORDER BY date DESC LIMIT 30")]
            if dates30 and abs(b["cum30"]) >= 200:
                ibit30 = conn.execute(
                    "SELECT SUM(flow_musd) FROM etf_flows_daily WHERE asset='BTC' "
                    "AND ticker='IBIT' AND date>=?", (dates30[-1],)).fetchone()[0]
                if ibit30 is not None:
                    lines.append(f"IBIT 30日累计 {fmt_m(ibit30)}，占全市场30日累计 "
                                 f"{100 * ibit30 / b['cum30']:.0f}%")
            div = latest_divergence(conn)
            if div and div[0] == b["date"] and abs(div[1] - div[2]) >= 100:
                lines.append(f"⚠️ 数据源分歧：本站定版 {fmt_m(div[1])} vs BitGuard "
                             f"{fmt_m(div[2])}（差 {abs(div[1] - div[2]):,.1f}M）— "
                             "BitGuard 常滞后未报基金，定版以 Farside 系为准")
    lines += panel("stablecoin", stablecoin_lines)
    lines += panel("leverage", leverage_lines, target)
    lines += panel("options", options_lines)
    lines += panel("premium", premium_lines)
    lines += panel("treasury", treasury_lines, target)
    lines += panel("us_equity", us_equity_lines)
    lines += panel("macro", macro_lines)
    b30, e30 = blocks["BTC"]["cum30"], blocks["ETH"]["cum30"]
    if b30 < 0 and e30 < 0:
        regime = "BTC/ETH 30日累计同为净流出"
    elif b30 > 0 and e30 > 0:
        regime = "BTC/ETH 30日累计同为净流入"
    elif b30 < 0 < e30:
        regime = "BTC 30日净流出、ETH 净流入"
    else:
        regime = "ETH 30日净流出、BTC 净流入"
    lines.append(f"\n跨资产对照：{regime}")
    lines.append("\n— 每日 09:30 一次推送 · 纯跟踪（无评分、无操作建议）· "
                 "数据：Farside（经 21btc / Almanack / BitGuard 交叉校验）/ DefiLlama / "
                 "OKX / Deribit / Coinbase / Upbit / SEC EDGAR / FRED / Yahoo")
    return "\n".join(lines)

def send_telegram(env, text, dry_run=False):
    """Returns (ok, message_id)."""
    if dry_run:
        log("DRY-RUN message:\n" + text)
        return True, None
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        return False, None
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900 and cur:
            chunks.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        chunks.append(cur)
    msg_id = None
    for chunk in chunks:
        body = json.dumps({"chat_id": chat_id, "text": chunk,
                           "disable_web_page_preview": True}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                status = r.status
                try:
                    resp = json.load(r)
                except Exception:
                    log(f"WARNING: telegram response body unreadable (status {status}); assuming delivered")
                    continue
            ok = bool(resp.get("ok"))
            msg_id = (resp.get("result") or {}).get("message_id")
            log(f"telegram send ok={ok} message_id={msg_id}")
            if not ok:
                return False, None
        except http.client.RemoteDisconnected:
            log("WARNING: telegram response lost (RemoteDisconnected); assuming delivered")
            continue
        except (urllib.error.URLError, ValueError, OSError, http.client.HTTPException) as exc:
            log(f"ERROR: telegram send failed: {exc}")
            return False, None
    return True, msg_id


def run_daily(env, target=None, dry_run=False, force=False, refresh=True):
    conn = db_connect()
    seed_if_empty(conn)
    if refresh:
        refresh_btc(conn)
        refresh_eth_and_xcheck(conn)
    target = target or now_cst().date()
    dstr = target.strftime("%Y-%m-%d")
    already = conn.execute("SELECT 1 FROM digests_sent WHERE date=?", (dstr,)).fetchone()
    if already and not force and not dry_run:
        log(f"digest for {dstr} already sent; skipping (use --force to resend)")
        return True
    msg = build_digest(conn, target)
    ok, _mid = send_telegram(env, msg, dry_run=dry_run)
    if ok:
        if not dry_run:
            conn.execute("INSERT OR REPLACE INTO digests_sent VALUES (?,?,?)",
                         (dstr, now_cst().isoformat(), len(msg)))
            conn.commit()
        log(f"daily digest for {dstr} sent ({len(msg)} chars)")
        return True
    return False


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    force = "--force" in args
    no_refresh = "--no-refresh" in args
    target = None
    label = None
    for a in args:
        if a.startswith("--date="):
            target = datetime.strptime(a.split("=", 1)[1], "%Y-%m-%d").date()
        if a.startswith("--label="):
            label = a.split("=", 1)[1]
    env = load_env(BASE)
    if "--preview" in args:
        conn = db_connect()
        seed_if_empty(conn)
        if not no_refresh:
            refresh_btc(conn)
            refresh_eth_and_xcheck(conn)
        target = target or now_cst().date()
        msg = build_digest(conn, target)
        if label:
            msg = f"{label}\n\n" + msg
        ok, mid = send_telegram(env, msg, dry_run=dry_run)
        log(f"preview digest {'sent' if ok else 'FAILED'} message_id={mid}")
        sys.exit(0 if ok else 1)
    ok = run_daily(env, target=target, dry_run=dry_run, force=force,
                   refresh=not no_refresh)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
