#!/usr/bin/env python3
"""Elon Musk statement tracker.

Polls public RSSHub instances for @elonmusk's posts every 60s,
stores every post it sees, classifies by market-impact tier, and
pushes tier-1 (market-moving topics) and tier-2 (companies /
politics) posts to Telegram via the shared robot-push bot. Tier-3
(everything else) is logged to the DB only. Every push carries a
Chinese translation plus an AMD market-impact analysis
(利好/利空/中性 · 影响高低 · 波及资产; user order 2026-12-15),
both fail-open: an AMD outage pushes the original post alone.
Set STATEMENT_ANALYSIS=0 in .env to disable the analysis.

First ever poll seeds the DB (all current items marked seen, no
pushes) so startup never floods. A poll where every source fails
is logged as an outage - silence is never treated as "no posts".

Stdlib only. Telegram credentials from ../.env (chmod 600).
"""
import os
import re
import sqlite3
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape

from . import config as C
from .common import now_cst, log, load_env, meta_get, meta_set, send_telegram
from .common import analyze_statement_impact
from .common import translate_amd_batch as _amd_batch

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")

TIER1_RE = [re.compile(p, re.I) for p in C.TIER1_PATTERNS]
TIER2_RE = [re.compile(p, re.I) for p in C.TIER2_PATTERNS]
_TAG_RE = re.compile(r"<[^>]+>")
_STATUS_RE = re.compile(r"/status/(\d+)")


def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS posts(
        id TEXT PRIMARY KEY, ts REAL, text TEXT, link TEXT,
        tier INT, pushed INT DEFAULT 0, repost INT DEFAULT 0,
        source TEXT, fetched_ts REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    return conn


def strip_html(html):
    if not html:
        return ""
    txt = _TAG_RE.sub(" ", html)
    return re.sub(r"\s+", " ", unescape(txt)).strip()


def fetch_feed(url):
    """One RSSHub instance -> list of post dicts (newest first)."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (musk-tracker)"})
    with urllib.request.urlopen(req, timeout=25) as r:
        raw = r.read()
    root = ET.fromstring(raw)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("no channel in feed")
    posts = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        m = _STATUS_RE.search(link)
        if not m:
            continue
        title = (item.findtext("title") or "").strip()
        desc = strip_html(item.findtext("description") or "")
        text = desc if len(desc) > len(title) else title
        pub = item.findtext("pubDate")
        try:
            ts = parsedate_to_datetime(pub).timestamp() if pub else None
        except Exception:
            ts = None
        posts.append({"id": m.group(1), "ts": ts, "text": text,
                      "link": link})
    return posts


def fetch_all():
    """Try each source in order; first one returning items wins.
    Returns (posts, source_url) or ([], None) on total outage."""
    for url in C.FEED_URLS:
        try:
            posts = fetch_feed(url)
            if posts:
                return posts, url
            log(f"source empty: {url}")
        except Exception as exc:
            log(f"source failed: {url} ({str(exc)[:120]})")
    return [], None


def classify(text):
    """-> (tier, matched_keyword). Reposts of other people's posts
    are capped at tier 3 unless they carry a tier-1 keyword in an
    added comment - RSSHub does not reliably mark reposts, so the
    RT prefix is the only signal used."""
    low = text or ""
    for rx in TIER1_RE:
        m = rx.search(low)
        if m:
            return 1, m.group(0)
    for rx in TIER2_RE:
        m = rx.search(low)
        if m:
            return 2, m.group(0)
    return 3, ""


def fmt_ts(ts):
    if not ts:
        return "时间未知"
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M")


def translate_post(text, env):
    """AMD Token Factory only (MyMemory retired 2026-12-09, user
    decision: no MyMemory at all). Returns the Chinese translation,
    or None when AMD is unavailable — callers then push the original
    English; translation never blocks the push."""
    amd = _amd_batch([text], env, style="tweet")
    if amd is not None:
        return amd[0]
    return None


SPEAKER = "马斯克（Elon Musk，@elonmusk）"
ANALYSIS_FOCUS = (
    "背景：马斯克的帖子历史上曾在数分钟内带动 BTC、DOGE 等加密资产与"
    "特斯拉股价异动；他谈加密学/量子安全时，曾在数分钟内引发 BTC 永续"
    "量能异动，这类帖子的波动影响按中以上看。重点看：是否点名加密资产"
    "或加密学安全、特斯拉股票、宏观（利率/关税/战争）、针对其公司的"
    "监管；纯公司日常与玩笑通常影响低。")


def push_post(env, post, tier, keyword, dry_run=False):
    if tier == 1:
        head = "🔴 马斯克发帖｜高影响（市场敏感）"
    else:
        head = "🟡 马斯克发帖｜公司/政经"
    zh = translate_post(post["text"], env)
    lines = [f"🐦 {head}"]
    if zh and zh != post["text"]:
        lines.append(zh)
        lines.append(f"原文：{post['text']}")
    else:
        lines.append(post["text"])
    if (env or {}).get("STATEMENT_ANALYSIS") != "0":
        analysis = analyze_statement_impact(
            SPEAKER, post["text"], env, tier=tier, keyword=keyword,
            focus=ANALYSIS_FOCUS)
        if analysis:
            lines.append("【市场影响分析】")
            lines.append(analysis)
    lines.append(f"⏱ {fmt_ts(post['ts'])}（北京时间）"
                 + (f"｜命中：{keyword}" if keyword else ""))
    lines.append(f"🔗 {post['link']}")
    ok, _mid = send_telegram(env, "\n".join(lines), dry_run=dry_run)
    return ok


def run_poll(conn, env, dry_run=False):
    posts, source = fetch_all()
    if not posts:
        log("poll done: ALL SOURCES FAILED - outage, will retry")
        return
    seeded_mode = meta_get(conn, "seeded") is None
    new_posts = []
    for p in posts:
        if conn.execute("SELECT 1 FROM posts WHERE id=?",
                        (p["id"],)).fetchone():
            continue
        tier, keyword = classify(p["text"])
        p["tier"], p["keyword"] = tier, keyword
        conn.execute(
            "INSERT INTO posts VALUES (?,?,?,?,?,?,?,?,?)",
            (p["id"], p["ts"], p["text"], p["link"], tier, 0, 0,
             source, time.time()))
        new_posts.append(p)
    conn.commit()
    host = source.split("/")[2] if source else "?"
    if seeded_mode:
        meta_set(conn, "seeded", str(time.time()))
        log(f"SEED poll: {len(new_posts)} posts marked seen via "
            f"{host} (no pushes on first run by design)")
        return
    pushed = 0
    # oldest first so the TG order matches the timeline
    for p in sorted(new_posts, key=lambda x: x["ts"] or 0):
        if p["tier"] in (1, 2):
            if push_post(env, p, p["tier"], p["keyword"],
                         dry_run=dry_run):
                conn.execute("UPDATE posts SET pushed=1 WHERE id=?",
                             (p["id"],))
                conn.commit()
                pushed += 1
                log(f"PUSH tier{p['tier']} [{p['keyword']}] "
                    f"{p['text'][:70]}")
    total = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    log(f"poll done: {len(posts)} fetched via {host}, "
        f"{len(new_posts)} new, {pushed} pushed, archive={total}")


def test_push(env):
    msg = ("🧪 上线测试｜马斯克言论追踪器已部署（本条为测试消息）\n"
           "🐦 规则：每 60 秒轮询 @elonmusk 的公开帖子源；\n"
           "🔴 命中市场敏感词（加密/加密学/宏观/战争/监管等）立即推送\n"
           "🟡 公司与政经类（Tesla/SpaceX/政治等）低调推送\n"
           "📊 每条推送附带中文翻译与市场影响分析（利好/利空/中性 · "
           "影响高低 · 波及资产）\n"
           "⚪ 其余只落库记录，不打扰\n"
           "背景：今天 13:18 马斯克那条“旧协议不再安全”转发后 "
           "BTC 永续量能数分钟内爆了数倍——这个追踪器就是堵这种信息差。")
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
    log(f"musk-tracker starting (poll every {C.POLL_SECONDS}s, "
        f"account @{C.ACCOUNT}, {len(C.FEED_URLS)} sources)")
    while True:
        try:
            run_poll(conn, env, dry_run=dry_run)
        except Exception as exc:
            log(f"ERROR: poll failed: {exc}")
        time.sleep(C.POLL_SECONDS)


if __name__ == "__main__":
    main()
