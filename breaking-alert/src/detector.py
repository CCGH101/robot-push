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

Every push (burst alert and diffusion follow-up alike) carries a
Chinese translation plus an AMD market-impact analysis
(利好/利空/中性 · 影响高低 · 波及资产; user order 2026-12-15),
both fail-open: an AMD outage pushes the headlines alone. Set
NEWS_ANALYSIS=0 in .env to disable the analysis.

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
from .common import now_cst, log, load_env, meta_get, meta_set, fetch_log, send_telegram
from .common import analyze_news_impact
from .common import translate_amd_batch as _amd_batch

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, CST).strftime("%H:%M")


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


# ------------------------------------------------------------- telegram


def translate_all(texts, env):
    """Chinese-first translation for one push: a single AMD Token
    Factory call translates the whole batch (headline + source
    titles). MyMemory retired 2026-12-09 (user decision: no
    MyMemory at all) — when AMD returns nothing, lines stay in
    English; translation never blocks the push."""
    amd = _amd_batch(texts, env)
    if amd is not None:
        return amd
    return list(texts)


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
    now = time.time()
    cutoff = now - C.CLUSTER_ACTIVE_H * 3600
    # Hard age cap: a cluster older than CLUSTER_MAX_AGE_H (from its
    # FIRST item) is dead even if last_ts keeps being refreshed by new
    # members - that self-refresh is exactly how zombie cluster 1280
    # lived for 2 days and swallowed the 2026-12-03 NSA/Bitcoin burst.
    hard_cutoff = now - C.CLUSTER_MAX_AGE_H * 3600
    rows = conn.execute(
        "SELECT id, first_ts, last_ts, rep_title FROM clusters "
        "WHERE last_ts>=? AND first_ts>=?", (cutoff, hard_cutoff)).fetchall()
    clusters = []
    for cid, first_ts, last_ts, rep in rows:
        toks, nums = set(), set()
        # Token set from the most recent items ONLY (never the union
        # of the cluster's whole history - that union grows until it
        # matches everything).
        recent = conn.execute(
            "SELECT toks, nums FROM items WHERE cluster_id=? "
            "ORDER BY eff_ts DESC LIMIT ?",
            (cid, C.CLUSTER_MATCH_RECENT_ITEMS)).fetchall()
        for t_json, n_json in recent:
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


def _burst_span(conn, cid, need, window_min):
    """Smallest span (minutes) in which `need` distinct outlets each
    reported this cluster's event, sliding a window over ALL items;
    None if it never happens. Item-level (not per-outlet-earliest):
    an outlet that reported early and again recently must count in
    the recent window. The old logic used only each outlet's earliest
    item ever, so one old item permanently poisoned the span - that
    is why the 2026-12-03 NSA/Bitcoin burst (3 outlets in 30 min)
    never fired inside zombie cluster 1280."""
    rows = conn.execute(
        "SELECT outlet, eff_ts FROM items WHERE cluster_id=? "
        "ORDER BY eff_ts", (cid,)).fetchall()
    best = None
    for i, (_o, start) in enumerate(rows):
        seen = set()
        for outlet, eff in rows[i:]:
            if (eff - start) / 60.0 > window_min:
                break
            seen.add(outlet)
            if len(seen) >= need:
                span = (eff - start) / 60.0
                if best is None or span < best:
                    best = span
                break
    return best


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
                head = translate_all([rep_title], env)[0]
                msg_lines = [
                    f"📈 突发持续扩散｜已 {n} 家媒体报道同一事件",
                    head]
                if head != rep_title:
                    msg_lines.append(f"原题：{rep_title}")
                msg_lines.append(f"📡 来源：{names}")
                if (env or {}).get("NEWS_ANALYSIS") != "0":
                    analysis = analyze_news_impact(
                        rep_title, titles, CL.category_of(titles),
                        env, followup_outlets=n)
                    if analysis:
                        msg_lines.append("【市场影响分析】")
                        msg_lines.append(analysis)
                msg_lines.append(f"🔗 {outlets[0][3]}")
                msg = "\n".join(msg_lines)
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
    # burst decision - sliding window over all items (see _burst_span)
    reason = None
    if routine:
        if _burst_span(conn, cid, C.ROUTINE_MIN_OUTLETS,
                       C.BURST_WINDOW_MIN) is not None:
            reason = f"{C.ROUTINE_MIN_OUTLETS} 家媒体 30 分钟内集中报道"
    else:
        span = _burst_span(conn, cid, 3, C.BURST_WINDOW_MIN)
        if span is not None:
            reason = f"3 家独立媒体 {span:.0f} 分钟内集中报道"
        elif severity:
            span = _burst_span(conn, cid, 3, C.SEVERITY_WINDOW_MIN)
            if span is not None:
                reason = f"3 家独立媒体 {span:.0f} 分钟内集中报道（严重事件）"
        if not reason:
            span = _burst_span(conn, cid, 4, C.BROAD_WINDOW_MIN)
            if span is not None:
                reason = f"4 家独立媒体 {span:.0f} 分钟内集中报道"
    if not reason:
        return
    category = CL.category_of(titles)
    zh_list = translate_all(
        [rep_title] + [t for _o, _e, t, _l in outlets[:6]], env)
    head = zh_list[0]
    lines = [f"🚨 重大突发｜{category}",
             head]
    if head != rep_title:
        lines.append(f"原题：{rep_title}")
    lines.append(f"⏱ 爆发：{reason}")
    lines.append(f"首发 {fmt_ts(outlets[0][1])} {outlets[0][0]}"
                 f" → 最新 {fmt_ts(outlets[-1][1])} {outlets[-1][0]}"
                 f"（共 {n} 家）")
    lines.append("📡 已确认来源：")
    for (outlet, eff, _title, _link), tzh in zip(
            outlets[:6], zh_list[1:]):
        lines.append(f"• {outlet} {fmt_ts(eff)}：{tzh[:90]}")
    if n > 6:
        lines.append(f"• …另有 {n - 6} 家")
    if (env or {}).get("NEWS_ANALYSIS") != "0":
        analysis = analyze_news_impact(
            rep_title, [t for _o, _e, t, _l in outlets[:6]],
            category, env)
        if analysis:
            lines.append("【市场影响分析】")
            lines.append(analysis)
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
    hard_cutoff = now - C.CLUSTER_MAX_AGE_H * 3600
    cids = [r[0] for r in conn.execute(
        "SELECT id FROM clusters WHERE last_ts>=? AND first_ts>=?",
        (cutoff, hard_cutoff))]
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
           "【市场影响分析】\n"
           "中性 · 影响低 — 暂无能源设施或供应链受损消息，避险情绪"
           "有限（示例）\n"
           "波及：日股、保险板块（示例）\n"
           "规则：≥3 家独立媒体 30 分钟内（或 ≥4 家 60 分钟内）报道"
           "同一事件才推送，单源消息不推；每条推送附带市场影响分析"
           "（利好/利空/中性 · 影响高低 · 波及资产）。")
    ok, mid = send_telegram(env, msg)
    log(f"test push ok={ok} message_id={mid}")
    return ok


def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env(BASE)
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
