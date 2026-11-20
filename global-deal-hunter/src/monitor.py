#!/usr/bin/env python3
"""Wool Monitor - Telegram bot.

First principle (Anthony, 2026-11-19): NEVER MISS A DEAL. If an
item is a deal in one of the two scopes (CRYPTO / VPS - SOFT was
cut on 2026-11-20), it gets pushed - there are no score floors,
no per-feed or per-category caps, no digest thinning.
Concretely:

- Every poll round (2h, systemd timer) pushes ALL new deals from
  all sources, grouped by category, split into as many Telegram
  messages as needed.
- A row is marked pushed only after its message is confirmed
  sent. Anything left unpushed (send failure, crash, downtime)
  is swept and re-pushed by the next round (up to 7 days old).
- A newly added source pushes its still-fresh items (<=48h, or
  undated live listings) once on its seed round, so expanding
  coverage never silently swallows live deals.
- The only things never pushed are not deals at all: checker
  tools / reviews / tutorials / news recaps (BLOCKED_WORDS) and
  buy/sell/second-hand/question posts (NEGATIVE_WORDS, filtered
  at ingest). Blocked rows are marked pushed=3 so the sweep
  never resurrects them.

STRICT sources (general deal sites) are gated at ingest by
title keywords - only items whose title proves they belong to
one of the two scopes enter the DB at all.

Push briefs MUST be Chinese (Anthony, 2026-11-20, hard rule):
titles are translated first (MyMemory, via the shared
common.translate_zh), lazily at push time, cached in the DB.
Proper-noun titles get a composed Chinese brief ("<name> 空投
项目"); a descriptive title that fails translation is HELD -
left pending and retried next round - never pushed in English.

Every push also carries a one-line Chinese intro (Anthony,
2026-11-20: "带简介推"): the feed description, translated and
truncated, cached in the DB as intro_zh. When no usable
description exists (or it will not translate), a composed
Chinese category intro is used - an English intro never pushes.

Credentials from ../.env (chmod 600, never logged). Stdlib only.

Usage:
  python3 -m src.monitor --once [--dry-run]   one poll round
  python3 -m src.monitor --test-push          send one test message
  python3 -m src.monitor --push-pending       sweep unpushed rows now
  python3 -m src.monitor --rescore            recompute stored rows
  python3 -m src.monitor                      loop mode (2h sleep)
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import config as C
from . import sources
from .common import now_cst, log, load_env, meta_get, meta_set, \
    fetch_log, send_telegram, translate_zh

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")
_CAT_ORDER = {cat: i for i, cat in enumerate(C.CATEGORIES)}


# ------------------------------------------------------- classify/score
_AMOUNT_RE = re.compile(
    r"(A\$|AU\$|C\$|CA\$|US\$|USD|EUR|GBP|[$€£¥])\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s?(USD|EUR|GBP|美元|欧元|英镑|[$€£¥])")
_PCT_RES = [re.compile(r"(\d{1,3})\s?%\s?off", re.I),
            re.compile(r"save\s?(?:up to\s?)?(\d{1,3})\s?%", re.I),
            re.compile(r"(\d{1,3})\s?%\s?(?:rabatt|off|reduction)", re.I),
            re.compile(r"省\s?(\d{1,3})\s?%"),
            re.compile(r"(\d{1,3})\s?%\s?折扣")]
_EUR_FMT_RE = re.compile(
    r"(\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})\s?(?:€|EUR|欧元)"
    r"|(?:€|EUR)\s?(\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})")


def _num_to_float(num, cur):
    """European EUR amounts use '.' as thousands separator and ','
    as decimal mark (2.212,06 EUR) - misreading the comma once
    turned a EUR 2,212 laptop into a $22,902 'value'."""
    if cur in ("€", "EUR"):
        if "." in num and "," in num:
            num = num.replace(".", "").replace(",", ".")
        elif re.search(r",\d{2}$", num):
            num = num.replace(",", ".")
        else:
            num = num.replace(",", "")
    else:
        num = num.replace(",", "")
    return float(num)


def parse_value(text):
    """Max monetary amount in the TITLE, rough USD, capped.
    Titles only - descriptions carry other products' prices.
    The score is used for ordering inside a batch, never gating."""
    text = text or ""
    best = 0.0
    for m in _EUR_FMT_RE.finditer(text):
        num = (m.group(1) or m.group(2)).replace(".", "") \
                                        .replace(",", ".")
        try:
            val = float(num) * C.FX.get("€", 1.08)
        except ValueError:
            continue
        if 0 < val < 100000:
            best = max(best, val)
    for m in _AMOUNT_RE.finditer(text):
        cur = m.group(1) or m.group(4)
        num = m.group(2) or m.group(3)
        if cur in ("美元",):
            cur = "$"
        elif cur in ("欧元",):
            cur = "€"
        elif cur in ("英镑",):
            cur = "£"
        try:
            val = _num_to_float(num, cur) * C.FX.get(cur, 1.0)
        except (TypeError, ValueError):
            continue
        if 0 < val < 100000:
            best = max(best, val)
    return round(min(best, C.VALUE_CAP_USD), 2)


def parse_pct(text):
    best = 0
    for rx in _PCT_RES:
        for m in rx.finditer(text or ""):
            try:
                best = max(best, min(int(m.group(1)), 95))
            except (TypeError, ValueError):
                continue
    return best


def is_free(text):
    low = " " + (text or "").lower() + " "
    return any(w in low for w in C.FREE_WORDS)


def _kw_match(text_low, cat, kws):
    for kw in kws:
        if kw not in text_low:
            continue
        if kw == "kraken" and any(h in text_low for h in C.KRAKEN_HW_WORDS):
            continue  # NZXT Kraken cooler, not the exchange
        return True
    return False


def classify(text, default):
    """Dedicated feeds: title+desc keywords, else the feed default.
    The result is always one of the two categories."""
    low = (text or "").lower()
    for cat, kws in C.KEYWORDS:
        if _kw_match(low, cat, kws):
            return cat
    return default


def classify_title(title):
    """STRICT feeds: TITLE keywords only. Returns a category or
    None (item does not provably belong to the two scopes)."""
    low = (title or "").lower()
    for cat, kws in C.KEYWORDS:
        if _kw_match(low, cat, kws):
            return cat
    return None


def score_deal(value_usd, pct, free, tier, negative=False):
    s = min(value_usd, 500) / 10.0
    s += min(pct, 90) * 0.3
    if free:
        s += 15
    if tier == 1:
        s += 5
    if negative:
        s -= 25
    return round(s, 1)


def is_blocked(title):
    """Not-a-deal content (checker tools / reviews / tutorials /
    news recaps) never pushes. Deliberately minimal - see config."""
    low = (title or "").lower()
    return any(w in low for w in C.BLOCKED_WORDS)


def has_negative(title):
    low = (title or "").lower()
    return any(w in low for w in C.NEGATIVE_WORDS)


def title_allowed(feed_id, title):
    req = C.TITLE_REQUIRED.get(feed_id)
    if not req:
        return True
    low = title.lower()
    return any(w in low for w in req)


# --------------------------------------------------------- link hygiene
def normalize_link(url):
    """Canonical form for storage + dedupe, or None if unusable."""
    if not url or len(url) > 2000:
        return None
    try:
        p = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    if p.username or p.password:
        return None
    qs = [(k, v) for k, v in
          urllib.parse.parse_qsl(p.query, keep_blank_values=True)
          if not k.lower().startswith("utm_")
          and k.lower() not in C.TRACKING_PARAMS]
    path = p.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return urllib.parse.urlunsplit(
        (p.scheme.lower(), p.hostname.lower(), path,
         urllib.parse.urlencode(qs), ""))


def domain_allowed(feed_id, link):
    domains = C.ALLOWED_DOMAINS.get(feed_id)
    if not domains:
        return True
    host = (urllib.parse.urlsplit(link).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


# ------------------------------------------------------------------ DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY, feed_id TEXT, source TEXT, region TEXT,
        title TEXT, link TEXT, category TEXT, value_usd REAL, pct INT,
        free INT, score REAL, pub_ts REAL, fetched_ts REAL,
        expiry_ts REAL, pushed INT DEFAULT 0, seeded INT DEFAULT 0,
        title_zh TEXT, desc TEXT, intro_zh TEXT)""")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    for col in ("desc", "intro_zh"):  # migrate pre-intro DBs
        if col not in cols:
            conn.execute(f"ALTER TABLE items ADD COLUMN {col} TEXT")
    conn.commit()
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, feed TEXT, ok INT, detail TEXT)""")
    return conn


def insert_item(conn, feed, it, seeded):
    """Return the row dict if genuinely new, else None. STRICT
    feeds (default None): items whose title hits no keyword are
    dropped here and never enter the DB."""
    link = normalize_link(it["link"])
    if link is None or not domain_allowed(feed[0], link):
        return None
    iid = hashlib.sha1(link.encode()).hexdigest()
    if conn.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
        return None
    if feed[5] is None:
        cat = classify_title(it["title"])
        if cat is None:
            return None
    else:
        text = " ".join([it["title"], it.get("desc", ""),
                         " ".join(it.get("cats", []))])
        cat = classify(text, feed[5])
    value = parse_value(it["title"])
    if it.get("value_hint"):
        value = max(value, min(it["value_hint"], C.VALUE_CAP_USD))
    pct = parse_pct(it["title"])
    free = is_free(it["title"] + " " + it.get("desc", ""))
    score = score_deal(value, pct, free, feed[4],
                       negative=has_negative(it["title"]))
    desc = re.sub(r"\s+", " ", it.get("desc", "") or "").strip()[:500]
    row = {"id": iid, "feed_id": feed[0], "source": feed[1],
           "region": feed[2], "title": it["title"], "link": link,
           "category": cat, "value_usd": value, "pct": pct,
           "free": 1 if free else 0, "score": score,
           "tier": feed[4], "expiry_ts": it.get("expiry_ts"),
           "pub_ts": it.get("pub_ts"), "title_zh": None,
           "desc": desc, "intro_zh": None}
    conn.execute(
        "INSERT INTO items (id, feed_id, source, region, title, link,"
        " category, value_usd, pct, free, score, pub_ts, fetched_ts,"
        " expiry_ts, pushed, seeded, desc)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, feed[0], feed[1], feed[2], it["title"], link, cat,
         value, pct, 1 if free else 0, score, it.get("pub_ts"),
         time.time(), it.get("expiry_ts"), 0, 1 if seeded else 0,
         desc))
    conn.commit()
    return row


# ------------------------------------------------------------ feed health
def known_feeds(conn):
    raw = meta_get(conn, "known_feeds")
    if raw is None:
        ids = [r[0] for r in
               conn.execute("SELECT DISTINCT feed_id FROM items")]
        meta_set(conn, "known_feeds", json.dumps(ids))
        return set(ids)
    return set(json.loads(raw))


def health_get(conn):
    raw = meta_get(conn, "health")
    return json.loads(raw) if raw else {}


def health_update(conn, health, feed_id, ok):
    h = health.get(feed_id, {"fails": 0})
    if ok:
        h["fails"] = 0
        h["last_ok"] = time.time()
        h.pop("paused_until", None)
    else:
        h["fails"] = h.get("fails", 0) + 1
    health[feed_id] = h
    meta_set(conn, "health", json.dumps(health))


def record_failure(conn, health, feed_id, rate_limited=False,
                   retry_after=None):
    health_update(conn, health, feed_id, False)
    h = health[feed_id]
    now = time.time()
    if rate_limited:
        pause = max(60, min(retry_after or C.RATE_LIMIT_DEFAULT_PAUSE,
                            C.RATE_LIMIT_MAX_PAUSE))
        h["paused_until"] = now + pause
    elif h.get("fails", 0) >= C.FAIL_PAUSE_AFTER:
        h["paused_until"] = now + C.FAIL_PAUSE_SECONDS
    meta_set(conn, "health", json.dumps(health))


def health_lines(conn):
    health = health_get(conn)
    names = {f[0]: f[1] for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES}
    bad = [(names.get(fid, fid), h) for fid, h in health.items()
           if h.get("fails", 0) >= 2]
    bad.sort(key=lambda x: -x[1].get("fails", 0))
    lines = []
    for n, h in bad:
        line = f"⚠️ 源健康：{n} 已连续失败 {h['fails']} 轮"
        if h.get("paused_until", 0) > time.time():
            until = datetime.fromtimestamp(h["paused_until"], CST)
            line += f"（已自动退避，{until.strftime('%H:%M')} 后重试）"
        lines.append(line)
    return lines


# ---------------------------------------------------------- translation
_CJK_RE = re.compile(r"[一-鿿]")

# Composed-brief suffixes for proper-noun titles (a project or
# product name has nothing to translate; the brief is the name
# plus what it IS, in Chinese).
_NAME_SUFFIX = {"CRYPTO": "空投项目", "VPS": "VPS 优惠"}


def _name_brief(row):
    """Chinese brief for a name-like title ("Flop Labs" ->
    "Flop Labs 空投项目"), or None when the title is a real
    descriptive sentence that needs actual translation."""
    title = (row.get("title") or "").strip()
    if not title or _CJK_RE.search(title):
        return None
    if len(title) > 40 or len(title.split()) > 5:
        return None
    suffix = _NAME_SUFFIX.get(row.get("category"), "")
    return f"{title} {suffix}".strip()


def _has_chinese(row):
    return bool(_CJK_RE.search(_brief(row)))


def ensure_translations(conn, rows, env=None):
    """Fill row["title_zh"] and row["intro_zh"] for rows about to
    be pushed via the shared MyMemory helper, cached back to the
    DB. Name-like titles fall back to a composed Chinese brief.
    Rows that still have no Chinese brief afterwards are HELD by
    push_batch (never pushed in English). Intros fall back to a
    composed Chinese category intro (see _intro), so a missing
    intro translation never holds a push."""
    done = intros = 0
    for r in rows:
        if not (r.get("title_zh") or "").strip():
            zh = translate_zh(r.get("title", ""), env=env, timeout=10)
            if not zh:
                zh = _name_brief(r)
            if zh:
                r["title_zh"] = zh
                conn.execute("UPDATE items SET title_zh=? WHERE id=?",
                             (zh, r["id"]))
                done += 1
        if not (r.get("intro_zh") or "").strip():
            desc = _intro_source(r)
            if desc and not _CJK_RE.search(desc):
                zh = translate_zh(desc[:300], env=env, timeout=10)
                if zh:
                    r["intro_zh"] = zh
                    conn.execute(
                        "UPDATE items SET intro_zh=? WHERE id=?",
                        (zh, r["id"]))
                    intros += 1
    if done or intros:
        conn.commit()
    if rows:
        log(f"translated {done}/{len(rows)} push titles, "
            f"{intros} intros")


# ------------------------------------------------------------- messages
# Push format (Anthony, 2026-11-19; intro added 2026-11-20): a
# Chinese brief, a one-line Chinese intro, and the link - no
# category labels, no original title, no value/discount tags, no
# source/region, no batch header. Nothing else.
BRIEF_MAX_CHARS = 60
INTRO_MAX_CHARS = 90

_INTRO_GENERIC = {
    "CRYPTO": "加密空投活动，点链接看参与方式和领取条件。",
    "VPS": "VPS/云主机优惠，点链接看配置、价格和购买方式。",
}


def _brief(row):
    zh = (row.get("title_zh") or "").strip()
    brief = zh if zh and zh != (row.get("title") or "").strip() \
        else (row.get("title") or "").strip()
    if len(brief) > BRIEF_MAX_CHARS:
        brief = brief[:BRIEF_MAX_CHARS] + "…"
    return brief


def _clean_desc(text):
    t = re.sub(r"https?://\S+", " ", text or "")
    return re.sub(r"\s+", " ", t).strip()


def _intro_source(row):
    """Raw intro text: the stored feed description, minus a
    leading repeat of the title itself."""
    desc = _clean_desc(row.get("desc"))
    title = (row.get("title") or "").strip()
    if desc and title and desc.lower().startswith(title.lower()):
        desc = desc[len(title):].lstrip(" :：-—|·")
    return desc


def _generic_intro(row):
    return _INTRO_GENERIC.get(row.get("category"),
                              "点链接看活动详情。")


# Airdrop listing descriptions are formulaic ("Crypto airdrop
# (ongoing) on Airdrops.io: Sign Up, Trade & Collect Points") -
# the farming actions translate deterministically with a phrase
# table, no API needed. This keeps the intro informative even
# while MyMemory is rate-limited (429s seen live 2026-11-20).
_ACTION_PHRASES = [
    ("claim testnet tokens", "领取测试网代币"),
    ("join waitlist", "加入候补名单"),
    ("waitlist", "加入候补名单"),
    ("sign up", "注册账号"),
    ("enable trading", "开通交易"),
    ("collect points", "收集积分"),
    ("earn points", "赚取积分"),
    ("provide lp", "提供流动性"),
    ("liquidity", "提供流动性"),
    ("refer friends", "邀请好友"),
    ("refer", "邀请好友"),
    ("bridge", "跨链桥转资产"),
    ("swap", "币币兑换"),
    ("trade", "参与交易"),
    ("stake", "质押代币"),
    ("deposit", "充值入金"),
    ("follow", "关注官方账号"),
    ("launchpad", "参与发射台"),
    ("dapp", "使用链上应用"),
    ("testnet", "测试网交互"),
]


def _actions_intro(row):
    """Composed intro from an airdrop listing's action list, or
    "" when the description carries no known actions."""
    if row.get("category") != "CRYPTO":
        return ""
    desc = _intro_source(row).lower()
    if "airdrop" not in desc:
        return ""
    found = []
    for en, zh in _ACTION_PHRASES:
        if en in desc and zh not in found:
            found.append(zh)
    if not found:
        return ""
    return "加密空投进行中，参与方式：" + "、".join(found[:5]) + "。"


def _intro(row):
    """The one-line Chinese intro for a push. Preference order:
    translated description (intro_zh) -> Chinese description as
    stored -> composed category intro. Always Chinese."""
    zh = (row.get("intro_zh") or "").strip()
    if zh:
        text = _clean_desc(zh)
    else:
        desc = _intro_source(row)
        if desc and _CJK_RE.search(desc):
            text = desc
        else:
            text = _actions_intro(row) or _generic_intro(row)
    if not text or text == _brief(row):
        text = _generic_intro(row)
    if len(text) > INTRO_MAX_CHARS:
        text = text[:INTRO_MAX_CHARS] + "…"
    return text


def _line(row):
    return f"{_brief(row)}\n简介：{_intro(row)}\n{row['link']}"


def chunk_rows(rows):
    """Sort rows (category order, score desc inside a category)
    and split into messages of at most PUSH_CHUNK_CHARS, each
    message holding only brief+link blocks.
    Returns [(message_text, [row, ...]), ...]."""
    rows = sorted(rows, key=lambda r: (_CAT_ORDER.get(r["category"], 9),
                                       -r["score"]))
    messages, cur, cur_set = [], [], []
    for r in rows:
        block = _line(r)
        trial = cur + [block]
        if len("\n\n".join(trial)) > C.PUSH_CHUNK_CHARS and cur:
            messages.append(("\n\n".join(cur), cur_set))
            cur, cur_set = [block], [r]
        else:
            cur, cur_set = trial, cur_set + [r]
    if cur:
        messages.append(("\n\n".join(cur), cur_set))
    return messages


def push_batch(conn, env, rows, dry_run=False):
    """Push ALL rows (chunked). Rows are marked pushed=1 only for
    chunks Telegram confirmed; on the first failed chunk the rest
    stay pending for the sweep. Rows whose brief is not Chinese
    yet are HELD (left pending, retried next round) - an English
    brief never pushes. Returns the number pushed."""
    if not rows:
        return 0
    ensure_translations(conn, rows, env)
    ready = [r for r in rows if _has_chinese(r)]
    held = len(rows) - len(ready)
    if held:
        log(f"held {held} rows: no Chinese brief yet, "
            f"retry next round (never push English)")
    rows = ready
    if not rows:
        return 0
    pushed = 0
    for text, chunk in chunk_rows(rows):
        ok, _ = send_telegram(env, text, dry_run)
        if not ok:
            log(f"push batch stopped: {len(rows) - pushed} rows "
                f"left pending for sweep")
            break
        if not dry_run:  # a dry run must never mark rows as pushed
            for r in chunk:
                conn.execute("UPDATE items SET pushed=1 WHERE id=?",
                             (r["id"],))
            conn.commit()
        pushed += len(chunk)
    return pushed


def mark_blocked(conn, rows):
    for r in rows:
        conn.execute("UPDATE items SET pushed=3 WHERE id=?", (r["id"],))
    if rows:
        conn.commit()


_ROW_COLS = ["id", "feed_id", "source", "region", "title", "link",
             "category", "value_usd", "pct", "free", "score",
             "expiry_ts", "title_zh", "desc", "intro_zh",
             "fetched_ts"]


def sweep_pending(conn, env, dry_run=False, before_ts=None):
    """Re-push every deal that entered the DB but was never
    confirmed pushed (send failures, crashes, downtime). Rows
    older than SWEEP_MAX_AGE_DAYS expire silently (pushed=4).
    This is the no-miss guarantee; it runs at the end of every
    round for rows fetched before the round started."""
    now = time.time()
    cutoff = now - C.SWEEP_MAX_AGE_DAYS * 86400
    conn.execute("UPDATE items SET pushed=4 WHERE pushed=0 AND "
                 "seeded=0 AND fetched_ts < ?", (cutoff,))
    conn.commit()
    q = ("SELECT id, feed_id, source, region, title, link, category,"
         " value_usd, pct, free, score, expiry_ts, title_zh, desc,"
         " intro_zh, fetched_ts"
         " FROM items WHERE pushed=0 AND seeded=0")
    args = []
    if before_ts is not None:
        q += " AND fetched_ts < ?"
        args.append(before_ts)
    rows = [dict(zip(_ROW_COLS, r)) for r in conn.execute(q, args)]
    rows = [r for r in rows if not is_blocked(r["title"])]
    if not rows:
        return 0
    n = push_batch(conn, env, rows, dry_run)
    if n:
        log(f"sweep pushed {n} pending rows")
    return n


# ----------------------------------------------------------------- poll
def _fetch_one(task):
    kind, feed = task
    try:
        if kind == "json":
            items = sources.fetch_json_source(feed[0], feed[3])
        elif kind == "web":
            items = sources.fetch_web_source(feed[0], feed[3])
        else:
            items = sources.fetch_feed(feed[3])
        return feed, items, None, False, None
    except sources.RateLimitedError as exc:
        return feed, [], "rate limited", True, exc.retry_after
    except Exception as exc:
        return feed, [], f"{type(exc).__name__}: {exc}", False, None


def all_sources():
    return ([("rss", f) for f in C.FEEDS]
            + [("json", f) for f in C.JSON_SOURCES]
            + [("web", f) for f in C.WEB_SOURCES])


def run_round(conn, env, dry_run=False):
    round_start = time.time()
    now = round_start
    known = known_feeds(conn)
    health = health_get(conn)
    new_rows, seed_fresh = [], []
    seeded_feeds = []
    tasks = []
    for task in all_sources():
        fid = task[1][0]
        if health.get(fid, {}).get("paused_until", 0) > now:
            until = datetime.fromtimestamp(
                health[fid]["paused_until"], CST)
            log(f"feed {fid}: backing off until "
                f"{until.strftime('%H:%M')}, skipped")
            continue
        tasks.append(task)
    with ThreadPoolExecutor(max_workers=6) as ex:
        for feed, items, err, limited, ra in ex.map(_fetch_one, tasks):
            fid = feed[0]
            if err or not items:
                detail = err or "empty feed (anomaly)"
                fetch_log(conn, fid, False, detail)
                record_failure(conn, health, fid, limited, ra)
                log(f"feed {fid} FAILED: {detail}")
                continue
            health_update(conn, health, fid, True)
            seed_mode = fid not in known
            kept = 0
            for it in items:
                if it.get("pub_ts") and \
                        now - it["pub_ts"] > C.ITEM_MAX_AGE_H * 3600 \
                        and not (it.get("expiry_ts")
                                 and it["expiry_ts"] > now):
                    continue  # old, unless a live promotion window
                if not title_allowed(fid, it["title"]):
                    continue
                if has_negative(it["title"]):
                    continue  # buy/sell/question post, not a deal
                kept += 1
                row = insert_item(conn, feed, it, seeded=seed_mode)
                if row is None:
                    continue
                if not seed_mode:
                    new_rows.append(row)
                elif it.get("pub_ts") is None or \
                        now - it["pub_ts"] <= C.SEED_PUSH_MAX_AGE_H * 3600:
                    seed_fresh.append(row)  # live deal from a new source
            fetch_log(conn, fid, True, f"items={len(items)} kept={kept}")
            log(f"feed {fid}: {len(items)} items, {kept} kept"
                + (" (seed pass)" if seed_mode else ""))
            if seed_mode:
                known.add(fid)
                seeded_feeds.append(fid)
    if seeded_feeds:
        meta_set(conn, "known_feeds", json.dumps(sorted(known)))
        log(f"seeded feeds this round: {seeded_feeds}")
    log(f"round complete: {len(new_rows)} new items, "
        f"{len(seed_fresh)} fresh seed items")

    pushed = 0
    # 1) this round's new deals - ALL of them
    blocked = [r for r in new_rows if is_blocked(r["title"])]
    mark_blocked(conn, blocked)
    fresh = [r for r in new_rows if not is_blocked(r["title"])]
    if fresh:
        pushed += push_batch(conn, env, fresh, dry_run)
    # 2) fresh items from newly seeded sources - ALL of them
    blocked = [r for r in seed_fresh if is_blocked(r["title"])]
    mark_blocked(conn, blocked)
    fresh = [r for r in seed_fresh if not is_blocked(r["title"])]
    if fresh:
        pushed += push_batch(conn, env, fresh, dry_run)
    # 3) sweep: anything fetched before this round, never pushed
    pushed += sweep_pending(conn, env, dry_run, before_ts=round_start)

    conn.execute("DELETE FROM items WHERE fetched_ts < ?",
                 (now - C.PRUNE_DAYS * 86400,))
    conn.commit()
    return {"new": len(new_rows), "seed_fresh": len(seed_fresh),
            "pushed": pushed}


def rescore_all(conn):
    feeds = {f[0]: f for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES}
    n = changed = 0
    for (iid, feed_id, title, cat0, v0, p0, f0, s0) in conn.execute(
            "SELECT id, feed_id, title, category, value_usd, pct,"
            " free, score FROM items").fetchall():
        feed = feeds.get(feed_id)
        tier = feed[4] if feed else 1
        if feed and feed[5] is None:
            cat = classify_title(title) or cat0
        elif feed:
            cat = classify(title, feed[5])
        else:
            cat = cat0
        value = parse_value(title)
        pct = parse_pct(title)
        score = score_deal(value, pct, bool(f0), tier,
                           negative=has_negative(title))
        n += 1
        if (cat, value, pct, score) != (cat0, v0, p0, s0):
            changed += 1
            conn.execute("UPDATE items SET category=?, value_usd=?,"
                         " pct=?, score=? WHERE id=?",
                         (cat, value, pct, score, iid))
    conn.commit()
    log(f"rescore: {n} rows, {changed} changed")
    return {"rows": n, "changed": changed}


# ----------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env(BASE)
    conn = db_connect()
    if "--test-push" in args:
        ok, mid = send_telegram(
            env, "🐑 羊毛监控连通测试：监控两类 — "
                 "🪙 Crypto羊毛 / 🖥️ VPS云服务，"
                 "共 20 个源，每 2 小时轮询，是羊毛全推、不设门槛、"
                 "失败自动补发，推送带中文简述、简介和链接。", dry_run)
        log(f"test-push ok={ok} message_id={mid}")
        return 0 if ok else 1
    if "--push-pending" in args or "--digest-now" in args:
        n = sweep_pending(conn, env, dry_run)
        log(f"push-pending: swept={n}")
        return 0
    if "--rescore" in args:
        result = rescore_all(conn)
        log(f"rescore result: {result}")
        return 0
    if "--once" in args:
        result = run_round(conn, env, dry_run)
        log(f"once result: {result}")
        return 0
    log("loop mode: polling every %ds" % C.POLL_SECONDS)
    while True:
        try:
            run_round(conn, env, dry_run)
        except Exception as exc:
            log(f"ERROR: round failed: {type(exc).__name__}: {exc}")
        time.sleep(C.POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
