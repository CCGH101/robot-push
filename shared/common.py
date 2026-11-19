"""Shared helpers for the robot-push Telegram bots (single source of truth).

This module is NOT imported from the repo root at runtime. Deployment
vendors it into each project as ``src/common.py``:

- ``bash deploy.sh`` copies it into every deployed project's ``src/``
  automatically, next to the project's own modules.
- For local runs / selfchecks inside a repo checkout, run
  ``python3 tools/sync_shared.py`` once to materialize ``src/common.py``
  in every project (the copies are gitignored; edit only this file).

Only helpers whose implementations were byte-identical across projects
live here. Project-specific variants stay in their projects on purpose:
polymarket-monitor's Telegram sender (delivered-on-weird-response patch
plus digest batching), etf-flow-tracker's, first-shock-detector's and
market-calendar's senders, and every project's ``http_get`` /
``db_connect`` (different retry, backoff and schema logic).
"""
import http.client
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def now_cst():
    return datetime.now(CST)


def log(msg):
    print(f"[{now_cst().strftime('%Y-%m-%d %H:%M:%S CST')}] {msg}",
          flush=True)


def load_env(base):
    env = {}
    path = os.path.join(base, ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def meta_get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?",
                       (key,)).fetchone()
    return row[0] if row else None


def meta_set(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
    conn.commit()


def rows(conn, sql, args=()):
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def fetch_log(conn, feed, ok, detail):
    conn.execute("INSERT INTO fetch_log VALUES (?,?,?,?)",
                 (now_cst().isoformat(), feed, 1 if ok else 0,
                  str(detail)[:300]))
    conn.commit()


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
