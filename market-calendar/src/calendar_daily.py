#!/usr/bin/env python3
"""Market events + token unlock daily calendar - ONE Telegram digest per day.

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
  - Seed: data/seed.json - hand-verified 30-day calendar 2026-11-18..12-17
    (official schedules + DeFiLlama raw cross-checks, see plan doc).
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

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED_PATH = os.path.join(BASE, "data", "seed.json")
DB_PATH = os.path.join(BASE, "data", "store.db")
SNAP_DIR = os.path.join(BASE, "data", "snapshots")
FED_URL = "https://www.federalreserve.gov/json/calendar.json"
LLAMA_URL = "https://defillama-datasets.llama.fi/emissions/{slug}"
LLAMA_SLUGS = ["arbitrum", "aptos", "sui", "monad", "hyperliquid",
               "layerzero", "eigenlayer", "ethena", "movement", "starknet",
               "kaito", "morpho", "jito", "sei"]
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
    conn.execute("""CREATE TABLE IF NOT EXISTS macro_events(
        date TEXT, time TEXT, title TEXT, tier TEXT, note TEXT,
        PRIMARY KEY(date, title))""")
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
    seed = json.load(open(SEED_PATH, encoding="utf-8"))
    for e in seed.get("macro", []):
        conn.execute("INSERT OR REPLACE INTO macro_events VALUES (?,?,?,?,?)",
                     (e["date"], e.get("time", ""), e["title"],
                      e.get("tier", "B"), e.get("note", "")))
    for u in seed.get("unlocks", []):
        conn.execute("INSERT OR REPLACE INTO unlocks VALUES (?,?,?,?,?,?,?,?,?)",
                     (u["date"], u["token"], u.get("name", ""), u["amount"],
                      u.get("pct_circ"), u.get("usd", ""), u.get("recipients", ""),
                      u.get("confidence", ""), u.get("note", "")))
    conn.commit()
    return seed


def rows(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 market-calendar", "Accept-Encoding": "gzip"})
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
    lines = [f"📅 市场事件 + 代币解锁日报 · {target.strftime('%m月%d日')} 周{wd}"]

    def macro_on(ds):
        return rows(conn, "SELECT * FROM macro_events WHERE date=? AND tier IN ('S','A') ORDER BY time", (ds,))

    def unlock_on(ds):
        return rows(conn, "SELECT * FROM unlocks WHERE date=? ORDER BY pct_circ DESC", (ds,))

    def is_overlap(ds):
        return bool(macro_on(ds)) and any((u.get("pct_circ") or 0) >= 3 for u in unlock_on(ds))

    macro_today = macro_on(dstr)
    unlock_today = unlock_on(dstr)

    lines.append("\n【今日 · 宏观事件】")
    if macro_today:
        lines += [fmt_macro(e) for e in macro_today]
    else:
        lines.append("• 今日无 S/A 级宏观事件")

    lines.append("\n【今日 · 代币解锁】")
    if unlock_today:
        lines += [fmt_unlock(u) for u in unlock_today]
    else:
        lines.append("• 今日无值得预警的解锁")

    if is_overlap(dstr):
        lines.append("\n⚠️ 今日重叠：宏观大日 + 大额解锁同日，波动可能放大，注意仓位。")

    # Next 30 days, macro and unlocks in separate blocks.
    lines.append("\n【未来30天 · 宏观事件】")
    block = []
    for i in range(1, 31):
        d = target + timedelta(days=i)
        ds = d.strftime("%Y-%m-%d")
        ms = macro_on(ds)
        if not ms:
            continue
        parts = [f"{e['title']}[{e.get('tier', 'B')}]" for e in ms]
        mark = " ⚠️同日有大额解锁" if is_overlap(ds) else ""
        block.append(f"• {d.strftime('%m/%d')} 周{WEEKDAYS[d.weekday()]}·{i}天后：" + "；".join(parts) + mark)
    lines += block if block else ["• 未来30天无 S/A 级宏观事件（种子窗口已结束，待滚动更新）"]

    lines.append("\n【未来30天 · 代币解锁】")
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
    lines += block if block else ["• 未来30天无值得预警的解锁（种子窗口已结束，待滚动更新）"]

    lines.append("\n— 每日 08:00 一次推送 · 只报 S/A 级宏观 + 代币解锁 · 预警范围未来30天 · 数据：官方日程 + DeFiLlama 原始排期交叉核对（2026-11-17 快照，USD 会变）")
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
    if refresh:
        refresh_fed(conn)
        refresh_llama(conn)
    target = target or now_cst().date()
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
    env = load_env()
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
