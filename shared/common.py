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


def _amd_opener():
    """Opener for AMD Token Factory calls only. When AMD_TRANSLATE_PROXY
    is set (VPS: a localhost relay to a proxy exit AMD accepts), just
    these translation calls go through it; every other request in this
    module (Telegram, RSSHub, news sources) keeps its direct
    connection. Without the variable this is a plain direct opener,
    identical to urllib.request.urlopen."""
    proxy = os.environ.get("AMD_TRANSLATE_PROXY")
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"https": proxy}))
    return urllib.request.build_opener()


# ------------------------------------------- AMD translation v2 (2026-12-14)
# Why v2: live A/B on 2026-12-14 showed three production defects.
# 1) musk/cz callers never passed style="tweet", so tweets went through
#    the headline prompt ("Robotaxi saving black cats" -> 救小黑猫).
# 2) One-line-per-item parsing breaks on any multi-line post: every
#    model was rejected on line count and the push went out in English.
# 3) No number/entity validation, so dropped figures passed silently.
# v2 uses JSON items (ids preserve alignment + embedded newlines), a
# per-style glossary + few-shot examples, number preservation checks
# with one correction retry, and per-style model routing (tweet slang
# reads best on Qwen4; headlines/markets are faster and exact on
# DeepSeek-V4-Flash). DeepSeek-V4.1-Flash stays excluded (user order).

def _translate_system_prompt(style):
    common_rules = (
        "You are a professional English-to-Simplified-Chinese translator. "
        "Translate meaning and tone faithfully; never add information, "
        "never explain, never soften sarcasm or slang into formal prose. "
        "Preserve every number, percentage, price, date and unit exactly "
        "(digits must survive; 'December 31' may become '12月31日'). "
        "Preserve line breaks inside each item, emoji, @usernames, "
        "$TICKERS, URLs and #hashtags unchanged. "
        "Return ONLY valid JSON, no markdown fences, in exactly this shape: "
        '{"items":[{"id":0,"zh":"..."}]} with one entry per input id, '
        "same ids, no extra keys.")
    if style == "tweet":
        return (common_rules + "\nStyle: social-media post, natural spoken "
                "Chinese as a native speaker would post it.\n"
                "Keep in English: Robotaxi, Tesla, FSD, SpaceX, Starlink, "
                "xAI, Grok, Binance, BNB, Optimus, Neuralink.\n"
                "Glossary: Starship->星舰; tower chopsticks->发射塔筷子臂; "
                "in a driving/Robotaxi context 'saving' an animal means "
                "avoiding it -> 避开/不会压到, NEVER 拯救; FUD->唱衰的恐慌言论"
                "（FUD）; SAFU->资金安全（SAFU）; a standalone '4' from CZ "
                "means his rule 4 'ignore FUD' -> 不要理会FUD; wagmi->我们终将成功; "
                "ngmi->没救了; rekt->亏惨了/爆仓; moon (verb)->暴涨; dip->回调下跌; "
                "ATH->历史新高; bull/bear market->牛市/熊市; build (crypto)->"
                "埋头建设/做产品.\n"
                "Examples:\n"
                '{"id":0,"text":"Robotaxi saving black cats at night"} -> '
                '{"id":0,"zh":"Robotaxi 在夜间避开黑猫，不会压到它们"}\n'
                '{"id":1,"text":"4. Funds are SAFU"} -> '
                '{"id":1,"zh":"不要理会FUD，资金安全（SAFU）"}')
    if style == "market":
        return (common_rules + "\nStyle: prediction-market question/title, "
                "concise and unambiguous.\n"
                "Glossary: Bitcoin->比特币; Ethereum->以太坊; Fed->美联储; "
                "Trump->特朗普; Spread->让分盘; Over/Under->高于/低于; "
                "Yes/No->是/否; Winner->胜者; close above->收盘高于; "
                "keep tickers (BTC, ETH) and obscure team/company names in "
                "English, use standard Chinese for well-known people/places.\n"
                "Examples:\n"
                '{"id":0,"text":"Will Bitcoin close above $100,000 on '
                'December 31?"} -> {"id":0,"zh":"比特币会在12月31日收盘高于'
                '100,000美元吗？"}')
    return (common_rules + "\nStyle: news headline, concise Chinese news "
            "style, no added facts, keep attribution verbs (says->称).\n"
            "Standard names: Fed->美联储; White House->白宫; Trump->特朗普; "
            "Bitcoin->比特币; Ethereum->以太坊; Nvidia->英伟达; Tesla->特斯拉; "
            "Apple->苹果; Microsoft->微软; Amazon->亚马逊; Alphabet/Google->谷歌; "
            "Meta->Meta; OpenAI->OpenAI. Other foreign proper nouns: use the "
            "established Chinese name when one exists, otherwise keep the "
            "Latin spelling — do not invent transliterations.\n"
            "Examples:\n"
            '{"id":0,"text":"Fed holds rates steady at 4.25%-4.50%"} -> '
            '{"id":0,"zh":"美联储维持利率在4.25%-4.50%不变"}')


_NUM_CHECK = re.compile(r"\d[\d,.]*%?")


def _missing_numbers(orig, zh):
    """Numeric tokens (>=2 chars, or carrying '.'/'%') in orig that do
    not survive in zh. Single digits are exempt: CZ's standalone '4'
    is slang for 'ignore FUD' and must be allowed to become words.
    Commas are ignored so 100,000 == 100000. Chinese unit conversion
    counts as preserved: $5.2 billion -> 52亿美元 (x10), 5.2 million
    -> 520万美元 (x100); trillion keeps its digits (1.5万亿)."""
    zh_norm = (zh or "").replace(",", "")
    missing = []
    for tok, unit in re.findall(
            r"(\d[\d,]*(?:\.\d+)?%?)\s*(billion|million|trillion)?",
            orig or "", flags=re.I):
        if len(tok) < 2 and "." not in tok and "%" not in tok:
            continue
        plain = tok.replace(",", "")
        if plain in zh_norm:
            continue
        accepted = False
        try:
            val = float(plain.rstrip("%"))
            if unit:
                # billion: 5.2 -> 52亿; million: 890 -> 89000万 or 8.9亿
                convs = {"billion": [val * 10],
                         "million": [val * 100, val / 100]}.get(
                             unit.lower(), [])
                for conv in convs:
                    conv_s = (str(int(conv)) if conv == int(conv)
                              else str(round(conv, 4)))
                    if conv_s in zh_norm:
                        accepted = True
                        break
            if not accepted and val >= 10000 and "%" not in plain:
                # 120,000 -> 12万 is correct Chinese, not a drop
                conv = val / 10000
                conv_s = (str(int(conv)) if conv == int(conv)
                          else str(conv))
                accepted = (conv_s + "万") in (zh or "")
        except ValueError:
            pass
        if not accepted:
            missing.append(tok)
    return missing


def _parse_translate_json(content, n):
    """Parse the v2 JSON reply into an id-ordered list, or None."""
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
        items = data["items"]
        by_id = {int(it["id"]): str(it["zh"]).strip() for it in items}
    except Exception:
        return None
    if sorted(by_id) != list(range(n)) or not all(by_id.values()):
        return None
    return [by_id[i] for i in range(n)]


def _amd_chat_once(cand, messages, auth, timeout, max_tokens):
    """One chat/completions call. Returns content string, or raises
    _AmdAuthError on 401/403; other failures return None."""
    body = json.dumps({
        "model": cand, "messages": messages,
        "temperature": 0, "max_tokens": max_tokens}).encode("utf-8")
    req = urllib.request.Request(
        _AMD_API_URL, data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": auth})
    try:
        with _amd_opener().open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as exc:
        log(f"WARNING: AMD translate HTTP {exc.code} model={cand}")
        if exc.code in (401, 403):
            raise _AmdAuthError()
        return None
    except Exception as exc:
        log(f"WARNING: AMD translate failed model={cand}: {exc}")
        return None
    return ((data.get("choices") or [{}])[0].get("message")
            or {}).get("content") or ""


class _AmdAuthError(Exception):
    pass


def _amd_chat_translate(texts, model, auth, timeout=25, style="headline",
                        fallback_models=None):
    """Translate `texts` to zh-CN, list aligned with input, or None.
    v2 JSON mode with number checks + one correction retry per model;
    legacy one-line parsing only as a last resort for single-line
    inputs. A timeout/429/5xx/bad reply moves to the next model;
    only 401/403 (auth, same for every model) aborts at once."""
    candidates = [model]
    m = re.match(r"^(.*)-\d{4}$", model)
    if m:
        candidates.append(m.group(1))
    for fb in (fallback_models or []):
        if fb and fb not in candidates:
            candidates.append(fb)
    payload = json.dumps(
        {"items": [{"id": i, "text": t} for i, t in enumerate(texts)]},
        ensure_ascii=False)
    system = _translate_system_prompt(style)
    max_tokens = min(4000, max(800, 500 * len(texts)))
    for cand in candidates:
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": payload}]
        try:
            content = _amd_chat_once(cand, messages, auth, timeout,
                                     max_tokens)
            if content is None:
                continue  # _amd_chat_once already logged the cause
            result = _parse_translate_json(content, len(texts)) \
                if content else None
            if result is not None:
                bad = [(i, _missing_numbers(o, z))
                       for i, (o, z) in enumerate(zip(texts, result))]
                bad = [(i, miss) for i, miss in bad if miss]
                if bad:
                    detail = "; ".join(
                        f"id {i} dropped {miss}" for i, miss in bad)
                    log(f"WARNING: AMD translate {detail} model={cand}; "
                        f"one correction retry")
                    fix = messages + [
                        {"role": "assistant", "content": content},
                        {"role": "user", "content":
                         f"Correction: {detail}. Re-translate ALL items, "
                         f"preserving every number exactly. Return ONLY "
                         f"the full JSON in the same shape."}]
                    content2 = _amd_chat_once(cand, fix, auth, timeout,
                                              max_tokens)
                    result2 = _parse_translate_json(content2, len(texts)) \
                        if content2 else None
                    if result2 is not None and not any(
                            _missing_numbers(o, z)
                            for o, z in zip(texts, result2)):
                        result = result2
                    else:
                        log(f"WARNING: AMD translate correction failed "
                            f"model={cand} (trying next model)")
                        continue
                if all(re.search(r"[一-鿿]", z) or z == o
                       for z, o in zip(result, texts)):
                    if cand != model:
                        log(f"AMD translate succeeded via fallback "
                            f"model={cand}")
                    return result
                log(f"WARNING: AMD translate line without Chinese "
                    f"model={cand} (trying next model)")
                continue
            # JSON failed: legacy line mode only when it can align
            if content and all("\n" not in t for t in texts):
                lines = [ln.strip() for ln in content.strip().splitlines()
                         if ln.strip()]
                if len(lines) == len(texts) and all(
                        re.search(r"[一-鿿]", ln) or ln == o
                        for ln, o in zip(lines, texts)) and not any(
                        _missing_numbers(o, z)
                        for o, z in zip(texts, lines)):
                    log(f"AMD translate used legacy line mode "
                        f"model={cand}")
                    return lines
            log(f"WARNING: AMD translate unparseable reply "
                f"model={cand} (trying next model)")
        except _AmdAuthError:
            return None
    return None


def translate_amd_batch(texts, env=None, timeout=45, style="headline"):
    """Batch EN->ZH via AMD Token Factory. Returns a list aligned
    with `texts`, or None when AMD is unavailable / every model
    fails — callers then push the original English and never block
    a push. (MyMemory retired 2026-12-09, user decision.)
    Model routing (2026-12-14 A/B): tweet style defaults to
    Qwen4-35B-A3B (best slang nuance); headline/market default to
    DeepSeek-V4-Flash (faster, exact on figures). Fallbacks cover
    the other chain models; DeepSeek-V4.1-Flash excluded (highest
    load, user decision 2026-12-12). AMD_TRANSLATE_MODEL in .env
    overrides the primary for every style;
    AMD_TRANSLATE_FALLBACK_MODELS (comma-separated, empty disables)
    overrides fallbacks. Already-Chinese lines pass through."""
    items = [(t or "").strip() for t in (texts or [])]
    if not items or not any(items):
        return None
    if all(_is_mostly_cjk(t) for t in items):
        return list(items)
    auth = _amd_auth_header(env)
    if not auth:
        return None
    env_model = (env or {}).get("AMD_TRANSLATE_MODEL")
    if env_model:
        model = env_model
        default_fb = ["DeepSeek-V4-Flash", "Qwen4-35B-A3B",
                      "Qwen3.8-27B"]
    elif style == "tweet":
        model = "Qwen4-35B-A3B"
        default_fb = ["DeepSeek-V4-Flash", "Qwen3.8-27B"]
    else:
        model = "DeepSeek-V4-Flash"
        default_fb = ["Qwen4-35B-A3B", "Qwen3.8-27B"]
    raw_fb = (env or {}).get("AMD_TRANSLATE_FALLBACK_MODELS")
    if raw_fb is None:
        fallback_models = [m for m in default_fb if m != model]
    else:
        fallback_models = [m.strip() for m in raw_fb.split(",")
                           if m.strip()]
    return _amd_chat_translate(items, model, auth, timeout=timeout,
                               style=style,
                               fallback_models=fallback_models)


_EN_WORD = re.compile(r"[A-Za-z]{2,}")
_NUM_TOKEN = re.compile(r"\d[\d,.]*%?")


def _has_english_prose(t):
    """True when a line carries actual English prose (>=3 English
    words). Tickers, venue names and units alone (BTC, binance,
    24h) do not count, so numeric Chinese alerts never trigger an
    AMD call."""
    return len(_EN_WORD.findall(t or "")) >= 3


def ensure_chinese_text(text, env=None, style="headline", timeout=45):
    """Safety net for Telegram pushes (user rule 2026-12-14: every
    TG push project API-translates to Chinese before pushing).
    Returns `text` unchanged when it is already Chinese / numeric /
    symbols-only (no AMD call, no quota spent). Lines containing
    English prose are batch-translated via AMD Token Factory in one
    call; HTML tags on a translated line are stripped (losing bold
    on that line beats pushing English). A translated line that
    drops a number present in the original is rejected and the
    original line kept; lines with URLs are never touched.
    Fail-open: any AMD failure returns the original text, so a
    translation outage never blocks a push."""
    if not text:
        return text
    lines = text.split("\n")
    todo_idx = []
    todo = []
    for i, ln in enumerate(lines):
        plain = re.sub(r"<[^>]+>", "", ln).strip()
        if "http://" in plain or "https://" in plain:
            continue
        if _is_mostly_cjk(plain):
            continue
        if _has_english_prose(plain):
            todo_idx.append(i)
            todo.append(plain)
    if not todo:
        return text
    zh = translate_amd_batch(todo, env, timeout=timeout, style=style)
    if zh is None:
        log("WARNING: ensure_chinese_text: AMD unavailable, "
            "pushing original text")
        return text
    for i, orig, tr in zip(todo_idx, todo, zh):
        if not tr or tr == orig:
            continue
        missing = [n for n in _NUM_TOKEN.findall(orig)
                   if n not in tr]
        if missing:
            log(f"WARNING: ensure_chinese_text: translation dropped "
                f"numbers {missing}, keeping original line")
            continue
        lines[i] = tr
    return "\n".join(lines)


def _amd_analyze_prompt(prompt, env=None, timeout=60, max_tokens=600):
    """One-shot AMD Token Factory analysis call (same auth as
    translation; primary Qwen4-35B-A3B, fallbacks DeepSeek-V4-Flash
    then Qwen3.8-Flash-Next. DeepSeek-V4.1-Flash excluded (highest
    load, user decision 2026-12-12); DeepSeek-V4-Flash is the page's
    DeepSeek-V4-Flash-0731 card, API id undated). Returns the model's
    reply text, or None when AMD is unavailable / unconfigured /
    every model fails. Callers append the analysis when present and
    push without it otherwise — analysis never blocks a push beyond
    the per-model timeouts."""
    auth = _amd_auth_header(env)
    if not auth:
        return None
    model = ((env or {}).get("AMD_TRANSLATE_MODEL")
             or "Qwen4-35B-A3B")
    raw_fb = (env or {}).get("AMD_TRANSLATE_FALLBACK_MODELS")
    if raw_fb is None:
        fallback_models = ["DeepSeek-V4-Flash", "Qwen3.8-Flash-Next"]
    else:
        fallback_models = [m.strip() for m in raw_fb.split(",")
                           if m.strip()]
    candidates = [model]
    m = re.match(r"^(.*)-\d{4}$", model)
    if m:
        candidates.append(m.group(1))
    for fb in (fallback_models or []):
        if fb and fb not in candidates:
            candidates.append(fb)
    for cand in candidates:
        body = json.dumps({
            "model": cand,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": max_tokens}).encode("utf-8")
        req = urllib.request.Request(
            _AMD_API_URL, data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": auth})
        try:
            with _amd_opener().open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            content = ((data.get("choices") or [{}])[0].get("message")
                       or {}).get("content") or ""
        except urllib.error.HTTPError as exc:
            log(f"WARNING: AMD analysis HTTP {exc.code} model={cand}")
            if exc.code in (401, 403):
                return None
            continue
        except Exception as exc:
            log(f"WARNING: AMD analysis failed model={cand}: {exc} "
                f"(trying next model)")
            continue
        content = content.strip()
        if content:
            if cand != model:
                log(f"AMD analysis succeeded via fallback model={cand}")
            return content[:1200]
        log(f"WARNING: AMD analysis empty reply model={cand} "
            f"(trying next model)")
    return None


def analyze_market_impact(alert_text, env=None, timeout=60):
    """Market-impact analysis of a Polymarket alert/digest message:
    one line per market event (direction, high/medium/low impact,
    one-sentence reason), or None when AMD is unavailable."""
    text = (alert_text or "").strip()
    if not text:
        return None
    prompt = ("你是一名金融市场分析师。下面是一组 Polymarket 预测市场的异动"
              "提醒（包含概率变化与成交量）。请分析每条异动对金融市场"
              "（加密货币、美股、利率、汇率、大宗商品）可能的影响。\n"
              "要求：每条异动一行，格式为“事件简称：利好/利空/中性 · 影响"
              "高/中/低 — 一句话原因”。只写与金融市场有关的传导链条；"
              "明确无关的写“无明显影响”。不要编造价格和数据，不知道就写"
              "“不确定”。全部不超过 150 字，只返回分析内容，不要解释、"
              "不要开场白。\n\n" + text)
    return _amd_analyze_prompt(prompt, env, timeout=timeout)


def analyze_statement_impact(speaker, text, env=None, timeout=60,
                             tier=None, keyword="", focus=""):
    """Market-impact analysis of one statement-tracker post (Musk /
    CZ, user order 2026-12-15: 言论追踪也加入市场影响分析). Returns
    two Chinese lines — “利好/利空/中性 · 影响高/中/低 — 一句话原因”
    plus “波及：资产或板块” — or None when AMD is unavailable.
    `focus` carries the speaker-specific transmission channels the
    tracker wants watched (e.g. CZ listing hints -> BNB / named
    token). Jokes and routine posts are graded 影响低 / 无明显波及
    rather than dropped, so the push itself tells the reader the
    post can be ignored. Fail-open like every AMD helper here."""
    body = (text or "").strip()
    if not body:
        return None
    tier_note = ""
    if tier == 1:
        tier_note = "（系统已将其标为高影响/市场敏感帖"
        tier_note += f"，命中关键词：{keyword}）" if keyword else "）"
    elif tier == 2:
        tier_note = "（系统已将其标为公司/生态类帖"
        tier_note += f"，命中关键词：{keyword}）" if keyword else "）"
    prompt = ("你是一名金融市场分析师。下面是" + speaker +
              "在社交媒体上刚发布的一条帖子" + tier_note +
              "。请分析这条言论对金融市场（加密货币、美股、利率、汇率、"
              "大宗商品）可能的影响。\n")
    if focus:
        prompt += focus + "\n"
    prompt += ("要求：只返回两行。第一行格式：“利好/利空/中性 · 影响"
               "高/中/低 — 一句话原因”。第二行格式：“波及：资产或板块"
               "（没有就写无明显波及）”，只列真正波及的资产，不要逐项"
               "列无波及的类别。影响高低按短期波动与市场关注度评，不只"
               "看方向：可能在数分钟内引发量价异动的，即使方向中性也应"
               "标影响中或高；只有纯日常、玩笑、无新信息的帖子才标影响"
               "低。只写与金融市场有关的传导链条；玩笑、日常、与市场"
               "无关的内容第一行写“中性 · 影响低 — 与市场无明显关联”，"
               "第二行写“波及：无明显波及”。不要编造价格和数据，"
               "不知道就写“不确定”。全部不超过 120 字，只返回分析"
               "内容，不要解释、不要开场白。"
               "\n\n帖子原文：\n" + body)
    result = _amd_analyze_prompt(prompt, env, timeout=timeout,
                                 max_tokens=400)
    if result:
        # Models sometimes pad the two lines with a blank line;
        # collapse so the TG block stays compact.
        result = "\n".join(ln.strip() for ln in result.splitlines()
                           if ln.strip())
    return result


def analyze_news_impact(headline, titles=None, category="", env=None,
                        timeout=60, followup_outlets=None):
    """Market-impact analysis of one breaking-news burst cluster
    (breaking-alert, user order 2026-12-15: 重大突发也加入市场分析).
    Same two-line shape as analyze_statement_impact: direction +
    impact grade + one-sentence reason, then affected assets.
    `titles` are the per-outlet headlines of the same event (the
    multi-source confirmation is part of the signal); with
    `followup_outlets` set, the prompt asks whether the wider
    confirmation changes the grade. Fail-open: None on any AMD
    failure, the alert pushes without analysis."""
    head = (headline or "").strip()
    if not head:
        return None
    prompt = ("你是一名金融市场分析师。下面是一条刚爆发的重大突发新闻"
              "（多家独立媒体在短时间内集中报道同一事件）。请分析它对"
              "金融市场（加密货币、美股、利率、汇率、大宗商品）可能的"
              "影响。\n")
    if category:
        prompt += f"事件类别：{category}\n"
    prompt += f"主标题：{head}\n"
    extra = [t.strip() for t in (titles or []) if t and t.strip()
             and t.strip() != head]
    if extra:
        prompt += "各家媒体标题：\n" + "\n".join(
            f"- {t}" for t in extra[:6]) + "\n"
    if followup_outlets:
        prompt += (f"注：这是扩散跟进，该事件的报道已扩散至 "
                   f"{followup_outlets} 家媒体，重点看确认范围扩大"
                   f"是否改变影响评级。\n")
    prompt += ("要求：只返回两行。第一行格式：“利好/利空/中性 · 影响"
               "高/中/低 — 一句话原因”。第二行格式：“波及：资产或板块"
               "（没有就写无明显波及）”，只列真正波及的资产，不要逐项"
               "列无波及的类别。影响高低按短期波动与市场关注度评：战争、"
               "制裁、央行决议、监管、交易所黑客、ETF 等可能在数分钟内"
               "引发量价异动的标高或中；自然灾害看是否波及能源、供应链、"
               "保险；体育、娱乐、名人等与市场无关的写“中性 · 影响低 "
               "— 与市场无明显关联”加“波及：无明显波及”。区分已确认"
               "事实与传闻，标题带“据称/可能”时在原因里注明不确定。"
               "不要编造价格和数据，不知道就写“不确定”。全部不超过 "
               "120 字，只返回分析内容，不要解释、不要开场白。")
    result = _amd_analyze_prompt(prompt, env, timeout=timeout,
                                 max_tokens=400)
    if result:
        result = "\n".join(ln.strip() for ln in result.splitlines()
                           if ln.strip())
    return result



_TG_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_TG_TRAIL = "。，、；：！？…·)）】」』"
_TG_LABELS = (
    ("polymarket.com", "查看市场"),
    ("x.com", "查看原帖"),
    ("twitter.com", "查看原帖"),
    ("t.me", "打开链接"),
)


def tg_html(text):
    """Plain push text -> Telegram HTML: escape, then turn bare URLs
    into short text links (user rule 2026-12-17: 简短链接)."""
    esc = (text.replace("&", "&amp;").replace("<", "&lt;")
           .replace(">", "&gt;"))

    def _sub(m):
        url = m.group(0)
        trail = ""
        while url and url[-1] in _TG_TRAIL:
            trail = url[-1] + trail
            url = url[:-1]
        host = urllib.parse.urlparse(
            url.replace("&amp;", "&")).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        label = None
        for suffix, lab in _TG_LABELS:
            if host == suffix or host.endswith("." + suffix):
                label = lab
                break
        if label is None:
            label = f"原文·{host}" if host else "查看原文"
        return f'<a href="{url}">{label}</a>{trail}'

    return _TG_URL_RE.sub(_sub, esc)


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
    body = json.dumps({"chat_id": chat_id,
                       "text": tg_html(text[:3600]),
                       "parse_mode": "HTML",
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
    except urllib.error.HTTPError as exc:
        # HTML parse rejection etc.: fall back to plain text so the
        # push is never lost to formatting.
        log(f"WARNING: telegram HTML send HTTP {exc.code}; "
            f"retrying plain")
        try:
            plain = json.dumps({"chat_id": chat_id,
                                "text": text[:4000],
                                "disable_web_page_preview": True}
                               ).encode("utf-8")
            req2 = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=plain,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req2, timeout=20) as r2:
                resp2 = json.load(r2)
            ok2 = bool(resp2.get("ok"))
            mid2 = (resp2.get("result") or {}).get("message_id")
            log(f"telegram plain retry ok={ok2} message_id={mid2}")
            return ok2, mid2
        except Exception as exc2:
            log(f"ERROR: telegram plain retry failed: {exc2}")
            return False, None
    except (urllib.error.URLError, ValueError, OSError,
            http.client.HTTPException) as exc:
        log(f"ERROR: telegram send failed: {exc}")
        return False, None
