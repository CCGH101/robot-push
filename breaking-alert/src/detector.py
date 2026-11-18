#!/usr/bin/env python3
"""Breaking-news burst alert.

Polls 24 feeds / 22 independent outlets every 60s, clusters headlines
that describe the SAME event, and pushes to Telegram ONLY when a
cluster bursts: >=3 distinct outlets within 30 min, or >=4 within
60 min (severity stories: >=3 within 45 min; routine sport /
entertainment needs >=5). Single-source stories never push - the
multi-source burst IS the definition of 重大突发 here.

First ever poll seeds the DB (all current items marked seen, no
clusters, no alerts) so startup never floods.

Telegram credentials from ../.env (chmod 600, never logged).
Stdlib only.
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

from . import cluster as CL
from . import config as C
from . import sources

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")


def now_cst():
    return datetime.now(CST)


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, CST).strftime("%H:%M")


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


# ------------------------------------------------------------------ DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY, outlet TEXT, feed_id TEXT, title TEXT,
        link TEXT, pub_ts REAL, fetched_ts REAL, eff_ts REAL,
        toks TEXT, nums TEXT, cluster_id INT, seeded INT DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS clusters(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_ts REAL,
        first_ts REAL, last_ts REAL, rep_title TEXT, rep_link TEXT,
        alerted INT DEFAULT 0, alerted_outlets INT DEFAULT 0,
        followups TEXT DEFAULT '')""")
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


def translate_zh(text, env=None):
    """Best-effort EN->ZH via MyMemory free API (6s cap). Returns None
    on any failure - alerts never wait on translation. The anonymous
    quota on this VM's shared egress IP is often exhausted (verified
    2026-11-18: 'USED ALL AVAILABLE FREE TRANSLATIONS'), and the
    warning text must never be mistaken for a translation: a result
    only counts if it actually contains CJK characters. If .env
    carries MYMEMORY_DE_EMAIL, it is passed as &de= (raises the daily
    quota, as in the old rss-news-alert project)."""
    try:
        q = urllib.parse.quote(text[:400])
        url = (f"https://api.mymemory.translated.net/get?q={q}"
               f"&langpair=en|zh-CN")
        de = (env or {}).get("MYMEMORY_DE_EMAIL")
        if de:
            url += f"&de={urllib.parse.quote(de)}"
        raw = sources.http_get(url, timeout=6, retries=2)
        data = json.loads(raw.decode("utf-8", "ignore"))
        zh = ((data.get("responseData") or {}).get("translatedText")
              or "").strip()
        if zh and zh.lower() != text.lower() \
                and "INVALID" not in zh and "MYMEMORY" not in zh \
                and re.search(r"[一-鿿]", zh):
            return zh
    except Exception:
        pass
    return None


# -------------------------------------------------------------- polling
def fetch_all(conn):
    """Fetch every feed in parallel; returns raw item dicts with
    outlet/feed attached. Logs per-feed health."""
    def one(feed):
        fid, outlet, url, _tier = feed
        try:
            items = sources.fetch_feed(url)
            return fid, [(outlet, fid, it) for it in items], None
        except Exception as exc:
            return fid, [], str(exc)[:200]
    out = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for fid, batch, err in ex.map(one, C.FEEDS):
            # fetch_log runs on the main thread only: sqlite3
            # connections are not shareable across threads.
            if err is None:
                fetch_log(conn, fid, 1, f"{len(batch)} items")
            else:
                fetch_log(conn, fid, 0, err)
            out.extend(batch)
    return out


def item_id(outlet, guid, title):
    return hashlib.sha256(
        f"{outlet}|{guid or title}".encode("utf-8")).hexdigest()[:32]


def insert_item(conn, outlet, fid, it, cluster_id=None, seeded=0):
    iid = item_id(outlet, it.get("guid"), it["title"])
    if conn.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
        return None
    toks, nums = CL.tokenize(it["title"])
    pub = it.get("pub_ts")
    eff = pub if pub else time.time()
    conn.execute(
        "INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, outlet, fid, CL.clean_title(it["title"])[:500],
         it.get("link") or "", pub, time.time(), eff,
         json.dumps(sorted(toks)), json.dumps(sorted(nums)),
         cluster_id, seeded))
    return iid


def load_active_clusters(conn):
    cutoff = time.time() - C.CLUSTER_ACTIVE_H * 3600
    rows = conn.execute(
        "SELECT id, first_ts, last_ts, rep_title FROM clusters "
        "WHERE last_ts>=?", (cutoff,)).fetchall()
    clusters = []
    for cid, first_ts, last_ts, rep in rows:
        toks, nums = set(), set()
        for t_json, n_json in conn.execute(
                "SELECT toks, nums FROM items WHERE cluster_id=?",
                (cid,)):
            toks |= set(json.loads(t_json))
            nums |= set(json.loads(n_json))
        clusters.append({"id": cid, "first_ts": first_ts,
                         "last_ts": last_ts, "rep_title": rep,
                         "toks": toks, "nums": nums})
    return clusters


def assign_clusters(conn, fresh):
    """fresh: list of (outlet, fid, item) already inserted with
    cluster_id NULL. Assign each to the best active cluster or a new
    one, in effective-time order."""
    clusters = load_active_clusters(conn)
    for outlet, fid, it in fresh:
        iid = item_id(outlet, it.get("guid"), it["title"])
        toks, nums = CL.tokenize(it["title"])
        eff = it.get("pub_ts") or time.time()
        best, best_shared = None, -1
        for cl in clusters:
            matched, shared = CL.match_score(toks, nums, cl["toks"],
                                             cl["nums"])
            if matched and len(shared) > best_shared:
                best, best_shared = cl, len(shared)
        if best is not None:
            conn.execute("UPDATE items SET cluster_id=? WHERE id=?",
                         (best["id"], iid))
            conn.execute(
                "UPDATE clusters SET last_ts=MAX(last_ts, ?) WHERE id=?",
                (eff, best["id"]))
            best["toks"] |= toks
            best["nums"] |= nums
            best["last_ts"] = max(best["last_ts"], eff)
        else:
            cur = conn.execute(
                "INSERT INTO clusters (created_ts, first_ts, last_ts, "
                "rep_title, rep_link) VALUES (?,?,?,?,?)",
                (time.time(), eff, eff, CL.clean_title(it["title"]),
                 it.get("link") or ""))
            cid = cur.lastrowid
            conn.execute("UPDATE items SET cluster_id=? WHERE id=?",
                         (cid, iid))
            clusters.append({"id": cid, "first_ts": eff, "last_ts": eff,
                             "rep_title": it["title"], "toks": set(toks),
                             "nums": set(nums)})
    conn.commit()


def cluster_outlets(conn, cid):
    """[(outlet, earliest_eff_ts, title, link)] sorted by time."""
    rows = conn.execute(
        "SELECT outlet, eff_ts, title, link FROM items "
        "WHERE cluster_id=? ORDER BY eff_ts", (cid,)).fetchall()
    seen = {}
    for outlet, eff, title, link in rows:
        if outlet not in seen:
            seen[outlet] = (eff, title, link)
    return sorted(((o, v[0], v[1], v[2]) for o, v in seen.items()),
                  key=lambda x: x[1])


def evaluate_cluster(conn, env, cid, dry_run=False):
    """Apply the burst rule to one cluster; push / follow-up as due."""
    row = conn.execute(
        "SELECT alerted, alerted_outlets, followups, rep_title, rep_link "
        "FROM clusters WHERE id=?", (cid,)).fetchone()
    if not row:
        return
    alerted, alerted_outlets, followups, rep_title, rep_link = row
    outlets = cluster_outlets(conn, cid)
    n = len(outlets)
    if n < 2:
        return
    titles = [t for _o, _e, t, _l in
              conn.execute("SELECT outlet, eff_ts, title, link FROM "
                           "items WHERE cluster_id=?", (cid,))]
    severity = any(CL.has_severity(t) for t in titles)
    routine = CL.is_routine(titles) and not severity
    # follow-ups for already-alerted clusters
    if alerted:
        sent = set(int(x) for x in followups.split(",") if x)
        for th in C.FOLLOWUP_OUTLETS:
            if n >= th and th not in sent:
                names = "、".join(o for o, _e, _t, _l in outlets)
                msg = (f"📈 突发持续扩散｜已 {n} 家媒体报道同一事件\n"
                       f"{rep_title}\n"
                       f"📡 来源：{names}\n🔗 {outlets[0][3]}")
                ok, _ = send_telegram(env, msg, dry_run=dry_run)
                if ok:
                    sent.add(th)
                    conn.execute(
                        "UPDATE clusters SET followups=? WHERE id=?",
                        (",".join(str(x) for x in sorted(sent)), cid))
                    conn.commit()
                    log(f"FOLLOWUP cluster {cid} at {n} outlets")
                break
        return
    # burst decision
    span3 = (outlets[2][1] - outlets[0][1]) / 60.0 if n >= 3 else None
    span4 = (outlets[3][1] - outlets[0][1]) / 60.0 if n >= 4 else None
    reason = None
    if routine:
        if n >= C.ROUTINE_MIN_OUTLETS and span3 is not None \
                and (outlets[C.ROUTINE_MIN_OUTLETS - 1][1]
                     - outlets[0][1]) / 60.0 <= C.BURST_WINDOW_MIN:
            reason = f"{C.ROUTINE_MIN_OUTLETS} 家媒体 30 分钟内集中报道"
    elif n >= 3 and span3 <= C.BURST_WINDOW_MIN:
        reason = f"3 家独立媒体 {span3:.0f} 分钟内集中报道"
    elif severity and n >= 3 and span3 <= C.SEVERITY_WINDOW_MIN:
        reason = f"3 家独立媒体 {span3:.0f} 分钟内集中报道（严重事件）"
    elif n >= 4 and span4 <= C.BROAD_WINDOW_MIN:
        reason = f"4 家独立媒体 {span4:.0f} 分钟内集中报道"
    if not reason:
        return
    category = CL.category_of(titles)
    zh = translate_zh(rep_title, env)
    head = zh if zh else rep_title
    lines = [f"🚨 重大突发｜{category}",
             head]
    if zh and zh != rep_title:
        lines.append(f"原题：{rep_title}")
    lines.append(f"⏱ 爆发：{reason}")
    lines.append(f"首发 {fmt_ts(outlets[0][1])} {outlets[0][0]}"
                 f" → 最新 {fmt_ts(outlets[-1][1])} {outlets[-1][0]}"
                 f"（共 {n} 家）")
    lines.append("📡 已确认来源：")
    for outlet, eff, title, _link in outlets[:6]:
        lines.append(f"• {outlet} {fmt_ts(eff)}：{title[:90]}")
    if n > 6:
        lines.append(f"• …另有 {n - 6} 家")
    lines.append(f"🔗 {outlets[0][3]}")
    ok, _mid = send_telegram(env, "\n".join(lines), dry_run=dry_run)
    if ok:
        conn.execute(
            "UPDATE clusters SET alerted=1, alerted_outlets=? WHERE id=?",
            (n, cid))
        conn.commit()
        log(f"PUSH cluster {cid}: {n} outlets, {reason} | "
            f"{rep_title[:70]}")


def run_poll(conn, env, dry_run=False):
    raw = fetch_all(conn)
    now = time.time()
    seeded_mode = meta_get(conn, "seeded") is None
    fresh = []
    n_new = 0
    for outlet, fid, it in raw:
        iid = item_id(outlet, it.get("guid"), it["title"])
        if conn.execute("SELECT 1 FROM items WHERE id=?",
                        (iid,)).fetchone():
            continue
        pub = it.get("pub_ts")
        stale = pub is not None and now - pub > C.ITEM_MAX_AGE_H * 3600
        if seeded_mode or stale:
            insert_item(conn, outlet, fid, it, seeded=1)
        else:
            insert_item(conn, outlet, fid, it, seeded=0)
            fresh.append((outlet, fid, it))
        n_new += 1
    conn.commit()
    if seeded_mode:
        meta_set(conn, "seeded", str(now))
        log(f"SEED poll: {n_new} items marked seen (no alerts on "
            f"first run by design)")
        return
    fresh.sort(key=lambda x: x[2].get("pub_ts") or now)
    if fresh:
        assign_clusters(conn, fresh)
    # evaluate every active cluster (cheap: dozens at most)
    cutoff = now - C.CLUSTER_ACTIVE_H * 3600
    cids = [r[0] for r in conn.execute(
        "SELECT id FROM clusters WHERE last_ts>=?", (cutoff,))]
    for cid in cids:
        evaluate_cluster(conn, env, cid, dry_run=dry_run)
    # prune
    conn.execute("DELETE FROM items WHERE fetched_ts<?",
                 (now - 7 * 86400,))
    conn.execute("DELETE FROM clusters WHERE last_ts<?",
                 (now - 2 * 86400,))
    conn.execute("DELETE FROM fetch_log WHERE ts<?",
                 ((now_cst() - timedelta(days=7)).isoformat(),))
    conn.commit()
    n_items = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    n_alert = conn.execute(
        "SELECT COUNT(*) FROM clusters WHERE alerted=1").fetchone()[0]
    log(f"poll done: {len(raw)} fetched, {n_new} new, "
        f"{len(fresh)} fresh clustered, archive={n_items}, "
        f"alerted clusters={n_alert}")


def test_push(env):
    msg = ("🧪 上线测试｜重大突发预警已部署（本条为测试消息，非真实事件）\n"
           "🚨 重大突发｜🌋 自然灾害\n"
           "示例格式：日本北部发生 7.2 级地震，已发布海啸预警\n"
           "原题：Magnitude 7.2 quake hits northern Japan, tsunami "
           "warning issued\n"
           "⏱ 爆发：3 家独立媒体 12 分钟内集中报道\n"
           "首发 16:02 BBC → 最新 16:14 NHK（共 3 家）\n"
           "📡 已确认来源：BBC、Al Jazeera、NHK\n"
           "规则：≥3 家独立媒体 30 分钟内（或 ≥4 家 60 分钟内）报道"
           "同一事件才推送，单源消息不推。")
    ok, mid = send_telegram(env, msg)
    log(f"test push ok={ok} message_id={mid}")
    return ok


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env()
    if "--test-push" in args:
        sys.exit(0 if test_push(env) else 1)
    conn = db_connect()
    if "--once" in args:
        run_poll(conn, env, dry_run=dry_run)
        return
    log(f"breaking-alert starting (poll every {C.POLL_SECONDS}s, "
        f"{len(C.FEEDS)} feeds / {len(C.OUTLET_TIER)} outlets)")
    while True:
        try:
            run_poll(conn, env, dry_run=dry_run)
        except Exception as exc:
            log(f"ERROR: poll failed: {exc}")
        time.sleep(C.POLL_SECONDS)


if __name__ == "__main__":
    main()
