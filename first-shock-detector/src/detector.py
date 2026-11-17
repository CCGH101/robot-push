#!/usr/bin/env python3
"""First-shock detector - live layer of the market-move attribution
project (repositioned 2026-11-17 as a FIRST-SHOCK detector only).

Polls every 5 minutes:
  Tier 0 scheduled data (Nasdaq econ calendar + FairEconomy consensus,
    Fed calendar anchors) - scored on actual-vs-consensus once released
  Tier 0 Fed document chain (Fed RSS; FOMC statement scored via V1
    guidance proxy = textual diff vs previous statement)
  Tier 0 earnings (Nasdaq earnings calendar, watchlist only; the API
    carries reported EPS + surprise %)
  Tier 0/1 official feeds (SEC press RSS, EDGAR full-text abnormal
    filing search, White House formal-document feeds)
  Tier 1 newswires (CNBC / MarketWatch / CoinDesk RSS) - every item is
    archived to SQLite (the forward self-archive), template-matched
    headlines are scored by the frozen v2 rubric (src/scoring.py)
  Tier 2 cascade track (Binance 1h klines): |1h| >= 4%, or >= 2.5%
    with a >= 3x volume spike - a PROXY signal (no free liquidation
    feed exists), always labelled as such.

Push band (effective >= 15) -> instant Telegram alert via @nora492bot.
Watch band (12-14.9) -> stored only, never pushed, and never promoted
after the fact (a watch item that gets no Tier 0/1 follow-up within
30 min simply stays watch - scoring is one-shot at detection time).
Archive band -> stored only.
Telegram credentials from ../.env (chmod 600, never logged/committed).
Stdlib only.
"""
import difflib
import hashlib
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import http.client
import urllib.error
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config as C
from . import scoring
from . import sources

CST = timezone(timedelta(hours=8))
ET = ZoneInfo("America/New_York")
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")

SOURCE_LABEL = {
    "fed_rss": "美联储官网(RSS)", "sec_press": "SEC官网新闻稿",
    "whitehouse": "白宫官网正式文件", "edgar_fts": "SEC EDGAR申报",
    "nasdaq_data": "官方定时数据(Nasdaq回填)",
    "earnings_ir": "公司财报(Nasdaq回填)",
    "cnbc": "CNBC", "marketwatch": "MarketWatch", "coindesk": "CoinDesk",
    "cascade": "Binance行情(级联轨)",
}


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


# ------------------------------------------------------------------ DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS news_items(
        id TEXT PRIMARY KEY, source TEXT, title TEXT, link TEXT,
        pub_ts REAL, fetched_ts REAL, template TEXT,
        d1 INT, d2 INT, d3 INT, d4 INT, d5 INT, v2 INT, mult REAL,
        effective REAL, band TEXT, pushed INT DEFAULT 0, note TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS events_scheduled(
        id TEXT PRIMARY KEY, date TEXT, time_et TEXT, release_ts REAL,
        kind TEXT, title TEXT, country TEXT, consensus REAL, previous REAL,
        actual REAL, status TEXT DEFAULT 'pending',
        effective REAL, band TEXT, note TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS earnings_watch(
        symbol TEXT, date TEXT, name TEXT, eps_forecast REAL,
        eps_actual REAL, surprise_pct REAL, status TEXT DEFAULT 'pending',
        effective REAL, band TEXT, note TEXT,
        PRIMARY KEY(symbol, date))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS alerts_sent(
        topic_key TEXT PRIMARY KEY, last_ts REAL, last_score REAL,
        direction TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cascade_state(
        symbol TEXT PRIMARY KEY, last_ts REAL, last_dir TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS vix_daily(
        date TEXT PRIMARY KEY, close REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, source TEXT, ok INT, detail TEXT)""")
    return conn


def fetch_log(conn, source, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), source, 1 if ok else 0,
                  str(detail)[:300]))
    conn.commit()


def meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
    conn.commit()


def rows(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# -------------------------------------------------------------- helpers
def parse_num(s, kind=None):
    """Parse Nasdaq/FairEconomy numeric strings: '0.4%', '-138.6K',
    '256', '&nbsp;', ' ' -> float or None. NFP is kept in thousands."""
    if s is None:
        return None
    s = str(s).replace("&nbsp;", "").replace(",", "").replace("%", "") \
              .replace("$", "").strip()
    if not s or s in ("-", "N/A"):
        return None
    mult = 1.0
    if s.endswith("K"):
        mult, s = 1.0, s[:-1]
    elif s.endswith("M"):
        mult, s = 1000.0, s[:-1]
    elif s.endswith("B"):
        mult, s = 1000000.0, s[:-1]
    try:
        v = float(s) * mult
    except ValueError:
        return None
    if kind == "nfp" and abs(v) > 10000:
        v = v / 1000.0
    return v


def map_nasdaq_kind(event_name, country):
    name = (event_name or "").lower()
    if "interest rate decision" in name:
        if country == "United States":
            return "fomc_decision"
        return "foreign_cb"
    for pat, kind in C.NASDAQ_EVENT_MAP:
        if pat in name:
            return kind
    return None


def topic_entity(title):
    text = title.lower()
    for ent in ("russia", "ukraine", "china", "iran", "israel", "fed",
                "fomc", "sec", "etf", "bitcoin", "tariff", "opec",
                "bank", "powell", "ecb", "boj", "boe"):
        if ent in text:
            return ent
    return "general"


# ------------------------------------------------------------- telegram
def send_telegram(env, text, dry_run=False):
    """Returns (ok, message_id). Carries the market-calendar /
    polymarket-monitor patch: a response lost to RemoteDisconnected
    via the egress proxy is treated as delivered (message_id None)."""
    if dry_run:
        log("DRY-RUN message:\n" + text)
        return True, None
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        return False, None
    body = json.dumps({"chat_id": chat_id, "text": text[:4000],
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
                log(f"WARNING: telegram response body unreadable (status "
                    f"{status}); assuming delivered")
                return True, None
        ok = bool(resp.get("ok"))
        mid = (resp.get("result") or {}).get("message_id")
        log(f"telegram send ok={ok} message_id={mid}")
        return ok, mid
    except http.client.RemoteDisconnected:
        log("WARNING: telegram response lost (RemoteDisconnected); "
            "assuming delivered")
        return True, None
    except (urllib.error.URLError, ValueError, OSError,
            http.client.HTTPException) as exc:
        log(f"ERROR: telegram send failed: {exc}")
        return False, None


def price_snapshot():
    parts = []
    try:
        d = sources.fetch_yahoo_chart("%5EGSPC", range_="1d", interval="5m")
        meta = d["chart"]["result"][0]["meta"]
        price, prev = meta["regularMarketPrice"], meta["chartPreviousClose"]
        parts.append(f"SPX {price:,.2f} ({(price/prev-1)*100:+.2f}%)")
    except Exception as exc:
        parts.append(f"SPX 快照失败({str(exc)[:40]})")
    try:
        t = sources.fetch_binance_ticker24("BTCUSDT")
        price = float(t["lastPrice"])
        parts.append(f"BTC ${price:,.0f} ({float(t['priceChangePercent']):+.2f}%/24h)")
    except Exception as exc:
        parts.append(f"BTC 快照失败({str(exc)[:40]})")
    return " ｜ ".join(parts)


def get_vix_prev(conn):
    """Previous completed trading day's VIX close (rubric D6: pre-event
    VIX, never the event day's intraday high). Cached 6h in meta."""
    last = meta_get(conn, "vix_checked_ts")
    cached = meta_get(conn, "vix_prev_close")
    if last and cached and time.time() - float(last) < 6 * 3600:
        return float(cached)
    try:
        d = sources.fetch_yahoo_chart("%5EVIX", range_="5d", interval="1d")
        res = d["chart"]["result"][0]
        ts = res["timestamp"]
        closes = res["indicators"]["quote"][0]["close"]
        today_et = datetime.now(ET).date()
        prev_close = None
        for t, c in zip(ts, closes):
            if c is None:
                continue
            d_et = datetime.fromtimestamp(t, ET).date()
            conn.execute("INSERT OR REPLACE INTO vix_daily VALUES (?,?)",
                         (d_et.isoformat(), c))
            if d_et < today_et:
                prev_close = c
        conn.commit()
        if prev_close is None and closes:
            prev_close = closes[-1]
        if prev_close is not None:
            meta_set(conn, "vix_prev_close", str(prev_close))
            meta_set(conn, "vix_checked_ts", str(time.time()))
            return float(prev_close)
    except Exception as exc:
        log(f"WARNING: VIX fetch failed: {exc}")
    return float(cached) if cached else None


# ------------------------------------------------------- alert plumbing
def maybe_alert(conn, env, topic_key, result, title, source_id, fact,
                dry_run=False):
    """Push-band items go through the 72h same-topic cooldown
    (rubric: re-alert only on +>=3 pts or direction reversal - live
    items here are direction-agnostic, so the +3 rule applies).
    Watch/archive items are only recorded (the caller already stored
    the news row); watch items are NEVER promoted later."""
    if result["band"] != "push":
        return False
    eff = result["effective"]
    prev = conn.execute("SELECT last_ts, last_score FROM alerts_sent "
                        "WHERE topic_key=?", (topic_key,)).fetchone()
    now = time.time()
    if prev and now - prev[0] < C.ALERT_COOLDOWN_H * 3600:
        if eff < prev[1] + C.ALERT_RESCORE_DELTA:
            log(f"cooldown suppress: {topic_key} eff={eff} "
                f"(last {prev[1]} <72h ago)")
            return False
    dims = result["dims"]
    msg = (f"🚨 首发冲击告警｜{result.get('label') or title}\n"
           f"有效分 {eff}（D1 {dims['d1']} · D2 {dims['d2']} · "
           f"D3 {dims['d3']} · D4 {dims['d4']} · D5 {dims['d5']} · "
           f"乘数 {result['mult']}）\n"
           f"首发源：{SOURCE_LABEL.get(source_id, source_id)}\n"
           f"{fact}\n"
           f"快照：{price_snapshot()}")
    ok, _mid = send_telegram(env, msg, dry_run=dry_run)
    if ok:
        conn.execute("INSERT OR REPLACE INTO alerts_sent VALUES (?,?,?,?)",
                     (topic_key, now, eff, ""))
        conn.commit()
    return ok


def store_news(conn, source_id, title, link, pub_ts, result=None,
               note=""):
    nid = hashlib.sha256(
        f"{source_id}|{link or title}".encode("utf-8")).hexdigest()[:32]
    exists = conn.execute("SELECT 1 FROM news_items WHERE id=?",
                          (nid,)).fetchone()
    if exists:
        return None
    if result:
        d = result["dims"]
        conn.execute(
            "INSERT INTO news_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (nid, source_id, title[:500], link or "", pub_ts, time.time(),
             result.get("template"), d["d1"], d["d2"], d["d3"], d["d4"],
             d["d5"], d["v2"], result["mult"], result["effective"],
             result["band"], 0, note))
    else:
        conn.execute(
            "INSERT INTO news_items (id, source, title, link, pub_ts, "
            "fetched_ts, note) VALUES (?,?,?,?,?,?,?)",
            (nid, source_id, title[:500], link or "", pub_ts, time.time(),
             note))
    conn.commit()
    return nid


# ------------------------------------------------------------ calendar
def refresh_calendar(conn):
    """Maintain the next-14-days S/A scheduled-event table.
    Primary: Nasdaq economicevents per day (carries consensus AND,
    after release, actual). Supplement: FairEconomy (consensus/
    previous + impact) for rows Nasdaq lacks. Anchor: Fed
    calendar.json snapshot for FOMC dates."""
    today = datetime.now(ET).date()
    added = 0
    for i in range(0, 15):
        day = today + timedelta(days=i)
        ds = day.isoformat()
        try:
            rows_ = sources.fetch_nasdaq_econ(ds)
        except Exception as exc:
            fetch_log(conn, "nasdaq_econ", 0, f"{ds}: {exc}")
            continue
        for r in rows_:
            country = r.get("country") or ""
            if country not in ("United States", "Eurozone",
                               "United Kingdom", "Japan"):
                continue
            kind = map_nasdaq_kind(r.get("eventName"), country)
            if kind is None or kind == "fomc_decision":
                continue
            # Data kinds are US series only (a UK CPI print must not be
            # scored as a US CPI); foreign rows count only as central-
            # bank rate decisions. GDPNow is a model nowcast, not a
            # data release - excluded from the gdp kind.
            if "gdpnow" in (r.get("eventName") or "").lower():
                continue
            if kind != "foreign_cb" and country != "United States":
                continue
            gmt = (r.get("gmt") or "").strip()
            if not re.match(r"^\d{1,2}:\d{2}$", gmt):
                continue
            hh, mm = gmt.split(":")
            rel = datetime(day.year, day.month, day.day, int(hh), int(mm),
                           tzinfo=ET).timestamp()
            eid = hashlib.sha256(
                f"{ds}|{kind}|{r.get('eventName')}".encode()).hexdigest()[:24]
            conn.execute(
                "INSERT OR IGNORE INTO events_scheduled "
                "(id, date, time_et, release_ts, kind, title, country, "
                "consensus, previous) VALUES (?,?,?,?,?,?,?,?,?)",
                (eid, ds, gmt, rel, kind, r.get("eventName"), country,
                 parse_num(r.get("consensus"), kind),
                 parse_num(r.get("previous"), kind)))
            added += conn.execute("SELECT changes()").fetchone()[0]
        time.sleep(0.3)
    conn.commit()
    fetch_log(conn, "nasdaq_econ", 1, f"calendar refresh, +{added} new")
    # FairEconomy supplement: fill consensus/previous where missing.
    try:
        fe = sources.fetch_faireconomy()
        filled = 0
        for e in fe:
            if e.get("country") not in ("USD", "EUR", "GBP", "JPY"):
                continue
            title_l = (e.get("title") or "").lower()
            kind = None
            for pat, k in C.FE_EVENT_MAP:
                if pat in title_l:
                    kind = k
                    break
            if not kind:
                continue
            try:
                dt = datetime.fromisoformat(e["date"])
            except Exception:
                continue
            ds = dt.astimezone(ET).strftime("%Y-%m-%d")
            cons = parse_num(e.get("forecast"), kind)
            prev = parse_num(e.get("previous"), kind)
            if cons is not None:
                cur = conn.execute(
                    "UPDATE events_scheduled SET consensus=? WHERE date=? "
                    "AND kind=? AND (consensus IS NULL)",
                    (cons, ds, kind))
                filled += cur.rowcount
            if prev is not None:
                conn.execute(
                    "UPDATE events_scheduled SET previous=? WHERE date=? "
                    "AND kind=? AND (previous IS NULL)", (prev, ds, kind))
        conn.commit()
        fetch_log(conn, "faireconomy", 1, f"supplement filled {filled}")
    except Exception as exc:
        fetch_log(conn, "faireconomy", 0, str(exc))
    # Fed calendar anchor (snapshot only; FOMC scoring runs off the
    # Fed RSS statement chain, see process_fomc_statement).
    try:
        cal = sources.fetch_fed_calendar()
        fomc = [e for e in cal.get("events", []) if e.get("type") == "FOMC"]
        meta_set(conn, "fed_calendar_events", str(len(cal.get("events", []))))
        meta_set(conn, "fed_fomc_events", str(len(fomc)))
        fetch_log(conn, "fed_calendar", 1,
                  f"{len(cal.get('events', []))} events")
    except Exception as exc:
        fetch_log(conn, "fed_calendar", 0, str(exc))
    meta_set(conn, "calendar_refreshed_ts", str(time.time()))


def process_scheduled(conn, env, vix, dry_run=False):
    """Score pending scheduled events whose release time has passed.
    Actual values come from re-reading the Nasdaq day page (the only
    connected source that carries actuals; FairEconomy this-week JSON
    has forecast/previous but NO actual field - verified 2026-11-17).
    Events with no actual 3h after release are recorded as watch-band
    'actual unavailable' and never scored - per deployment spec."""
    now = time.time()
    pending = rows(conn, "SELECT * FROM events_scheduled WHERE "
                         "status='pending' AND release_ts<=?", (now,))
    for ev in pending:
        actual = consensus = None
        try:
            day_rows = sources.fetch_nasdaq_econ(ev["date"])
            for r in day_rows:
                if map_nasdaq_kind(r.get("eventName"),
                                   r.get("country") or "") != ev["kind"]:
                    continue
                a = parse_num(r.get("actual"), ev["kind"])
                if a is not None:
                    actual = a
                    consensus = parse_num(r.get("consensus"), ev["kind"])
                    break
        except Exception as exc:
            log(f"WARNING: actual fetch failed for {ev['title']}: {exc}")
        if actual is None:
            if now - ev["release_ts"] > 3 * 3600:
                conn.execute(
                    "UPDATE events_scheduled SET status='missed', "
                    "band='watch', note=? WHERE id=?",
                    ("actual unavailable from Nasdaq/FairEconomy; "
                     "recorded watch-only, not scored", ev["id"]))
                conn.commit()
                log(f"scheduled missed (no actual): {ev['date']} "
                    f"{ev['title']}")
            continue
        cons = consensus if consensus is not None else ev["consensus"]
        if cons is None:
            conn.execute(
                "UPDATE events_scheduled SET status='missed', actual=?, "
                "band='watch', note=? WHERE id=?",
                (actual, "actual present but no consensus on record; "
                         "cannot compute surprise - watch-only", ev["id"]))
            conn.commit()
            continue
        hist = rows(conn, "SELECT actual FROM events_scheduled WHERE "
                          "kind=? AND status='scored' ORDER BY date DESC "
                          "LIMIT 2", (ev["kind"],))
        prev2 = hist[1]["actual"] if len(hist) > 1 else None
        res = scoring.score_scheduled(
            ev["kind"], actual, cons, previous=ev["previous"],
            prev2=prev2, vix=vix)
        conn.execute(
            "UPDATE events_scheduled SET status='scored', actual=?, "
            "consensus=?, effective=?, band=?, note=? WHERE id=?",
            (actual, cons, res["effective"], res["band"],
             f"surprise={res['surprise']} z={res['z']} dims={res['dims']}",
             ev["id"]))
        conn.commit()
        label = C.SCHEDULED_EVENTS[ev["kind"]]["label"]
        res2 = dict(res)
        res2["label"] = f"{label}｜{ev['title']}"
        fact = (f"{ev['date']} {ev['time_et']} ET 发布：实际 {actual} vs "
                f"预期 {cons}（偏离 {res['surprise']:+}，z={res['z']}）")
        pushed = maybe_alert(conn, env, f"sched:{ev['kind']}:{ev['date']}",
                             res2, ev["title"], "nasdaq_data", fact,
                             dry_run=dry_run)
        if pushed:
            log(f"PUSH scheduled {ev['kind']} eff={res['effective']}")
        else:
            log(f"scheduled scored {ev['kind']} {ev['date']}: "
                f"eff={res['effective']} band={res['band']}")


# ----------------------------------------------------------------- RSS
def process_rss_feeds(conn, env, vix, dry_run=False):
    new_scored = 0
    for source_id, url, headers in sources.RSS_FEEDS:
        try:
            items = sources.fetch_rss(url, headers=headers)
        except Exception as exc:
            fetch_log(conn, source_id, 0, str(exc))
            continue
        fetch_log(conn, source_id, 1, f"{len(items)} items")
        for it in items:
            title = it["title"]
            if not title:
                continue
            # Fed FOMC statements/minutes route to the statement chain.
            if source_id == "fed_rss" and re.search(
                    r"federal open market committee|fomc", title.lower()):
                handle_fed_document(conn, env, it, vix, dry_run=dry_run)
                continue
            tpl = scoring.match_template(title)
            if tpl is None:
                store_news(conn, source_id, title, it["link"],
                           it["pub_ts"])
                continue
            prior = conn.execute(
                "SELECT COUNT(*) FROM news_items WHERE template=? AND "
                "fetched_ts>?", (tpl["id"], time.time() - 90 * 86400)
                ).fetchone()[0]
            res = scoring.score_headline(title, source_id,
                                         prior_90d_same_template=prior,
                                         vix=vix, template=tpl)
            nid = store_news(conn, source_id, title, it["link"],
                             it["pub_ts"], result=res,
                             note=f"template={tpl['id']}")
            if nid and res:
                new_scored += 1
                topic = f"tpl:{tpl['id']}:{topic_entity(title)}"
                if maybe_alert(conn, env, topic, res, title, source_id,
                               title, dry_run=dry_run):
                    conn.execute("UPDATE news_items SET pushed=1 "
                                 "WHERE id=?", (nid,))
                    conn.commit()
                    log(f"PUSH headline [{tpl['id']}] eff="
                        f"{res['effective']}: {title[:80]}")
    return new_scored


def handle_fed_document(conn, env, item, vix, dry_run=False):
    """Fed RSS FOMC items: statements are scored by the V1 guidance
    proxy (text diff vs previous statement); minutes are recorded
    watch-only (no text-vs-expectations rule exists in the rubric for
    minutes - documented limitation)."""
    title = item["title"]
    low = title.lower()
    if "minutes" in low:
        store_news(conn, "fed_rss", title, item["link"], item["pub_ts"],
                   note="FOMC minutes: recorded watch-only (no scoring "
                        "rule for minutes in frozen rubric)")
        return
    if "statement" not in low and "monetary policy" not in low:
        store_news(conn, "fed_rss", title, item["link"], item["pub_ts"])
        return
    # Statement: fetch the press-release page text and diff.
    try:
        raw = sources.http_get(item["link"])
        text = re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "ignore"))
        text = html.unescape(re.sub(r"\s+", " ", text))
        m = re.search(r"For release at.*?(\d{1,2}:\d{2} p\.m\..*?)?"
                      r"(Recent indicators|The Committee|Information received)",
                      text)
        stmt = text[m.start():m.start() + 6000] if m else text[:6000]
    except Exception as exc:
        log(f"WARNING: FOMC statement fetch failed: {exc}")
        store_news(conn, "fed_rss", title, item["link"], item["pub_ts"],
                   note=f"statement fetch failed: {exc}")
        return
    prev_stmt = meta_get(conn, "last_fomc_statement")
    if prev_stmt:
        ratio = difflib.SequenceMatcher(
            None, prev_stmt.split(), stmt.split()).ratio()
        diff_ratio = 1.0 - ratio
    else:
        diff_ratio = 0.0   # first statement seen: baseline, no shift claim
    res = scoring.score_fomc_statement(diff_ratio, vix=vix)
    res["label"] = "FOMC声明｜美联储文件链"
    nid = store_news(conn, "fed_rss", title, item["link"], item["pub_ts"],
                     result={**res, "template": "fomc_statement"},
                     note=f"diff_ratio={res['diff_ratio']} {res['note']}")
    meta_set(conn, "last_fomc_statement", stmt)
    if nid:
        fact = (f"FOMC 声明发布；与上期声明文本差异 "
                f"{res['diff_ratio']*100:.0f}%（{res['note']}）")
        if maybe_alert(conn, env, f"fomc_statement:{now_cst():%Y-%m-%d}",
                       res, title, "fed_rss", fact, dry_run=dry_run):
            conn.execute("UPDATE news_items SET pushed=1 WHERE id=?",
                         (nid,))
            conn.commit()
            log(f"PUSH fomc statement eff={res['effective']}")


# --------------------------------------------------------------- EDGAR
def process_edgar(conn, env, vix, dry_run=False):
    """Throttled to 30 min. Two channels:
    (a) full-text search for abnormal-filing keywords (receivership /
        bankruptcy / halted withdrawals) - primary filings, D2=3;
    (b) watchlist submissions: new 8-K filings are archived; an 8-K
        whose headline text hits a template is scored, others stored.
    SEC enforcement actions arrive via the sec_press RSS feed."""
    last = meta_get(conn, "edgar_checked_ts")
    if last and time.time() - float(last) < 1800:
        return
    meta_set(conn, "edgar_checked_ts", str(time.time()))
    for query in ("receivership", "bankruptcy", "halts withdrawals"):
        try:
            data = sources.fetch_edgar_fts(query)
            hits = (data.get("hits") or {}).get("hits") or []
        except Exception as exc:
            fetch_log(conn, "edgar_fts", 0, f"{query}: {exc}")
            continue
        fresh = 0
        today = now_cst().strftime("%Y-%m-%d")
        for h in hits[:20]:
            src = h.get("_source") or {}
            filed = src.get("file_date") or ""
            if filed < today:
                continue
            name = (src.get("display_names") or [""])[0]
            title = f"8-K abnormal filing ({query}): {name}"
            tpl = scoring.match_template(
                f"bank fdic receivership bankruptcy {query}")
            res = scoring.score_headline(title, "edgar_fts", vix=vix,
                                         template=tpl) if tpl else None
            nid = store_news(conn, "edgar_fts", title,
                             f"https://www.sec.gov/cgi-bin/browse-edgar?"
                             f"action=getcompany&company={name}",
                             None, result=res, note=f"fts query={query}")
            if nid:
                fresh += 1
                if res and maybe_alert(conn, env,
                                       f"tpl:edgar:{query}", res, title,
                                       "edgar_fts", title,
                                       dry_run=dry_run):
                    conn.execute("UPDATE news_items SET pushed=1 "
                                 "WHERE id=?", (nid,))
                    conn.commit()
        fetch_log(conn, "edgar_fts", 1, f"{query}: {fresh} fresh hits")
    # (b) watchlist 8-K archive
    new8k = 0
    for sym, info in C.EARNINGS_WATCHLIST.items():
        try:
            data = sources.fetch_edgar_submissions(info["cik"])
            recent = (data.get("filings") or {}).get("recent") or {}
            forms = recent.get("form") or []
            dates = recent.get("filingDate") or []
            accs = recent.get("accessionNumber") or []
            for form, fdate, acc in zip(forms, dates, accs):
                if form != "8-K" or fdate < now_cst().strftime("%Y-%m-%d"):
                    continue
                key = f"seen8k:{acc}"
                if meta_get(conn, key):
                    continue
                meta_set(conn, key, "1")
                store_news(conn, "edgar_fts",
                           f"{sym} 8-K filed {fdate} ({acc})",
                           f"https://www.sec.gov/cgi-bin/browse-edgar?"
                           f"action=getcompany&CIK={info['cik']}&type=8-K",
                           None, note="watchlist 8-K archive")
                new8k += 1
        except Exception as exc:
            fetch_log(conn, "edgar_subm", 0, f"{sym}: {exc}")
    fetch_log(conn, "edgar_subm", 1, f"{new8k} new watchlist 8-K")


# ------------------------------------------------------------- earnings
def process_earnings(conn, env, vix, dry_run=False):
    """Throttled to 30 min. Nasdaq earnings calendar carries reported
    EPS ('eps') and 'surprise' % for released names - verified live
    2026-11-17. Guidance deviation is NOT in the API, so live D1 rests
    on EPS surprise only (documented limitation: a pure guidance
    shock like NVDA 2023-05 would be caught only via the guidance_
    shock RSS template or an extreme EPS print)."""
    last = meta_get(conn, "earnings_checked_ts")
    if last and time.time() - float(last) < 1800:
        return
    meta_set(conn, "earnings_checked_ts", str(time.time()))
    today = datetime.now(ET).date()
    for delta in (-1, 0, 1):
        day = today + timedelta(days=delta)
        ds = day.isoformat()
        try:
            rows_ = sources.fetch_nasdaq_earnings(ds)
        except Exception as exc:
            fetch_log(conn, "nasdaq_earnings", 0, f"{ds}: {exc}")
            continue
        for r in rows_:
            sym = r.get("symbol")
            if sym not in C.EARNINGS_WATCHLIST:
                continue
            eps_f = parse_num(r.get("epsForecast"))
            conn.execute(
                "INSERT OR IGNORE INTO earnings_watch (symbol, date, "
                "name, eps_forecast) VALUES (?,?,?,?)",
                (sym, ds, r.get("name"), eps_f))
            eps_a = parse_num(r.get("eps"))
            if eps_a is None:
                continue
            cur = conn.execute("SELECT status FROM earnings_watch WHERE "
                               "symbol=? AND date=?", (sym, ds)).fetchone()
            if cur and cur[0] == "scored":
                continue
            surprise = parse_num(r.get("surprise"))
            res = scoring.score_earnings(sym, eps_a, eps_f,
                                         surprise_pct=surprise, vix=vix)
            conn.execute(
                "UPDATE earnings_watch SET eps_actual=?, surprise_pct=?, "
                "status='scored', effective=?, band=?, note=? WHERE "
                "symbol=? AND date=?",
                (eps_a, res["surprise_pct"], res["effective"], res["band"],
                 f"dims={res['dims']}", sym, ds))
            conn.commit()
            res2 = dict(res)
            res2["label"] = f"财报｜{sym} {r.get('name') or ''}"
            fact = (f"{sym} 财报发布：EPS 实际 {eps_a} vs 预期 {eps_f}"
                    f"（surprise {res['surprise_pct']:+}%）")
            if maybe_alert(conn, env, f"earn:{sym}:{ds}", res2,
                           f"{sym} earnings", "earnings_ir", fact,
                           dry_run=dry_run):
                log(f"PUSH earnings {sym} eff={res['effective']}")
            else:
                log(f"earnings scored {sym} {ds}: eff={res['effective']} "
                    f"band={res['band']}")
        fetch_log(conn, "nasdaq_earnings", 1, f"{ds} scanned")


# -------------------------------------------------------------- cascade
def process_cascade(conn, env, dry_run=False):
    """Tier 2 cascade track - PROXY signal. Free sources carry no real
    liquidation feed; triggers are price/volume only and the alert
    text says so. |1h| >= 4% alone, or >= 2.5% with >= 3x volume."""
    for sym in ("BTCUSDT", "ETHUSDT"):
        try:
            klines = sources.fetch_binance_klines(sym, "1h", 30)
        except Exception as exc:
            fetch_log(conn, "cascade", 0, f"{sym}: {exc}")
            continue
        if len(klines) < 26:
            continue
        closed = klines[:-1]           # last element is in-progress
        last = closed[-1]
        o, c, qv = float(last[1]), float(last[4]), float(last[7])
        chg = (c / o - 1) * 100.0
        vols = [float(k[7]) for k in closed[-25:-1]]
        mean_vol = sum(vols) / len(vols) if vols else 0.0
        volx = qv / mean_vol if mean_vol else 0.0
        strong = abs(chg) >= C.CASCADE_1H_PCT
        proxy = abs(chg) >= C.CASCADE_PROXY_PCT and volx >= C.CASCADE_PROXY_VOLX
        if not (strong or proxy):
            continue
        direction = "down" if chg < 0 else "up"
        st = conn.execute("SELECT last_ts, last_dir FROM cascade_state "
                          "WHERE symbol=?", (sym,)).fetchone()
        now = time.time()
        if st and now - st[0] < C.CASCADE_COOLDOWN_H * 3600 \
                and st[1] == direction:
            continue
        kind = "强触发" if strong else "代理触发(量价)"
        base = sym.replace("USDT", "")
        msg = (f"🚨 级联轨告警·非新闻｜{base} 1h {chg:+.2f}%\n"
               f"触发类型：{kind}｜1h 成交量 {volx:.1f}x 于 24h 均值\n"
               f"首发源：Binance 行情（级联轨 V4）\n"
               f"{base} 现价 ${c:,.0f}，单小时价格/成交量突变，疑似杠杆"
               f"级联或流动性事件。\n"
               f"快照：{price_snapshot()}\n"
               f"⚠️ 代理信号：免费数据源无真实清算额，本告警由价格+"
               f"成交量突变近似，不代表已核实的清算规模。")
        ok, _ = send_telegram(env, msg, dry_run=dry_run)
        if ok:
            conn.execute("INSERT OR REPLACE INTO cascade_state VALUES "
                         "(?,?,?)", (sym, now, direction))
            conn.commit()
            log(f"PUSH cascade {sym} 1h {chg:+.2f}% volx={volx:.1f}")


# ----------------------------------------------------------------- poll
def run_poll(conn, env, dry_run=False):
    vix = get_vix_prev(conn)
    log(f"poll start (pre-day VIX={vix})")
    last_cal = meta_get(conn, "calendar_refreshed_ts")
    if not last_cal or time.time() - float(last_cal) > 6 * 3600:
        refresh_calendar(conn)
    process_scheduled(conn, env, vix, dry_run=dry_run)
    process_rss_feeds(conn, env, vix, dry_run=dry_run)
    process_edgar(conn, env, vix, dry_run=dry_run)
    process_earnings(conn, env, vix, dry_run=dry_run)
    process_cascade(conn, env, dry_run=dry_run)
    n_news = conn.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    n_push = conn.execute("SELECT COUNT(*) FROM news_items WHERE "
                          "pushed=1").fetchone()[0]
    log(f"poll done: archive={n_news} items, pushed={n_push}")


def test_push(env):
    """Send ONE sample alert in the exact push format, clearly
    labelled as an onboarding test. Uses the A1 replay's score so the
    sample numbers are real engine output, not invented."""
    res = scoring.score_scheduled("cpi_core_mm", actual=0.6, consensus=0.5,
                                  previous=0.6, prev2=0.6, trend_flip=True,
                                  vix=33.55)
    dims = res["dims"]
    msg = (f"🧪 上线测试｜首发冲击探测器已部署（本条为测试消息，非真实告警）\n"
           f"🚨 首发冲击告警｜核心CPI(月率)｜2022-10-13 回放样例\n"
           f"有效分 {res['effective']}（D1 {dims['d1']} · D2 {dims['d2']} · "
           f"D3 {dims['d3']} · D4 {dims['d4']} · D5 {dims['d5']} · "
           f"乘数 {res['mult']}）\n"
           f"首发源：官方定时数据(Nasdaq回填)\n"
           f"样例事实：核心CPI月率实际 0.6% vs 预期 0.5%，核心年率创40年新高\n"
           f"快照：{price_snapshot()}")
    ok, mid = send_telegram(env, msg)
    log(f"test push ok={ok} message_id={mid}")
    return ok, mid


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env()
    if "--test-push" in args:
        ok, _ = test_push(env)
        sys.exit(0 if ok else 1)
    conn = db_connect()
    if "--once" in args:
        run_poll(conn, env, dry_run=dry_run)
        return
    log("first-shock detector starting (poll every "
        f"{C.POLL_SECONDS}s)")
    while True:
        try:
            run_poll(conn, env, dry_run=dry_run)
        except Exception as exc:
            log(f"ERROR: poll failed: {exc}")
        time.sleep(C.POLL_SECONDS)


if __name__ == "__main__":
    main()
