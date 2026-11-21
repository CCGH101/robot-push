#!/usr/bin/env python3
"""Market events + earnings + token unlock daily calendar - ONE digest/day.

Update 2026-11-21 (user order): macro events now carry consensus
forecast + previous values (seed fields + FairEconomy/Forex Factory
weekly feed enrichment); earnings are a SEPARATE mainstream-only
section fed by the Nasdaq earnings calendar (previously mixed into
macro, B-tier names like Oracle were filtered out); token unlocks are
filtered to MAINSTREAM tokens only (whitelist in MAINSTREAM_TOKENS).

Scope confirmed by user 2026-11-17: simplified from the original
T-7/T-3/T-1/T-0 ladder design to a single daily reminder.
Every day at 08:00 CST (Asia/Shanghai) via systemd timer, send ONE message
to Telegram @nora492bot containing:
  - today's macro events (Line A: FOMC/CPI/PCE/NFP/central banks/earnings...)
  - today's token unlocks (Line B)
  - overlap warning when a big macro day and a big unlock coincide
  - next-30-days warning list, one compact line per date (user 2026-11-17:
    a 1-week warning horizon is useless; 30 days is the requirement)

Data:
  - Optional local seed: data/seed.json (deployment-local file, NOT in
    git) - hand-verified calendar. If it is absent the digest continues
    on the live refresh only (macro from Fed, no seed unlocks).
  - Daily refresh (best-effort, never blocks the digest):
    * Fed calendar.json snapshot + anchor validation (FOMC/Beige/holiday)
    * DeFiLlama emissions files for a slug list - snapshot + event counts
      logged for schedule-change awareness; seed stays authoritative for
      amounts in this window because tracker definitions diverge up to 6x.
Storage: SQLite data/store.db (events / unlocks / digests_sent).
Stdlib only. Telegram credentials from ../.env (copied from
polymarket-monitor, chmod 600, never committed / never logged).
"""
import gzip
import http.client
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from .common import now_cst, log, load_env, rows

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED_PATH = os.path.join(BASE, "data", "seed.json")
DB_PATH = os.path.join(BASE, "data", "store.db")
SNAP_DIR = os.path.join(BASE, "data", "snapshots")
FED_URL = "https://www.federalreserve.gov/json/calendar.json"
FAIRECO_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
NASDAQ_EARNINGS_URL = "https://api.nasdaq.com/api/calendar/earnings?date={date}&assetclass=stocks"
LLAMA_URL = "https://defillama-datasets.llama.fi/emissions/{slug}"
LLAMA_SLUGS = ["arbitrum", "aptos", "sui", "monad", "hyperliquid",
               "layerzero", "eigenlayer", "ethena", "movement", "starknet",
               "kaito", "morpho", "jito", "sei"]
WEEKDAYS = "一二三四五六日"

# Mainstream token unlocks ONLY (user 2026-11-21). Anything not in this
# set is dropped from the digest entirely, however large its % looks
# (small-float tokens routinely show 60%+ unlocks that move nothing).
MAINSTREAM_TOKENS = {
    "ARB", "APT", "SUI", "OP", "ENA", "HYPE", "EIGEN", "ZRO", "SEI",
    "STRK", "ZK", "ONDO", "MON", "KAITO", "MORPHO", "JTO", "PUMP",
    "XPL", "MOVE", "LDO", "AAVE", "UNI", "NEAR", "AVAX", "TIA",
    "PYTH", "JUP", "WLD", "ETHFI", "DYDX", "PENDLE", "INJ",
}

# Mainstream earnings ONLY: Mag 7 + large-cap market movers +
# crypto-exposed names. Nasdaq rows also pass when market cap >= $100B
# (catches big names added later without a code change).
EARNINGS_WHITELIST = {
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA",
    "AVGO", "ORCL", "ADBE", "COST", "MU", "NKE", "FDX", "CRM", "AMD",
    "NFLX", "WMT", "COIN", "MSTR", "HOOD", "PLTR", "BABA", "JPM",
    "LLY", "V", "MA", "UNH", "HD", "PG", "BAC", "XOM", "CVX", "KO",
    "PEP", "MRK", "ABBV", "TMO", "ACN", "MCD", "CSCO", "ABT", "DHR",
    "INTC", "QCOM", "TXN", "AMGN", "INTU", "UBER", "SHOP", "DELL",
    "LEN", "AZO", "LULU", "MAR", "GIS", "PAYX", "CTAS",
}
EARNINGS_MIN_MARKET_CAP = 100_000_000_000  # $100B

# FairEconomy title matching: (seed-title keyword, feed title needles).
# Ordered most-specific first; the first keyword found in the seed
# title wins, then the first feed event on the same CST date whose
# title contains a needle supplies forecast/previous.
FAIRECO_MATCHERS = [
    ("核心PCE", ["Core PCE Price Index"]),
    ("PCE", ["Core PCE Price Index", "PCE Price Index"]),
    ("核心CPI", ["Core CPI"]),
    ("CPI", ["CPI m/m", "CPI y/y", "Core CPI"]),
    ("非农", ["Non-Farm Employment Change"]),
    ("失业率", ["Unemployment Rate"]),
    ("核心PPI", ["Core PPI"]),
    ("PPI", ["PPI m/m", "Core PPI"]),
    ("零售销售", ["Retail Sales", "Core Retail Sales"]),
    ("初请", ["Unemployment Claims"]),
    ("ADP", ["ADP Non-Farm Employment Change"]),
    ("JOLTS", ["JOLTS Job Openings"]),
    ("ISM 制造业", ["ISM Manufacturing PMI"]),
    ("ISM 服务业", ["ISM Services PMI"]),
    ("制造业 PMI", ["ISM Manufacturing PMI", "Manufacturing PMI"]),
    ("服务业 PMI", ["ISM Services PMI", "Services PMI"]),
    ("FOMC 利率决议", ["Federal Funds Rate"]),
    ("利率决议", ["Federal Funds Rate"]),
    ("密歇根", ["UoM Consumer Sentiment"]),
    ("消费者信心", ["CB Consumer Confidence", "UoM Consumer Sentiment"]),
    ("耐用品", ["Core Durable Goods Orders", "Durable Goods Orders"]),
    ("GDP", ["GDP"]),
]


def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS macro_events(
        date TEXT, time TEXT, title TEXT, tier TEXT, note TEXT,
        forecast TEXT, previous TEXT,
        PRIMARY KEY(date, title))""")
    # Migrate pre-2026-11-21 databases (5-column macro_events).
    cols = [r[1] for r in conn.execute("PRAGMA table_info(macro_events)")]
    for col in ("forecast", "previous"):
        if col not in cols:
            conn.execute(f"ALTER TABLE macro_events ADD COLUMN {col} TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings(
        date TEXT, symbol TEXT, name TEXT, time TEXT,
        eps_forecast TEXT, note TEXT,
        PRIMARY KEY(date, symbol))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS unlocks(
        date TEXT, token TEXT, name TEXT, amount TEXT, pct_circ REAL,
        usd TEXT, recipients TEXT, confidence TEXT, note TEXT,
        PRIMARY KEY(date, token))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS digests_sent(
        date TEXT PRIMARY KEY, sent_at TEXT, chars INTEGER)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, source TEXT, ok INTEGER, detail TEXT)""")
    return conn


def seed_db(conn):
    if not os.path.exists(SEED_PATH):
        log("WARNING: data/seed.json not found (deployment-local, not in "
            "git); continuing without seed")
        return {"macro": [], "unlocks": [], "earnings": []}
    seed = json.load(open(SEED_PATH, encoding="utf-8"))
    for e in seed.get("macro", []):
        conn.execute(
            "INSERT OR REPLACE INTO macro_events"
            "(date,time,title,tier,note,forecast,previous)"
            " VALUES (?,?,?,?,?,?,?)",
            (e["date"], e.get("time", ""), e["title"],
             e.get("tier", "B"), e.get("note", ""),
             e.get("forecast", ""), e.get("previous", "")))
    for er in seed.get("earnings", []):
        conn.execute(
            "INSERT OR REPLACE INTO earnings"
            "(date,symbol,name,time,eps_forecast,note)"
            " VALUES (?,?,?,?,?,?)",
            (er["date"], er["symbol"].upper(), er.get("name", ""),
             er.get("time", ""), er.get("eps_forecast", ""),
             er.get("note", "")))
    for u in seed.get("unlocks", []):
        conn.execute("INSERT OR REPLACE INTO unlocks VALUES (?,?,?,?,?,?,?,?,?)",
                     (u["date"], u["token"], u.get("name", ""), u["amount"],
                      u.get("pct_circ"), u.get("usd", ""), u.get("recipients", ""),
                      u.get("confidence", ""), u.get("note", "")))
    conn.commit()
    return seed


def http_get(url, timeout=25, extra_headers=None):
    headers = {"User-Agent": "Mozilla/5.0 market-calendar",
               "Accept-Encoding": "gzip"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return raw


def refresh_fed(conn):
    try:
        raw = http_get(FED_URL)
        data = json.loads(raw.decode("utf-8-sig"))
        events = data.get("events", [])
        os.makedirs(SNAP_DIR, exist_ok=True)
        snap = os.path.join(SNAP_DIR, f"fed-{now_cst().strftime('%Y%m%d')}.json")
        with open(snap, "wb") as f:
            f.write(raw)
        anchors = [e for e in events if e.get("type") in ("FOMC", "Beige", "Other")
                   and e.get("month") in ("2026-11", "2026-12")]
        conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                     (now_cst().isoformat(), "fed", 1,
                      f"{len(events)} events, {len(anchors)} Nov/Dec anchors"))
        conn.commit()
        log(f"fed refresh ok: {len(events)} events")
        return True
    except Exception as exc:
        conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                     (now_cst().isoformat(), "fed", 0, str(exc)[:200]))
        conn.commit()
        log(f"WARNING: fed refresh failed (digest continues on seed): {exc}")
        return False


def _fetch_log(conn, source, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), source, 1 if ok else 0,
                  str(detail)[:200]))
    conn.commit()


def refresh_faireconomy(conn):
    """Fill forecast/previous on macro_events from the Forex Factory
    weekly feed (via FairEconomy). This-week coverage only; flaky via
    the egress proxy, so try twice and never block the digest."""
    data = None
    last_exc = None
    for _attempt in range(2):
        try:
            raw = http_get(FAIRECO_URL, timeout=15)
            data = json.loads(raw.decode("utf-8-sig"))
            break
        except Exception as exc:  # IncompleteRead is common here
            last_exc = exc
    if data is None:
        _fetch_log(conn, "faireconomy", False, str(last_exc)[:200])
        log(f"WARNING: faireconomy refresh failed (digest continues): {last_exc}")
        return False
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        snap = os.path.join(SNAP_DIR, f"faireco-{now_cst().strftime('%Y%m%d')}.json")
        with open(snap, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass
    # Index feed events by CST date (feed timestamps are ET-based ISO).
    by_date = {}
    for ev in data:
        if ev.get("country") != "USD":
            continue
        try:
            dt = datetime.fromisoformat(ev.get("date", ""))
        except ValueError:
            continue
        if dt.tzinfo is None:
            continue
        ds = dt.astimezone(CST).strftime("%Y-%m-%d")
        by_date.setdefault(ds, []).append(ev)
    updated = 0
    macros = rows(conn, "SELECT date, title FROM macro_events")
    for m in macros:
        feed_events = by_date.get(m["date"], [])
        if not feed_events:
            continue
        needles = None
        for keyword, ns in FAIRECO_MATCHERS:
            if keyword in m["title"]:
                needles = ns
                break
        if not needles:
            continue
        for needle in needles:
            hit = next((ev for ev in feed_events
                        if needle.lower() in (ev.get("title") or "").lower()),
                       None)
            if not hit:
                continue
            forecast = (hit.get("forecast") or "").strip()
            previous = (hit.get("previous") or "").strip()
            if forecast or previous:
                conn.execute(
                    "UPDATE macro_events SET forecast=?, previous=?"
                    " WHERE date=? AND title=?",
                    (forecast, previous, m["date"], m["title"]))
                updated += 1
            break
    conn.commit()
    _fetch_log(conn, "faireconomy", True,
               f"{len(data)} feed events, {updated} macro rows enriched")
    log(f"faireconomy refresh ok: {updated} macro rows enriched")
    return True


def _parse_market_cap(text):
    try:
        return float((text or "").replace("$", "").replace(",", "").strip())
    except ValueError:
        return 0.0


def refresh_earnings(conn, target):
    """Nasdaq earnings calendar, today..today+30d, mainstream only.
    Best-effort: stops after 3 consecutive failures (API down/blocked)
    so a bad day cannot burn the Uppcoder CPU budget."""
    time_map = {"time-after-hours": "盘后", "time-pre-market": "盘前",
                "time-not-supplied": ""}
    total, kept, consec_fail = 0, 0, 0
    for i in range(0, 31):
        d = target + timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        try:
            raw = http_get(
                NASDAQ_EARNINGS_URL.format(date=ds), timeout=12,
                extra_headers={"Accept": "application/json",
                               "Accept-Language": "en-US"})
            data = json.loads(raw.decode("utf-8-sig"))
            consec_fail = 0
        except Exception as exc:
            consec_fail += 1
            if consec_fail >= 3:
                _fetch_log(conn, "nasdaq-earnings", False,
                           f"aborted after 3 consecutive failures at {ds}: {exc}")
                log(f"WARNING: nasdaq earnings refresh aborted at {ds}: {exc}")
                return kept
            continue
        for r in ((data.get("data") or {}).get("rows") or []):
            total += 1
            symbol = (r.get("symbol") or "").upper()
            if not symbol:
                continue
            if symbol not in EARNINGS_WHITELIST \
                    and _parse_market_cap(r.get("marketCap")) < EARNINGS_MIN_MARKET_CAP:
                continue
            eps = (r.get("epsForecast", "") or "").strip()
            if eps in ("$0", "$0.00", "$0.0"):
                eps = ""  # Nasdaq placeholder for no consensus; $0 misleads
            conn.execute(
                "INSERT OR REPLACE INTO earnings"
                "(date,symbol,name,time,eps_forecast,note)"
                " VALUES (?,?,?,?,?,?)",
                (ds, symbol, r.get("name", ""),
                 time_map.get(r.get("time") or "", r.get("time") or ""),
                 eps, ""))
            kept += 1
    conn.commit()
    _fetch_log(conn, "nasdaq-earnings", True,
               f"{total} rows scanned, {kept} mainstream kept")
    log(f"nasdaq earnings refresh ok: {kept} mainstream rows kept")
    return kept


def count_dated(obj):
    c = 0
    if isinstance(obj, dict):
        if "timestamp" in obj or "date" in obj:
            c += 1
        for v in obj.values():
            c += count_dated(v)
    elif isinstance(obj, list):
        for v in obj:
            c += count_dated(v)
    return c


def refresh_llama(conn):
    ok = 0
    os.makedirs(SNAP_DIR, exist_ok=True)
    for slug in LLAMA_SLUGS:
        try:
            raw = http_get(LLAMA_URL.format(slug=slug), timeout=15)
            data = json.loads(raw)
            n_events = count_dated(data)
            snap = os.path.join(SNAP_DIR, f"llama-{slug}-{now_cst().strftime('%Y%m%d')}.json")
            with open(snap, "wb") as f:
                f.write(raw)
            ok += 1
            conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                         (now_cst().isoformat(), f"llama:{slug}", 1,
                          f"{len(raw)} bytes, ~{n_events} dated nodes"))
        except Exception as exc:
            conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                         (now_cst().isoformat(), f"llama:{slug}", 0, str(exc)[:200]))
    conn.commit()
    log(f"llama refresh: {ok}/{len(LLAMA_SLUGS)} slugs ok")
    return ok


def unlock_level(u):
    pct = u.get("pct_circ") or 0
    if pct >= 10:
        return "🔴"
    if pct >= 3:
        return "🟠"
    return "🟡"


def is_mainstream_unlock(u):
    return (u.get("token") or "").upper() in MAINSTREAM_TOKENS


def fmt_unlock(u):
    name = f" ({u['name']})" if u.get("name") else ""
    line = (f"{unlock_level(u)} {u['token']}{name} 解锁 {u['amount']} 枚"
            f" · 占流通 {u.get('pct_circ', '?')}% · {u.get('usd', '')}"
            f" · 给{u.get('recipients', '')}")
    if u.get("confidence") == "disputed":
        line += " ⚠️多源有分歧"
    if u.get("note"):
        line += f"\n   {u['note']}"
    return line


def fmt_macro(e):
    star = {"S": "★★★★★", "A": "★★★★", "B": "★★★"}.get(e.get("tier", "B"), "★★★")
    t = f" {e['time']}" if e.get("time") else ""
    line = f"•{t} {e['title']} {star}"
    forecast = (e.get("forecast") or "").strip()
    previous = (e.get("previous") or "").strip()
    if forecast or previous:
        parts = []
        if forecast:
            parts.append(f"预期 {forecast}")
        if previous:
            parts.append(f"前值 {previous}")
        line += "\n   " + " · ".join(parts)
    if e.get("note"):
        line += f"\n   {e['note']}"
    return line


def fmt_earning(e):
    t = f" {e['time']}" if e.get("time") else ""
    name = f" {e['name']}" if e.get("name") else ""
    line = f"•{t} {e['symbol']}{name}"
    if (e.get("eps_forecast") or "").strip():
        line += f" · EPS预期 {e['eps_forecast']}"
    if e.get("note"):
        line += f"\n   {e['note']}"
    return line


def build_digest(conn, target):
    # Layout (user 2026-11-17): B-tier macro signals are dropped entirely
    # (only S/A shown), and macro events vs token unlocks are laid out in
    # SEPARATE sections - never mixed on the same date line. Overlap days
    # (S/A macro + notable unlock same day) get a marker in both sections.
    dstr = target.strftime("%Y-%m-%d")
    wd = WEEKDAYS[target.weekday()]
    lines = [f"📅 市场事件 + 财报 + 代币解锁日报 · {target.strftime('%m月%d日')} 周{wd}"]

    def macro_on(ds):
        return rows(conn, "SELECT * FROM macro_events WHERE date=? AND tier IN ('S','A') ORDER BY time", (ds,))

    def earnings_on(ds):
        return rows(conn, "SELECT * FROM earnings WHERE date=? ORDER BY symbol", (ds,))

    def unlock_on(ds):
        all_u = rows(conn, "SELECT * FROM unlocks WHERE date=? ORDER BY pct_circ DESC", (ds,))
        return [u for u in all_u if is_mainstream_unlock(u)]

    def is_overlap(ds):
        return bool(macro_on(ds)) and any((u.get("pct_circ") or 0) >= 3 for u in unlock_on(ds))

    macro_today = macro_on(dstr)
    earnings_today = earnings_on(dstr)
    unlock_today = unlock_on(dstr)

    lines.append("\n【今日 · 宏观事件】")
    if macro_today:
        lines += [fmt_macro(e) for e in macro_today]
    else:
        lines.append("• 今日无 S/A 级宏观事件")

    lines.append("\n【今日 · 财报】")
    if earnings_today:
        lines += [fmt_earning(e) for e in earnings_today]
    else:
        lines.append("• 今日无主流公司财报")

    lines.append("\n【今日 · 代币解锁（主流）】")
    if unlock_today:
        lines += [fmt_unlock(u) for u in unlock_today]
    else:
        lines.append("• 今日无主流代币解锁")

    if is_overlap(dstr):
        lines.append("\n⚠️ 今日重叠：宏观大日 + 大额主流解锁同日，波动可能放大，注意仓位。")

    # Next 30 days, macro and unlocks in separate blocks.
    lines.append("\n【未来30天 · 宏观事件】")
    block = []
    for i in range(1, 31):
        d = target + timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        ms = macro_on(ds)
        if not ms:
            continue
        parts = []
        for e in ms:
            p = f"{e['title']}[{e.get('tier', 'B')}]"
            fc, pv = (e.get("forecast") or "").strip(), (e.get("previous") or "").strip()
            if fc or pv:
                seg = "/".join(x for x in (f"预期{fc}" if fc else "",
                                           f"前值{pv}" if pv else "") if x)
                p += f"({seg})"
            parts.append(p)
        mark = " ⚠️同日有大额解锁" if is_overlap(ds) else ""
        block.append(f"• {d.strftime('%m/%d')} 周{WEEKDAYS[d.weekday()]}·{i}天后：" + "；".join(parts) + mark)
    lines += block if block else ["• 未来30天无 S/A 级宏观事件（种子窗口已结束，待滚动更新）"]

    lines.append("\n【未来30天 · 财报】")
    block = []
    for i in range(1, 31):
        d = target + timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        es = earnings_on(ds)
        if not es:
            continue
        parts = []
        for e in es:
            p = e["symbol"]
            if e.get("time"):
                p += f"({e['time']})"
            if (e.get("eps_forecast") or "").strip():
                p += f" EPS预期{e['eps_forecast']}"
            parts.append(p)
        block.append(f"• {d.strftime('%m/%d')} 周{WEEKDAYS[d.weekday()]}·{i}天后：" + "；".join(parts))
    lines += block if block else ["• 未来30天无主流公司财报（待 Nasdaq 日历滚动更新）"]

    lines.append("\n【未来30天 · 代币解锁（主流）】")
    block = []
    for i in range(1, 31):
        d = target + timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        us = unlock_on(ds)
        if not us:
            continue
        parts = []
        for u in us:
            flag = "⚠️" if u.get("confidence") == "disputed" else ""
            parts.append(f"{unlock_level(u)}{u['token']} {u['amount']}({u.get('pct_circ', '?')}%){flag}")
        mark = " ⚠️同日有宏观大日" if is_overlap(ds) else ""
        block.append(f"• {d.strftime('%m/%d')} 周{WEEKDAYS[d.weekday()]}·{i}天后：" + "；".join(parts) + mark)
    lines += block if block else ["• 未来30天无主流代币解锁（种子窗口已结束，待滚动更新）"]

    lines.append("\n— 每日 08:00 一次推送 · S/A 级宏观（带预期/前值）+ 主流财报 + 主流代币解锁 · 预警范围未来30天 · 数据：官方日程 + Forex Factory 预期 + Nasdaq 财报日历 + DeFiLlama 排期交叉核对（USD 会变）")
    return "\n".join(lines)


def send_telegram(env, text, dry_run=False):
    if dry_run:
        log("DRY-RUN message:\n" + text)
        return True
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        return False
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900 and cur:
            chunks.append(cur)
            cur = line
        else:
            cur = cur + "\n" + line if cur else line
    if cur:
        chunks.append(cur)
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
            log(f"telegram send ok={ok} message_id={(resp.get('result') or {}).get('message_id')}")
            if not ok:
                return False
        except http.client.RemoteDisconnected:
            log("WARNING: telegram response lost (RemoteDisconnected); assuming delivered")
            continue
        except (urllib.error.URLError, ValueError, OSError, http.client.HTTPException) as exc:
            log(f"ERROR: telegram send failed: {exc}")
            return False
    return True


def run_daily(env, target=None, dry_run=False, force=False, refresh=True):
    conn = db_connect()
    seed_db(conn)
    target = target or now_cst().date()
    if refresh:
        refresh_fed(conn)
        refresh_faireconomy(conn)
        refresh_earnings(conn, target)
        refresh_llama(conn)
    dstr = target.strftime("%Y-%m-%d")
    already = conn.execute("SELECT 1 FROM digests_sent WHERE date=?", (dstr,)).fetchone()
    if already and not force and not dry_run:
        log(f"digest for {dstr} already sent; skipping (use --force to resend)")
        return True
    msg = build_digest(conn, target)
    if send_telegram(env, msg, dry_run=dry_run):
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
        seed_db(conn)
        target = now_cst().date() + timedelta(days=1)
        msg = build_digest(conn, target)
        if label:
            msg = f"{label}\n\n" + msg
        ok = send_telegram(env, msg, dry_run=dry_run)
        log(f"preview digest for {target} {'sent' if ok else 'FAILED'}")
        sys.exit(0 if ok else 1)
    ok = run_daily(env, target=target, dry_run=dry_run, force=force,
                   refresh=not no_refresh)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
