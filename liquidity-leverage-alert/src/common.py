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
import random
import re
import string
import subprocess
import time
import urllib.error
import urllib.parse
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


# ------------------------------------------------------------- translation
_GENERATED_DE_EMAIL = None
_DE_DOMAINS = ("gmail.com", "outlook.com", "hotmail.com", "yahoo.com")


def mymemory_de_email(env=None):
    """The &de= contact email for MyMemory: the project's
    MYMEMORY_DE_EMAIL from .env when configured (raises the free
    daily quota from ~5k to ~50k chars); otherwise a randomly
    generated address, created once per process and reused for
    the process's lifetime (built into the code at Anthony's
    request, 2026-11-19, so no project needs .env setup for it).
    MyMemory does not verify the address (live-tested)."""
    global _GENERATED_DE_EMAIL
    de = (env or {}).get("MYMEMORY_DE_EMAIL")
    if de:
        return de
    if _GENERATED_DE_EMAIL is None:
        local = "".join(random.choices(string.ascii_lowercase, k=8)
                        + random.choices(string.digits, k=6))
        _GENERATED_DE_EMAIL = f"{local}@{random.choice(_DE_DOMAINS)}"
    return _GENERATED_DE_EMAIL


def translate_zh(text, env=None, timeout=6):
    """Best-effort EN/DE->ZH. Primary channel is the MyMemory
    free API; when it fails (its free quota is throttled per
    egress IP and intermittently returns 429, verified
    2026-11-20), the local NLLB model in _translate_local is
    the fallback (Anthony's choice 2026-11-20: MyMemory stays
    primary, local is the backstop). Returns None only when
    both fail - callers never wait on or break for translation.
    A result only counts if it actually contains CJK:
    MyMemory's quota-exhaustion warning arrives disguised as
    the 'translation' (verified 2026-11-18), and responseStatus /
    quotaFinished are checked on top. Already-Chinese text (CJK
    majority) is returned as None so callers keep the original."""
    t = (text or "").strip()
    if len(t) < 4:
        return None
    cjk = len(re.findall(r"[一-鿿]", t))
    if cjk >= 2 and cjk / len(t) >= 0.3:
        return None
    try:
        q = urllib.parse.quote(t[:400])
        url = (f"https://api.mymemory.translated.net/get?q={q}"
               f"&langpair=en|zh-CN"
               f"&de={urllib.parse.quote(mymemory_de_email(env))}")
        req = urllib.request.Request(
            url, headers={"User-Agent": "robot-push/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        zh = ""
        if str(data.get("responseStatus")) == "200" \
                and not data.get("quotaFinished"):
            zh = ((data.get("responseData") or {})
                  .get("translatedText") or "").strip()
        if zh and zh.lower() != t.lower() \
                and "INVALID" not in zh and "MYMEMORY" not in zh \
                and "QUOTA" not in zh.upper() \
                and re.search(r"[一-鿿]", zh):
            return zh
    except Exception:
        pass
    return _translate_local(t, env)


# ------------------------------------------- local MT fallback (NLLB)
_LOCAL_MT_DIR = os.path.join(os.path.expanduser("~"),
                             "workspace", "translate-local")
_LOCAL_MT_PY = os.path.join(_LOCAL_MT_DIR, ".venv", "bin", "python")
_LOCAL_MT_CLI = os.path.join(_LOCAL_MT_DIR, "translate_cli.py")
_LOCAL_MT_DOWN_UNTIL = 0.0
_DE_WORDS = frozenset({
    "der", "die", "das", "und", "oder", "für", "mit", "von", "im",
    "am", "ist", "ein", "eine", "einen", "einem", "monat", "angebot",
    "angebote", "kostenlos", "nur", "jetzt", "sparen", "keine",
    "kein", "wird", "werden", "nach", "über", "auch", "beim"})


def _looks_german(t):
    if re.search(r"[äöüÄÖÜß]", t):
        return True
    words = re.findall(r"[a-z]+", t.lower())
    return sum(1 for w in words if w in _DE_WORDS) >= 2


def _translate_local(text, env=None):
    """Offline fallback: NLLB-200-distilled-600M (CTranslate2
    int8) installed at ~/workspace/translate-local, run as a
    one-shot subprocess so its ~750 MB never stays resident in
    a daemon (load ~2.3 s + ~1-3 s per string on this VM,
    benched 2026-11-20). Set TRANSLATE_LOCAL_FALLBACK=0 in a
    project's .env to disable. A hard failure (CLI missing or
    crashing) trips a 10-minute circuit breaker so a broken
    install cannot tax every call; a clean run that merely
    yields no usable Chinese does not trip it."""
    global _LOCAL_MT_DOWN_UNTIL
    if (env or {}).get("TRANSLATE_LOCAL_FALLBACK") == "0":
        return None
    if time.time() < _LOCAL_MT_DOWN_UNTIL:
        return None
    if not (os.path.isfile(_LOCAL_MT_PY)
            and os.path.isfile(_LOCAL_MT_CLI)):
        return None
    lang = "deu_Latn" if _looks_german(text) else "eng_Latn"
    try:
        proc = subprocess.run(
            [_LOCAL_MT_PY, _LOCAL_MT_CLI],
            input=json.dumps({"text": text[:1000], "lang": lang}),
            capture_output=True, text=True, timeout=150)
        out = json.loads(proc.stdout or "{}")
    except Exception:
        _LOCAL_MT_DOWN_UNTIL = time.time() + 600
        return None
    zh = (out.get("zh") or "").strip()
    if zh and zh.lower() != text.lower() \
            and re.search(r"[一-鿿]", zh):
        return zh
    return None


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
