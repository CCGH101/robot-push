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
import sys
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


# ------------------------------------------- AMD Token Factory translation
_AMD_API_URL = ("https://developer.amd.com.cn/radeon/api/v1/"
                "chat/completions")
_AMD_HOST = "developer.amd.com.cn"
_AMD_CREDENTIAL = "custom.amd-token-factory"


def _is_mostly_cjk(t):
    cjk = len(re.findall(r"[一-鿿]", t))
    return cjk >= 2 and cjk / max(len(t), 1) >= 0.3


def _amd_auth_header(env):
    """Bearer value for the AMD API: the dynamic-credential surrogate
    for the registered custom.amd-token-factory connector when it can
    be obtained (the runtime swaps the surrogate for the real key
    only on requests to developer.amd.com.cn; the key itself is
    never visible here), else AMD_API_KEY from the project's .env.
    Returns None when neither is available."""
    try:
        sys.path.insert(
            0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import add_surrogate_to_request
        req = urllib.request.Request(_AMD_API_URL)
        add_surrogate_to_request(req, _AMD_CREDENTIAL,
                                 allowed_hosts=[_AMD_HOST])
        return req.get_header("Authorization")
    except Exception:
        pass
    key = (env or {}).get("AMD_API_KEY")
    return f"Bearer {key}" if key else None


def _amd_chat_translate(texts, model, auth, timeout=25):
    """One chat/completions call translating `texts` (EN headlines)
    to zh-CN, one line per input, same order. Returns the list or
    None. Tries `model`, then the same name with a trailing -MMDD
    date suffix stripped (Token Factory cards show dated names, the
    API has also accepted undated ones), so an AMD-side rename does
    not silently kill translation."""
    prompt = ("Translate each English news headline below to concise, "
              "natural Simplified Chinese, news-headline style. Return "
              "ONLY the translations, one per line, in the same order. "
              "No numbering, no quotes, no explanation. Transliterate "
              "foreign proper nouns into Chinese characters instead of "
              "leaving them in Latin letters.\n"
              + "\n".join(texts))
    candidates = [model]
    m = re.match(r"^(.*)-\d{4}$", model)
    if m:
        candidates.append(m.group(1))
    for cand in candidates:
        body = json.dumps({
            "model": cand,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 800}).encode("utf-8")
        req = urllib.request.Request(
            _AMD_API_URL, data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": auth})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            content = ((data.get("choices") or [{}])[0].get("message")
                       or {}).get("content") or ""
        except urllib.error.HTTPError as exc:
            log(f"WARNING: AMD translate HTTP {exc.code} model={cand}")
            if exc.code in (400, 404):
                continue
            return None
        except Exception as exc:
            log(f"WARNING: AMD translate failed: {exc}")
            return None
        lines = [ln.strip() for ln in content.strip().splitlines()
                 if ln.strip()]
        if len(lines) != len(texts):
            log(f"WARNING: AMD translate line count {len(lines)} != "
                f"{len(texts)}")
            return None
        if all(re.search(r"[一-鿿]", ln) or ln == orig
               for ln, orig in zip(lines, texts)):
            return lines
        log("WARNING: AMD translate returned a line without Chinese")
        return None
    return None


def translate_amd_batch(texts, env=None, timeout=45):
    """Batch EN->ZH via AMD Token Factory (free tier, 5 pts/day shared
    with GPU instances; one short call per push is a tiny fraction of
    that). Returns a list aligned with `texts`, or None when AMD is
    unavailable / unconfigured / the reply fails validation — callers
    then fall back to translate_zh per text and never block a push.
    Already-Chinese lines pass through untouched."""
    items = [(t or "").strip() for t in (texts or [])]
    if not items or not any(items):
        return None
    if all(_is_mostly_cjk(t) for t in items):
        return list(items)
    auth = _amd_auth_header(env)
    if not auth:
        return None
    model = ((env or {}).get("AMD_TRANSLATE_MODEL")
             or "DeepSeek-V4-Flash")
    return _amd_chat_translate(items, model, auth, timeout=timeout)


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
