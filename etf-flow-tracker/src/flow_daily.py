#!/usr/bin/env python3
"""Crypto spot ETF flow tracker - ONE Telegram digest per day (09:30 CST).

Scope confirmed by user 2026-11-17: crypto spot ETF ONLY (L1), backtest
FIRST, daily digest only, CONSERVATIVE follow style (tier changes need
streak + cumulative dual confirmation). No US equity ETF, no 13F, no
intraday pushes, no auto-trading (read-only signals).

Signals shipped are ONLY those that survived the backtest
(~/workspace/your_files/etf-flow-tracker-backtest-report.md):
  BTC Follow Score components: extreme-outflow days (p90/p95), inflow
  streak >=5, IBIT-led outflow, rotation neutralizer, cum7/cum30 regime,
  dual-confirmed outflow-streak penalty, cum7 flip-up confirmation.
  Cut by backtest (NOT shipped): streak-break buying, cum7 flip-down
  shorting, extreme-inflow chasing, ALL ETH directional signals
  (ETH is facts-only in the digest).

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
import http.client
import io
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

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
# Backtest-calibrated BTC extreme-outflow thresholds (US$M, |flow| pctiles)
EXTREME_P90 = 568.8
EXTREME_P95 = 733.4
WEEKDAYS = "一二三四五六日"


def now_cst():
    return datetime.now(CST)


def log(msg):
    print(f"[{now_cst().strftime('%Y-%m-%d %H:%M:%S CST')}] {msg}", flush=True)


def load_env():
    env = {}
    path = os.path.join(BASE, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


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


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 etf-flow-tracker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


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
        data = json.loads(http_get(ALMANACK_URL))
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
        data = json.loads(http_get(BITGUARD_URL))["data"]
        asof = data.get("asOfDate")
        eth = data.get("eth") or {}
        added = 0
        for e in eth.get("dailyHistory", []):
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
            if asset == "ETH" and asof:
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
        rows = json.loads(http_get(f"{KLINE_URL}?symbol={sym}&interval=1d&limit=2"))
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


def cum7_series(flows):
    return [sum(flows[i - 6:i + 1]) if i >= 6 else None for i in range(len(flows))]


def btc_score(flows, latest_funds):
    """CONSERVATIVE Follow Score for BTC from backtest-surviving components
    only. flows: final totals chronological; latest_funds: {ticker: flow}
    of the latest final session. Returns (score, tier, parts list)."""
    parts = []
    score = 0
    c7, c30 = cum(flows, 7), cum(flows, 30)
    if c30 < 0:
        score -= 15; parts.append("30日累计为负 -15")
    elif c30 > 0:
        score += 15; parts.append("30日累计为正 +15")
    if c7 < 0:
        score -= 10; parts.append("7日累计为负 -10")
    elif c7 > 0:
        score += 10; parts.append("7日累计为正 +10")
    recent = flows[-3:]
    if any(f <= -EXTREME_P95 for f in recent):
        score -= 40; parts.append("近3日现极端流出(≥p95) -40")
    elif any(f <= -EXTREME_P90 for f in recent):
        score -= 30; parts.append("近3日现极端流出(≥p90) -30")
    streak = signed_streak(flows)
    if streak >= 5:
        score += 20; parts.append("流入streak≥5日 +20")
    if streak <= -5 and c7 < 0 and c30 < 0:
        score -= 20; parts.append("流出streak≥5且7/30日累计同负(双确认) -20")
    total = flows[-1] if flows else 0.0
    ibit = (latest_funds or {}).get("IBIT")
    if total < 0 and ibit is not None:
        if ibit > 0:
            score += 10; parts.append("轮动日(总流出但IBIT流入) +10")
        elif ibit <= 0.5 * total:
            score -= 15; parts.append("IBIT领跌(占流出≥50%) -15")
    c7s = cum7_series(flows)
    flip = any(c7s[i - 1] is not None and c7s[i] is not None
               and c7s[i - 1] <= 0 < c7s[i]
               for i in range(max(1, len(flows) - 3), len(flows)))
    if flip and c30 > 0:
        score += 10; parts.append("7日累计翻正且30日累计为正 +10")
    score = max(-100, min(100, score))
    return score, tier_of(score), parts


def tier_of(score):
    if score >= 60:
        return "🟢🟢 强跟多"
    if score >= 25:
        return "🟢 跟多观察"
    if score > -25:
        return "⚪ 中性"
    if score > -60:
        return "🟠 减仓避险"
    return "🔴 强避险"


# ---------------- digest ----------------

def rows(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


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


def build_digest(conn, target):
    wd = WEEKDAYS[target.weekday()]
    lines = [f"📊 ETF 资金跟单日报 · {target.strftime('%m月%d日')} 周{wd}"]
    for asset in ["BTC", "ETH"]:
        b = asset_block(conn, asset)
        price = fetch_price(asset)
        ptxt = f"｜现价 ${price:,.0f}" if price else ""
        lines.append(f"\n【{asset} ETF】数据截至 {b['date']}（定版）{ptxt}")
        lines.append(f"昨日净流量 {fmt_m(b['total'])}｜{streak_text(b['streak'])}")
        lines.append(f"7日累计 {fmt_m(b['cum7'])}｜30日累计 {fmt_m(b['cum30'])}")
        top = sorted(b["funds"].items(), key=lambda kv: -abs(kv[1]))[:4]
        if top:
            lines.append("主要基金：" + "，".join(f"{t} {fmt_m(v)}" for t, v in top))
        if b["prelim"] and b["prelim"]["date"] > b["date"]:
            lines.append(f"另：{b['prelim']['date']} 初步 {fmt_m(b['prelim']['total_musd'])}"
                         "（有基金未报，定版可能反转，仅供参考）")
        if asset == "BTC":
            score, tier, parts = btc_score(b["flows"], b["funds"])
            conn.execute("INSERT OR REPLACE INTO signals_log VALUES (?,?,?,?,?)",
                         (target.strftime("%Y-%m-%d"), asset, score, tier,
                          "; ".join(parts)))
            conn.commit()
            lines.append(f"跟单评分 {score:+d} · {tier}")
            lines.append("评分依据：" + ("；".join(parts) if parts else "无分项触发"))
            lines.append("回测锚：极端流出日后30天 -7.2%（n=13，基准 +2.7%）；"
                         "流入streak≥5 后30天 +5.0%（n=31）；IBIT领跌后90天中位 -10.7%（n=39）")
        else:
            lines.append("跟单档位：不适用 — ETH 方向性信号回测无边际（流入streak后90天 -10.1%），仅报数据")
    lines.append("\n— 每日 09:30 一次推送 · 稳健档（streak+累计双确认才变档）· "
                 "数据：Farside（经 21btc / Almanack / BitGuard 交叉校验）· 只读信号，不自动下单 · 非投资建议")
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
    env = load_env()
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
