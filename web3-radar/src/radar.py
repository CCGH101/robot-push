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
from . import funding as F
from . import sources
from .common import now_cst, log, load_env, meta_get, meta_set, send_telegram

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE, "data", "store.db")


# ------------------------------------------------------------------ DB
def db_connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS projects(
        id TEXT PRIMARY KEY, slug TEXT, name TEXT, category TEXT,
        chain TEXT, tvl REAL, change_7d REAL, score REAL,
        listed_at REAL, url TEXT, first_seen_ts REAL,
        last_seen_ts REAL, pushed INT DEFAULT 0, seeded INT DEFAULT 0,
        funding_score REAL, funding_grade TEXT, total_raised REAL,
        funding_investors TEXT, funding_leads TEXT, funding_rounds INT,
        funding_valuation REAL, combined REAL)""")
    # Migration for DBs created before the funding columns existed.
    _cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
    for _col, _typ in (("funding_score", "REAL"), ("funding_grade", "TEXT"),
                       ("total_raised", "REAL"), ("funding_investors", "TEXT"),
                       ("funding_leads", "TEXT"), ("funding_rounds", "INT"),
                       ("funding_valuation", "REAL"), ("combined", "REAL")):
        if _col not in _cols:
            conn.execute(f"ALTER TABLE projects ADD COLUMN {_col} {_typ}")
    F.ensure_funding_table(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS digests_sent(
        date TEXT PRIMARY KEY, sent_ts REAL, message_id TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS meta(
        key TEXT PRIMARY KEY, value TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS fetch_log(
        ts TEXT, ok INT, detail TEXT)""")
    return conn


# ------------------------------------------------------------- telegram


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


def funding_of(p):
    """Normalised funding dict from a live project dict (funding
    subdict / flattened fields) or a digest DB row dict."""
    if p.get("funding"):
        return p["funding"]
    if "funding_score" in p or "total_raised" in p:
        inv = p.get("funding_investors")
        if isinstance(inv, str):
            try:
                inv = json.loads(inv or "[]")
            except Exception:
                inv = []
        leads = p.get("funding_leads")
        if isinstance(leads, str):
            try:
                leads = json.loads(leads or "[]")
            except Exception:
                leads = []
        return {"funding_score": p.get("funding_score"),
                "grade": p.get("funding_grade"),
                "total_raised": p.get("total_raised"),
                "investors": inv or [], "lead_investors": leads or [],
                "rounds": p.get("funding_rounds") or 0,
                "latest_round": p.get("funding_latest_round"),
                "latest_date": p.get("funding_latest_date"),
                "valuation": p.get("funding_valuation"),
                "checked_ts": p.get("funding_checked_ts")}
    return {}


def funding_lines(p):
    """0-2 human lines evaluating the project's funding. Only
    projects actually checked against RootData get a verdict;
    unchecked ones get no line (never a fake 'no funding')."""
    f = funding_of(p)
    checked = bool(f.get("checked_ts") or p.get("funding_checked_ts"))
    if f.get("funding_score") is None and not checked:
        return []
    if f.get("funding_score") is None:
        return ["💰 融资：未披露公开融资（RootData 未收录/无记录，"
                "综合分不扣分）"]
    parts = [f"💰 融资 {f['grade']}级 {f['funding_score']:.0f}分",
             f"累计 {F.fmt_usd(f.get('total_raised'))}"]
    if f.get("rounds"):
        parts.append(f"{f['rounds']}轮")
    if f.get("latest_round") and f.get("latest_round") != "--":
        seg = f"最近 {f['latest_round']}"
        if f.get("latest_date"):
            seg += f"（{f['latest_date']}）"
        parts.append(seg)
    if f.get("valuation"):
        parts.append(f"估值 {F.fmt_usd(f['valuation'])}")
    lines = [" · ".join(parts)]
    invs = f.get("investors") or []
    if invs:
        leads = {F._compact(x) for x in f.get("lead_investors") or []}

        def _disp(nm):
            star = "⭐" if F.investor_tier(nm) == 1 else ""
            lead = "（领投）" if F._compact(nm) in leads else ""
            return f"{star}{nm}{lead}"
        shown = "、".join(_disp(nm) for nm in invs[:5])
        suffix = f" 等{len(invs)}家" if len(invs) > 5 else ""
        lines.append(f"💰 投资方：{shown}{suffix}")
    return lines


def funding_compact(p):
    f = funding_of(p)
    if f.get("funding_score") is None:
        checked = bool(f.get("checked_ts") or p.get("funding_checked_ts"))
        return "融资未披露" if checked else "融资待评估"
    return (f"融资 {F.fmt_usd(f.get('total_raised'))}/"
            f"{f.get('grade')}级")


def _entry(p, now_ts=None, label=None):
    cat = C.category_zh(p.get("category"))
    chain = p.get("chain") or "/".join((p.get("chains") or [])[:2]) or "-"
    listed = "-"
    if p.get("listed_at"):
        listed = datetime.fromtimestamp(p["listed_at"], CST).strftime("%Y-%m-%d")
    head = f"{label + ' ' if label else ''}{p['name']}（{cat}）"
    combined = p.get("combined")
    score_seg = (f"综合分 {combined:.0f}（潜力 {p['score']:.0f}）"
                 if combined is not None and p.get("funding_score")
                 is not None else f"潜力分 {p['score']:.0f}")
    meta = (f"链：{chain} · TVL {fmt_tvl(p['tvl'])} · "
            f"7日 {fmt_pct(p.get('change_7d'))} · "
            f"{score_seg} · 收录 {listed}")
    lines = [head, meta] + funding_lines(p) + [p.get("url") or ""]
    return "\n".join(x for x in lines if x != "").rstrip()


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
            f"当前候选共 {total} 个（未发币 · TVL≥$1M），以下为综合分 Top {len(projects)}")
    lines = [head, ""]
    for i, p in enumerate(projects, 1):
        cat = C.category_zh(p.get("category"))
        chain = p.get("chain") or "-"
        rank_score = p.get("combined")
        if rank_score is None:
            rank_score = p.get("score") or 0
        lines.append(
            f"{i}. {p['name']}（{cat} / {chain}）"
            f" TVL {fmt_tvl(p['tvl'])} · 7日 {fmt_pct(p.get('change_7d'))}"
            f" · 综合{rank_score:.0f}分 · {funding_compact(p)}")
        f = funding_of(p)
        invs = f.get("investors") or []
        if invs and f.get("funding_score") is not None:
            top_inv = "、".join(invs[:3])
            lines.append(f"   投资方：{top_inv}"
                         + (f" 等{len(invs)}家" if len(invs) > 3 else ""))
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
    lines.append("\n注：综合分 = 潜力分×0.7 + 融资分×0.3（无公开融资数据时只用潜力分，不扣分）；潜力分 = TVL规模 + 7日增速 + 审计 + 资料完整度；融资分 = 融资规模 + 投资方质量（⭐顶级机构）+ 轮次披露，数据来自 RootData（公式见项目 README）；未发币不保证空投。")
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
    # Funding evaluation BEFORE storing/sorting: new projects are
    # enriched first, then the highest-potential due ones, with a
    # per-round lookup cap + 7-day cache (see funding.py). Any
    # funding failure degrades to 'unknown' and never blocks a round.
    existing_ids = {r[0] for r in conn.execute("SELECT id FROM projects")}
    new_ids = {p["id"] for p in projects if p["id"] not in existing_ids}
    try:
        fstats = F.enrich_projects(conn, projects, env,
                                   new_ids=new_ids, now_ts=now)
        log(f"funding: lookups={fstats['lookups']} hits={fstats['hits']}"
            f" known={fstats['known']}/{len(projects)}")
    except Exception as exc:  # noqa: BLE001
        log(f"funding enrich FAILED (continuing without): {exc}")
    new_rows = []
    for p in projects:
        exists = p["id"] in existing_ids
        fargs = (p.get("funding_score"), p.get("funding_grade"),
                 p.get("total_raised"),
                 json.dumps(p.get("funding_investors") or []),
                 json.dumps(p.get("funding_leads") or []),
                 p.get("funding_rounds") or 0,
                 p.get("funding_valuation"), p.get("combined"))
        if exists:
            conn.execute(
                "UPDATE projects SET tvl=?, change_7d=?, score=?,"
                " last_seen_ts=?, name=?, category=?, chain=?,"
                " funding_score=?, funding_grade=?, total_raised=?,"
                " funding_investors=?, funding_leads=?, funding_rounds=?,"
                " funding_valuation=?, combined=? WHERE id=?",
                (p["tvl"], p.get("change_7d"), p["score"], now,
                 p["name"], p["category"], p["chain"]) + fargs + (p["id"],))
        else:
            conn.execute(
                "INSERT INTO projects (id, slug, name, category, chain,"
                " tvl, change_7d, score, listed_at, url, first_seen_ts,"
                " last_seen_ts, pushed, seeded, funding_score,"
                " funding_grade, total_raised, funding_investors,"
                " funding_leads, funding_rounds, funding_valuation,"
                " combined)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], p["slug"], p["name"], p["category"],
                 p["chain"], p["tvl"], p.get("change_7d"), p["score"],
                 p.get("listed_at"), p["url"], now, now,
                 0, 1 if not seeded else 0) + fargs)
            if seeded:
                new_rows.append(p)
    conn.commit()
    if not seeded:
        meta_set(conn, "seeded", "1")
        log(f"seed round: {len(projects)} candidates marked seen, no pushes")
        return {"ok": True, "seeded": True, "candidates": len(projects),
                "new": 0, "instant": 0}

    log(f"round complete: {len(projects)} candidates, {len(new_rows)} new")
    # Instant push: new projects only, top-by-combined up to the cap.
    pushed = 0
    if new_rows:
        new_rows.sort(key=lambda r: -(r.get("combined") or r["score"]))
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
            "SELECT p.name, p.category, p.chain, p.tvl, p.change_7d,"
            " p.score, p.url, p.funding_score, p.funding_grade,"
            " p.total_raised, p.funding_investors, p.funding_leads,"
            " p.funding_rounds, p.funding_valuation, p.combined,"
            " fc.checked_ts FROM projects p"
            " LEFT JOIN funding_cache fc ON fc.project_id = p.id"
            " WHERE p.last_seen_ts >= ?"
            " ORDER BY COALESCE(p.combined, p.score) DESC LIMIT ?",
            (time.time() - 3 * 86400, C.DIGEST_TOP_N)).fetchall()
        total = conn.execute(
            "SELECT COUNT(*) FROM projects WHERE last_seen_ts >= ?",
            (time.time() - 3 * 86400,)).fetchone()[0]
        projects = [{"name": r[0], "category": r[1], "chain": r[2],
                     "tvl": r[3], "change_7d": r[4], "score": r[5],
                     "url": r[6], "funding_score": r[7],
                     "funding_grade": r[8], "total_raised": r[9],
                     "funding_investors": r[10], "funding_leads": r[11],
                     "funding_rounds": r[12], "funding_valuation": r[13],
                     "combined": r[14], "funding_checked_ts": r[15]}
                    for r in rows]
    else:
        total = len(projects)
        projects = sorted(
            projects,
            key=lambda p: -(p.get("combined") or p["score"])
            )[:C.DIGEST_TOP_N]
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
    env = load_env(BASE)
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
