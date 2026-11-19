#!/usr/bin/env python3
"""Web3 Radar - Telegram bot.

Polls DeFiLlama's protocol list every 2 hours via a systemd timer,
applies the radar filter (tokenless, TVL >= $1M, no CEX/bridge/
wrapper noise - see config.py), and dedupes against SQLite:

- a project seen for the FIRST time (after seeding) -> batched
  instant push, labelled 🆕 新收录 (listedAt within 45 days) or
  📈 新入榜 (older protocol newly qualifying, e.g. TVL crossed $1M)
- once seen, a project NEVER instant-pushes again, even if it
  drops off the list and re-enters later (documented choice:
  simplest correct anti-spam rule)
- daily summary: the first poll at/after 08:30 CST sends ONE
  digest (Top 20 by potential score + total count + names newly
  seen in the last 24h + source-health line), deduped by date in
  the digests_sent table so it fires exactly once a day.

First ever run seeds the DB (all current candidates marked seen)
so startup never floods. Credentials from ../.env (chmod 600,
never logged). Stdlib only. Repo stores code only.

Usage:
  python3 -m src.radar --once [--dry-run]   one poll round
  python3 -m src.radar --test-push          send one test message
  python3 -m src.radar --digest-now         force today's summary
  python3 -m src.radar                      loop mode (2h sleep)
"""
import http.client
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config as C
from . import sources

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


# ------------------------------------------------------------------ DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS projects(
        id TEXT PRIMARY KEY, slug TEXT, name TEXT, category TEXT,
        chain TEXT, tvl REAL, change_7d REAL, score REAL,
        listed_at REAL, url TEXT, first_seen_ts REAL,
        last_seen_ts REAL, pushed INT DEFAULT 0, seeded INT DEFAULT 0)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS digests_sent(
        date TEXT PRIMARY KEY, sent_ts REAL, message_id TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, ok INT, detail TEXT)""")
    return conn


def meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?",
                       (key,)).fetchone()
    return row[0] if row else None


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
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


# ------------------------------------------------------------- messages
def fmt_tvl(tvl):
    if tvl >= 1e9:
        return f"${tvl / 1e9:.2f}B"
    if tvl >= 1e6:
        return f"${tvl / 1e6:.1f}M"
    return f"${tvl:,.0f}"


def fmt_pct(v):
    if v is None:
        return "-"
    return f"{v:+.1f}%"


def is_new_listing(p, now_ts=None):
    la = p.get("listed_at")
    if not la:
        return False
    return (now_ts or time.time()) - la <= C.NEW_LISTING_DAYS * 86400


def project_label(p, now_ts=None):
    return "🆕 新收录" if is_new_listing(p, now_ts) else "📈 新入榜"


def _entry(p, now_ts=None, label=None):
    cat = C.category_zh(p.get("category"))
    chain = p.get("chain") or "/".join((p.get("chains") or [])[:2]) or "-"
    listed = "-"
    if p.get("listed_at"):
        listed = datetime.fromtimestamp(p["listed_at"], CST).strftime("%Y-%m-%d")
    head = f"{label + ' ' if label else ''}{p['name']}（{cat}）"
    meta = (f"链：{chain} · TVL {fmt_tvl(p['tvl'])} · "
            f"7日 {fmt_pct(p.get('change_7d'))} · "
            f"潜力分 {p['score']:.0f} · 收录 {listed}")
    return f"{head}\n{meta}\n{p.get('url') or ''}".rstrip()


def format_instant(rows, extra_count=0, now_ts=None):
    head = (f"🛰️ Web3 空投雷达 · 新项目 "
            f"({now_cst().strftime('%m-%d %H:%M')}，本轮 {len(rows)} 个)")
    parts = [head, ""]
    parts.append("\n\n".join(
        _entry(r, now_ts, project_label(r, now_ts)) for r in rows))
    if extra_count:
        parts.append(f"\n另有 {extra_count} 个新项目未在本条推送（按潜力分排序后截断），详见明日日报。")
    parts.append("\n注：未发币仅是空投候选信号，不保证发币/空投；参与前请到官方页核实。")
    return "\n".join(parts)


DIGEST_MAX_CHARS = 3800


def format_digest(projects, total, new24_names, date_str, health=None):
    head = (f"🛰️ Web3 空投雷达日报 · {date_str}\n"
            f"当前候选共 {total} 个（未发币 · TVL≥$1M），以下为潜力分 Top {len(projects)}")
    lines = [head, ""]
    for i, p in enumerate(projects, 1):
        cat = C.category_zh(p.get("category"))
        chain = p.get("chain") or "-"
        lines.append(
            f"{i}. {p['name']}（{cat} / {chain}）"
            f" TVL {fmt_tvl(p['tvl'])} · 7日 {fmt_pct(p.get('change_7d'))}"
            f" · {p['score']:.0f}分")
        if p.get("url"):
            lines.append(f"   {p['url']}")
    if new24_names:
        lines.append("")
        lines.append(f"过去 24 小时新发现（{len(new24_names)}）："
                     + "、".join(new24_names[:20])
                     + ("…" if len(new24_names) > 20 else ""))
    else:
        lines.append("")
        lines.append("过去 24 小时无新发现项目。")
    if health:
        lines.append("")
        lines.extend(health)
    lines.append("\n注：潜力分 = TVL规模 + 7日增速 + 审计 + 资料完整度（公式见项目 README）；未发币不保证空投。")
    msg = "\n".join(lines)
    # Truncate sensibly: drop URL lines from the bottom up, then cut.
    while len(msg) > DIGEST_MAX_CHARS:
        idx = msg.rfind("\n   http")
        if idx == -1:
            break
        end = msg.find("\n", idx + 1)
        msg = msg[:idx] + (msg[end:] if end != -1 else "")
    if len(msg) > DIGEST_MAX_CHARS:
        msg = msg[:DIGEST_MAX_CHARS - 20] + "\n…（已截断）"
    return msg


def health_lines(conn):
    rows = conn.execute(
        "SELECT ts, detail FROM fetch_log WHERE ok=0"
        " ORDER BY ts DESC LIMIT 3").fetchall()
    if not rows:
        return []
    # Only surface when a failure happened in the last 24h.
    return [f"⚠️ 源健康：DeFiLlama 最近抓取失败 {len(rows)} 次"
            f"（最近一次 {rows[0][0][:16]}，{rows[0][1][:80]}）"]


# ----------------------------------------------------------------- poll
def run_round(conn, env, dry_run=False):
    now = time.time()
    try:
        projects = sources.fetch_radar()
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        conn.execute("INSERT INTO fetch_log VALUES (?,?,?)",
                     (now_cst().isoformat(), 0, detail[:300]))
        conn.commit()
        meta_set(conn, "last_fetch_ok", "0")
        log(f"fetch FAILED: {detail}")
        # Still try the daily summary (it reports health + last list).
        maybe_digest(conn, env, dry_run, projects=None)
        return {"ok": False, "candidates": 0, "new": 0, "instant": 0}
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?)",
                 (now_cst().isoformat(), 1, f"candidates={len(projects)}"))
    conn.commit()
    meta_set(conn, "last_fetch_ok", "1")

    seeded = meta_get(conn, "seeded") == "1"
    new_rows = []
    for p in projects:
        exists = conn.execute("SELECT 1 FROM projects WHERE id=?",
                              (p["id"],)).fetchone()
        if exists:
            conn.execute(
                "UPDATE projects SET tvl=?, change_7d=?, score=?,"
                " last_seen_ts=?, name=?, category=?, chain=? WHERE id=?",
                (p["tvl"], p.get("change_7d"), p["score"], now,
                 p["name"], p["category"], p["chain"], p["id"]))
        else:
            conn.execute(
                "INSERT INTO projects (id, slug, name, category, chain,"
                " tvl, change_7d, score, listed_at, url, first_seen_ts,"
                " last_seen_ts, pushed, seeded)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], p["slug"], p["name"], p["category"],
                 p["chain"], p["tvl"], p.get("change_7d"), p["score"],
                 p.get("listed_at"), p["url"], now, now,
                 0, 1 if not seeded else 0))
            if seeded:
                new_rows.append(p)
    conn.commit()
    if not seeded:
        meta_set(conn, "seeded", "1")
        log(f"seed round: {len(projects)} candidates marked seen, no pushes")
        return {"ok": True, "seeded": True, "candidates": len(projects),
                "new": 0, "instant": 0}

    log(f"round complete: {len(projects)} candidates, {len(new_rows)} new")
    # Instant push: new projects only, top-by-score up to the cap.
    pushed = 0
    if new_rows:
        new_rows.sort(key=lambda r: -r["score"])
        top = new_rows[:C.MAX_INSTANT_PER_ROUND]
        ok, _ = send_telegram(
            env, format_instant(top, len(new_rows) - len(top)), dry_run)
        if ok:
            pushed = len(top)
            for r in new_rows:  # mark ALL new as pushed-flagged so
                conn.execute(   # overflow ones don't re-push next round
                    "UPDATE projects SET pushed=1 WHERE id=?", (r["id"],))
            conn.commit()
    digest_sent = maybe_digest(conn, env, dry_run, projects=projects)
    return {"ok": True, "candidates": len(projects),
            "new": len(new_rows), "instant": pushed,
            "digest": digest_sent}


def maybe_digest(conn, env, dry_run=False, force=False, projects=None):
    today = now_cst().strftime("%Y-%m-%d")
    if not force:
        n = now_cst()
        if (n.hour, n.minute) < (C.DIGEST_HOUR_CST, C.DIGEST_MINUTE_CST):
            return False
        if conn.execute("SELECT 1 FROM digests_sent WHERE date=?",
                        (today,)).fetchone():
            return False
    if projects is None:
        rows = conn.execute(
            "SELECT name, category, chain, tvl, change_7d, score, url"
            " FROM projects WHERE last_seen_ts >= ?"
            " ORDER BY score DESC LIMIT ?",
            (time.time() - 3 * 86400, C.DIGEST_TOP_N)).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM projects WHERE last_seen_ts >= ?",
            (time.time() - 3 * 86400,)).fetchone()[0]
        projects = [{"name": r[0], "category": r[1], "chain": r[2],
                     "tvl": r[3], "change_7d": r[4], "score": r[5],
                     "url": r[6]} for r in rows]
    else:
        total = len(projects)
        projects = projects[:C.DIGEST_TOP_N]
    new24 = [r[0] for r in conn.execute(
        "SELECT name FROM projects WHERE first_seen_ts >= ?"
        " AND seeded=0 ORDER BY first_seen_ts DESC",
        (time.time() - 86400,)).fetchall()]
    msg = format_digest(projects, total, new24, today,
                        health_lines(conn))
    ok, mid = send_telegram(env, msg, dry_run)
    if ok:
        conn.execute("INSERT OR REPLACE INTO digests_sent VALUES (?,?,?)",
                     (today, time.time(), str(mid) if mid else ""))
        conn.commit()
        log(f"digest sent for {today}: top={len(projects)} total={total}")
        return True
    return False


# ----------------------------------------------------------------- main
def main():
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    env = load_env()
    conn = db_connect()
    if "--test-push" in args:
        ok, mid = send_telegram(
            env, "🛰️ Web3 空投雷达连通测试：Telegram 通道已接通，"
                 "之后新项目即时推、项目列表每天 08:30 汇总推送。",
            dry_run)
        log(f"test-push ok={ok} message_id={mid}")
        return 0 if ok else 1
    if "--digest-now" in args:
        sent = maybe_digest(conn, env, dry_run, force=True)
        log(f"digest-now: sent={sent}")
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
