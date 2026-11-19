#!/usr/bin/env python3
"""Global Deal Hunter - Telegram bot.

Polls 25 verified deal sources (see config.py) every 2 hours via a
systemd timer. Every item is classified into one of the 7 collection
scopes, scored from its estimated value / discount / free signal, and
deduped against a local SQLite DB:

- high-value finds  -> one batched instant push per round
- everything else   -> a daily digest at 09:00 CST (sent by the first
                       poll run at or after 09:00 that has pendings)

Push titles are translated to Chinese first (local offline models,
see translate.py): only the titles actually being pushed, lazily at
push time, cached in the DB (title_zh). The original title rides
along under the translation so prices / model names can be checked.
Translation is best-effort - a failure pushes the original title.

Honesty rules carried over from the original spec: items come only
from the feeds above, never invented; community (tier-2) sources are
labelled 社区帖 in pushes so they are not mistaken for official
offers; the value shown is a rough estimate parsed from the post
itself, marked with ~.

First ever run seeds the DB (all current items marked seen) so
startup never floods. Credentials from ../.env (chmod 600, never
logged). Stdlib only. The repo stores code only - the DB lives in
data/ and is never committed.

Usage:
  python3 -m src.hunter --once [--dry-run]   one poll round
  python3 -m src.hunter --test-push          send one test message
  python3 -m src.hunter --digest-now         force the digest now
  python3 -m src.hunter --rescore            recompute stored rows
                                             after a rules change
  python3 -m src.hunter                      loop mode (2h sleep)
"""
import hashlib
import http.client
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import config as C
from . import sources
from . import translate as T

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")


def now_cst():
    return datetime.now(CST)


def log(msg):
    print(f"[{now_cst().strftime('%Y-%m-%d %H:%M:%S CST')}] {msg}",
          flush=True)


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


# ------------------------------------------------------- classify/score
_AMOUNT_RE = re.compile(
    r"(A\$|AU\$|C\$|CA\$|US\$|USD|EUR|GBP|[$€£¥])\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s?(USD|EUR|GBP|美元|欧元|英镑|[$€£¥])")
_PCT_RES = [re.compile(r"(\d{1,3})\s?%\s?off", re.I),
            re.compile(r"save\s?(?:up to\s?)?(\d{1,3})\s?%", re.I),
            re.compile(r"(\d{1,3})\s?%\s?(?:rabatt|off|reduction)", re.I),
            re.compile(r"省\s?(\d{1,3})\s?%"),
            re.compile(r"(\d{1,3})\s?%\s?折扣")]


def parse_value(text):
    """Max monetary amount in text, converted to rough USD."""
    best = 0.0
    for m in _AMOUNT_RE.finditer(text or ""):
        cur = m.group(1) or m.group(4)
        num = m.group(2) or m.group(3)
        if cur in ("美元",):
            cur = "$"
        elif cur in ("欧元",):
            cur = "€"
        elif cur in ("英镑",):
            cur = "£"
        try:
            val = float(num.replace(",", "")) * C.FX.get(cur, 1.0)
        except (TypeError, ValueError):
            continue
        if 0 < val < 100000:
            best = max(best, val)
    return round(best, 2)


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


# "kraken" is a crypto exchange AND an NZXT AIO cooler line; the
# cooler posts (found live misfiled as CRYPTO) carry hardware words.
_KRAKEN_HW = ("nzxt", "aio", "cooler", "kühler", "wasserkühl",
              "radiator", "liquid cooling")


def classify(text, default):
    low = (text or "").lower()
    for cat, kws in C.KEYWORDS:
        for kw in kws:
            if kw not in low:
                continue
            if kw == "kraken" and any(h in low for h in _KRAKEN_HW):
                continue  # NZXT Kraken cooler, not the exchange
            return cat
    return default


def score_deal(value_usd, pct, free, tier, negative=False):
    s = min(value_usd, 500) / 10.0
    s += min(pct, 90) * 0.3
    if free:
        s += 30
    if tier == 1:
        s += 5
    if negative:
        s -= 25
    return round(s, 1)


def is_high_value(cat, value_usd, pct, free, score):
    if cat not in C.FOCUS_CATEGORIES:
        return False  # OTHER never instant-pushes (catch-all, not a scope)
    if value_usd >= 100:
        return True
    if free and cat in ("AI", "CRYPTO", "VPS", "SOFT", "BANK"):
        return True
    if pct >= 70 and value_usd >= 30:
        return True
    return score >= 45


def title_allowed(feed_id, title):
    req = C.TITLE_REQUIRED.get(feed_id)
    if not req:
        return True
    low = title.lower()
    return any(w in low for w in req)


def has_negative(title):
    low = (title or "").lower()
    return any(w in low for w in C.NEGATIVE_WORDS)


# --------------------------------------------------------- link hygiene
def normalize_link(url):
    """Canonical form for storage + dedupe, or None if the link is
    unusable (PerkRadar's ingest rules): http/https only, no embedded
    credentials, sane length; tracking params and fragments stripped,
    scheme/host lowercased, trailing slash removed."""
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
        expiry_ts REAL, pushed INT DEFAULT 0, seeded INT DEFAULT 0)""")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    if cols and "title_zh" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN title_zh TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, feed TEXT, ok INT, detail TEXT)""")
    return conn


def meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?",
                       (key,)).fetchone()
    return row[0] if row else None


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
    conn.commit()


def fetch_log(conn, feed, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), feed, 1 if ok else 0,
                  str(detail)[:300]))
    conn.commit()


def insert_item(conn, feed, it, seeded):
    """Return the row dict if genuinely new, else None. Links are
    normalized + domain-checked first; dedupe keys on the normalized
    link, so the same deal reposted with different tracking params
    is stored (and pushed) only once."""
    link = normalize_link(it["link"])
    if link is None or not domain_allowed(feed[0], link):
        return None
    iid = hashlib.sha1(link.encode()).hexdigest()
    if conn.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
        return None
    text = " ".join([it["title"], it.get("desc", ""),
                     " ".join(it.get("cats", []))])
    cat = classify(text, feed[5])
    # Value / discount come from the TITLE only. Descriptions are
    # full of dimensions, model numbers and other products' prices -
    # taking the max amount from title+desc produced $95,932 bike
    # racks and a 50-point tie pile that crowded out focus deals.
    value = parse_value(it["title"])
    pct = parse_pct(it["title"])
    free = is_free(it["title"] + " " + it.get("desc", ""))
    score = score_deal(value, pct, free, feed[4],
                       negative=has_negative(it["title"]))
    row = {"id": iid, "feed_id": feed[0], "source": feed[1],
           "region": feed[2], "title": it["title"], "link": link,
           "category": cat, "value_usd": value, "pct": pct,
           "free": 1 if free else 0, "score": score,
           "tier": feed[4], "expiry_ts": it.get("expiry_ts"),
           "title_zh": None}
    conn.execute(
        "INSERT INTO items (id, feed_id, source, region, title, link,"
        " category, value_usd, pct, free, score, pub_ts, fetched_ts,"
        " expiry_ts, pushed, seeded)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, feed[0], feed[1], feed[2], it["title"], link, cat,
         value, pct, 1 if free else 0, score, it.get("pub_ts"),
         time.time(), it.get("expiry_ts"), 0, 1 if seeded else 0))
    conn.commit()
    return row


# ------------------------------------------------------------ feed health
def known_feeds(conn):
    """Feeds that have completed at least one seed pass. Migrates
    from the items table itself: any feed already holding rows is
    known, so a source added later seeds silently instead of
    flooding the chat with its current front page."""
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
    """Count a failed round for a source and apply backoff: a
    rate-limit sets paused_until from the server's Retry-After
    (clamped 60s..6h, default 10 min when the header is absent);
    otherwise 3 consecutive failures pause the source for
    FAIL_PAUSE_SECONDS so a dead feed is not hammered every round."""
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
    """Digest footer: name feeds failing >=2 rounds in a row so a
    silently dead source gets noticed without reading logs."""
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


# ------------------------------------------------------------- telegram
def send_telegram(env, text, dry_run=False):
    """(ok, message_id). House patch: a response lost to
    RemoteDisconnected via the egress proxy counts as delivered."""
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
                log(f"WARNING: telegram response unreadable (status "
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


# ---------------------------------------------------------- translation
def ensure_translations(conn, rows):
    """Fill row["title_zh"] for rows about to be pushed, from the
    DB cache or one batched local-translator call, and cache new
    results back. Best-effort: any failure leaves rows untouched
    and the push proceeds with the original titles."""
    todo = [r for r in rows
            if not (r.get("title_zh") or "").strip()
            and T.needs_translation(r.get("title", ""),
                                    r.get("feed_id", ""))]
    if not todo:
        return
    items = [{"key": r["id"], "text": r["title"],
              "lang": T.source_lang(r.get("feed_id", ""))}
             for r in todo]
    try:
        results = T.translate_batch(items, log=log)
    except Exception as exc:  # translate_batch already guards; belt+braces
        log(f"translate failed, pushing originals: {exc}")
        return
    done = 0
    for r in todo:
        zh = results.get(r["id"])
        if zh:
            r["title_zh"] = zh
            conn.execute("UPDATE items SET title_zh=? WHERE id=?",
                         (zh, r["id"]))
            done += 1
    if done:
        conn.commit()
    log(f"translated {done}/{len(todo)} push titles")


# ------------------------------------------------------------- messages
def _tags(row):
    tags = []
    if row["free"]:
        tags.append("免费信号")
    if row["value_usd"] >= 1:
        tags.append(f"~${row['value_usd']:,.0f}")
    if row["pct"]:
        tags.append(f"省{row['pct']}%")
    if row.get("expiry_ts"):
        exp = datetime.fromtimestamp(row["expiry_ts"], CST)
        tags.append(f"截止 {exp.strftime('%m-%d')}")
    return " · ".join(tags)


def _zh_of(row):
    zh = (row.get("title_zh") or "").strip()
    return zh if zh and zh != (row.get("title") or "").strip() else ""


def _line(row):
    cat = C.CATEGORIES.get(row["category"], row["category"])
    src = row["source"] + ("" if row.get("tier", 1) == 1 else "(社区帖)")
    zh = _zh_of(row)
    if zh:
        head = f"{cat} {zh}\n原题：{row['title']}"
    else:
        head = f"{cat} {row['title']}"
    meta = " · ".join(x for x in [_tags(row), src, row["region"]] if x)
    return f"{head}\n{meta}\n{row['link']}"


def format_instant(rows):
    head = (f"🔥 全球羊毛 · 高价值提醒 "
            f"({now_cst().strftime('%m-%d %H:%M')}，本轮 {len(rows)} 条)")
    return head + "\n\n" + "\n\n".join(_line(r) for r in rows)


DIGEST_MAX_CHARS = 3800  # send_telegram truncates at 4000; stay under


def format_digest(rows, date_str, health=None):
    head = f"🐑 全球羊毛日报 · {date_str}（新增 {len(rows)} 条精选）"
    by_cat = {}
    for r in rows:
        by_cat.setdefault(r["category"], []).append(r)
    # Each item renders as main line + optional 原 line + link line.
    # If the bilingual digest would overflow the Telegram cap, 原
    # lines are dropped starting from the last item (rows arrive
    # score-sorted, so the lowest-value items lose theirs first).
    items = []  # {"lines": [main, link], "orig": str | None}
    for cat in C.CATEGORIES:
        group = by_cat.get(cat)
        if not group:
            continue
        items.append({"lines": [f"\n{C.CATEGORIES[cat]}"], "orig": None})
        for r in group:
            tags = _tags(r)
            zh = _zh_of(r)
            main = zh if zh else r["title"]
            if len(main) > 60:  # digest is a scan list; instant push
                main = main[:60] + "…"  # keeps the full title
            line = f"· {main}" + (f"（{tags}）" if tags else "")
            items.append({
                "lines": [line, f"  {r['link']}"],
                "orig": (f"  原：{r['title'][:70]}" if zh else None)})
    tail = []
    if health:
        tail.append("")
        tail.extend(health)
    tail.append("\n注：价值为从原帖粗估，社区帖未经官方核实，参与前请看原帖条件。"
                "标题为本地机译，原题供核对。")

    def render():
        parts = [head]
        for it in items:
            block = it["lines"][0]
            if it["orig"]:
                block += "\n" + it["orig"]
            if len(it["lines"]) > 1:
                block += "\n" + it["lines"][1]
            parts.append(block)
        return "\n".join(parts + tail)

    msg = render()
    while len(msg) > DIGEST_MAX_CHARS:
        for it in reversed(items):
            if it["orig"] is not None:
                it["orig"] = None
                break
        else:
            break
        msg = render()
    return msg


# ----------------------------------------------------------------- poll
def _fetch_one(task):
    """-> (feed, items, err, rate_limited, retry_after)"""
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
    now = time.time()
    known = known_feeds(conn)
    health = health_get(conn)
    new_rows = []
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
                if feed[4] == 2 and has_negative(it["title"]):
                    continue  # community feed: buy/sell/lottery noise
                kept += 1
                row = insert_item(conn, feed, it, seeded=seed_mode)
                if row and not seed_mode:
                    new_rows.append(row)
            fetch_log(conn, fid, True, f"items={len(items)} kept={kept}")
            log(f"feed {fid}: {len(items)} items, {kept} kept"
                + (" (seed pass)" if seed_mode else ""))
            if seed_mode:
                known.add(fid)
                seeded_feeds.append(fid)
    if seeded_feeds:
        meta_set(conn, "known_feeds", json.dumps(sorted(known)))
        log(f"seeded feeds this round: {seeded_feeds}")
    log(f"round complete: {len(new_rows)} new items")
    # instant push: high-value batch
    highs = [r for r in new_rows
             if is_high_value(r["category"], r["value_usd"], r["pct"],
                              bool(r["free"]), r["score"])]
    highs.sort(key=lambda r: -r["score"])
    highs = highs[:C.MAX_INSTANT_PER_ROUND]
    if highs:
        ensure_translations(conn, highs)
        ok, _ = send_telegram(env, format_instant(highs), dry_run)
        if ok:
            for r in highs:
                conn.execute("UPDATE items SET pushed=1 WHERE id=?",
                             (r["id"],))
            conn.commit()
    # daily digest piggybacks on the first run at/after DIGEST_HOUR
    digest_sent = maybe_digest(conn, env, dry_run)
    # prune
    conn.execute("DELETE FROM items WHERE fetched_ts < ?",
                 (now - C.PRUNE_DAYS * 86400,))
    conn.commit()
    return {"seeded": False, "new": len(new_rows),
            "instant": len(highs), "digest": digest_sent}


_DIGEST_COLS = ["id", "feed_id", "source", "region", "title", "link",
                "category", "value_usd", "pct", "free", "score",
                "expiry_ts", "title_zh"]


def select_digest_rows(conn):
    """Digest selection with category quotas: focus categories in
    score order take the first slots, OTHER fills at most
    DIGEST_OTHER_MAX of what remains. (Before quotas, the top-20
    by raw score was 39/40 OTHER - see config.FOCUS_CATEGORIES.)"""
    rows = conn.execute(
        "SELECT id, feed_id, source, region, title, link, category,"
        " value_usd, pct, free, score, expiry_ts, title_zh FROM items"
        " WHERE pushed=0 AND seeded=0 ORDER BY score DESC LIMIT 200"
        ).fetchall()
    cand = [dict(zip(_DIGEST_COLS, r)) for r in rows]
    focus = [r for r in cand if r["category"] in C.FOCUS_CATEGORIES]
    other = [r for r in cand if r["category"] not in C.FOCUS_CATEGORIES]
    picked = focus[:C.DIGEST_TOP_N]
    room = C.DIGEST_TOP_N - len(picked)
    if room > 0:
        picked += other[:min(C.DIGEST_OTHER_MAX, room)]
    picked.sort(key=lambda r: -r["score"])
    return picked


def maybe_digest(conn, env, dry_run=False, force=False):
    today = now_cst().strftime("%Y-%m-%d")
    if not force:
        if now_cst().hour < C.DIGEST_HOUR_CST:
            return False
        if meta_get(conn, "last_digest") == today:
            return False
    pending = select_digest_rows(conn)
    tier_of = {f[0]: f[4] for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES}
    for p in pending:  # restore the 社区帖 marker from the feed tier
        p["tier"] = tier_of.get(p["feed_id"], 1)
    if pending:
        ensure_translations(conn, pending)
    if not pending:
        if not force:
            meta_set(conn, "last_digest", today)
        return False
    ok, _ = send_telegram(
        env, format_digest(pending, today, health_lines(conn)), dry_run)
    if ok:
        for p in pending:
            conn.execute("UPDATE items SET pushed=2 WHERE id=?",
                         (p["id"],))
        conn.commit()
        if not force:
            meta_set(conn, "last_digest", today)
        log(f"digest sent: {len(pending)} items")
        return True
    return False


def rescore_all(conn):
    """Recompute category/value/pct/score for stored rows from
    their titles (descriptions are not stored, so this is also the
    migration when the rules change: value/pct became title-only
    and classify guards were added on 2026-11-19). A stored focus
    category is kept when the title alone only supports OTHER -
    the original classification also saw the description. The
    stored free flag is likewise kept (it may have come from the
    description) and only fed back into the score."""
    feeds = {f[0]: f for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES}
    n = changed = 0
    for (iid, feed_id, title, cat0, v0, p0, f0, s0) in conn.execute(
            "SELECT id, feed_id, title, category, value_usd, pct,"
            " free, score FROM items").fetchall():
        feed = feeds.get(feed_id)
        default = feed[5] if feed else "OTHER"
        tier = feed[4] if feed else 2
        cat = classify(title, default)
        if cat == "OTHER" and cat0 in C.FOCUS_CATEGORIES:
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
    env = load_env()
    conn = db_connect()
    if "--test-push" in args:
        ok, mid = send_telegram(
            env, "🐑 全球羊毛机器人连通测试：GLOBAL DEAL HUNTER 的 "
                 "Telegram 通道已接通，之后高价值羊毛即时推、其余每天 "
                 "09:00 汇总推送。", dry_run)
        log(f"test-push ok={ok} message_id={mid}")
        return 0 if ok else 1
    if "--digest-now" in args:
        sent = maybe_digest(conn, env, dry_run, force=True)
        log(f"digest-now: sent={sent}")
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
