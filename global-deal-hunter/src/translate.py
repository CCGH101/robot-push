"""Title translation (EN/DE -> ZH) for Telegram pushes.

Engine: MyMemory ONLY (changed 2026-11-19 at Anthony's request
- API-first at first, then "只用 MyMemory" the same evening):

Free web API - MyMemory (api.mymemory.translated.net, no key).
Noticeably better quality than the local model and it translates
de->zh directly. Google gtx still answers 429 from this VM and
LibreTranslate/Lingva public instances timed out or errored when
re-tested on 2026-11-19, so MyMemory is the only free API wired
in. Quota: anonymous use is ~5,000 chars/day on the shared-IP;
passing a contact email as &de= (MYMEMORY_DE_EMAIL in .env,
wired through hunter.ensure_translations) raises it to ~50,000
chars/day per MyMemory's terms - this bot pushes at most a few
thousand chars of titles per day, so that is ample headroom.

The local offline model (Argos OPUS-MT via CTranslate2,
translate_batch_local below) is still in the tree but DISABLED:
config.TRANSLATE_LOCAL_FALLBACK is False, so titles the API
misses are pushed in the original language, exactly as Anthony
asked. Flip that one flag to bring the local fallback back.

This module stays stdlib-only (the bot itself is stdlib-only).
The local inference runs in a child process -
.venv-translate/bin/python running tools/translate_cli.py - so a
missing venv/model or a crash can never break a poll round:
translation is best-effort and the original title is pushed when
no translation comes back.

Only titles that are actually about to be pushed get translated
(lazily, at push time in hunter.ensure_translations), and results
are cached in the items table (title_zh), so each title is
translated at most once. Setup: bash tools/setup_translate.sh
"""
import html
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from . import config as C

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_CJK_RE = re.compile(r"[一-鿿]")
# OPUS-MT models occasionally append web-boilerplate hallucinations
# (archive.org / Wikipedia footers seen live on 2026-11-19). A
# result containing one of these is truncated at the marker, and
# rejected outright if nothing usable remains before it.
GARBAGE_MARKERS = ["互联网档案馆", "存档日期", "存档于", "原始内容存档",
                   "archive.org", "维基百科", "Wikimedia", "web.archive",
                   "互联网电影数据库", "的资料(英文)", "的資料(英文)"]

# Money is normalised to words before translation: the raw models
# drop or mangle bare currency symbols ($100 -> "100", or worse),
# while "100 dollars" reliably becomes "100美元".
_AMT_RE = re.compile(
    r"\$\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:[.,]\d+)?)\s?€|€\s?(\d[\d,]*(?:[.,]\d+)?)"
    r"|£\s?(\d[\d,]*(?:\.\d+)?)"
    r"|(\d[\d,]*(?:\.\d+)?)\s?\$(?![\d])")


def cjk_count(text):
    return len(_CJK_RE.findall(text or ""))


def needs_translation(title, feed_id=""):
    """True when a title is worth sending to the translator:
    feature on, feed not exempt (Chinese sources, Epic game
    names), and the title is not already mostly Chinese."""
    if not getattr(C, "TRANSLATE_ENABLED", False):
        return False
    if feed_id in getattr(C, "NO_TRANSLATE_FEEDS", set()):
        return False
    t = (title or "").strip()
    if len(t) < 4:
        return False
    n = cjk_count(t)
    if n >= 2 and n / max(len(t), 1) >= 0.3:
        return False  # already Chinese(-majority)
    return True


def source_lang(feed_id=""):
    return getattr(C, "FEED_LANG", {}).get(feed_id, "en")


def prep_money(text):
    def rep(m):
        if m.group(1):
            return f"{m.group(1)} dollars"
        if m.group(2):
            return f"{m.group(2).replace(',', '.')} euros"
        if m.group(3):
            return f"{m.group(3)} euros"
        if m.group(4):
            return f"{m.group(4)} pounds"
        if m.group(5):
            return f"{m.group(5)} dollars"
        return m.group(0)
    t = _AMT_RE.sub(rep, text or "")
    return t.replace("[", "").replace("]", "")


def clean_output(zh):
    zh = (zh or "").replace("▁", " ")
    # truncate at the EARLIEST boilerplate marker, wherever it sits
    cuts = [i for i in (zh.find(g) for g in GARBAGE_MARKERS) if i >= 0]
    if cuts:
        zh = zh[:min(cuts)]
    # the de pivot sometimes emits a stray standalone "QQ" token
    # where the source had a "|" or "&" separator
    zh = re.sub(r"(?<=[\s一-鿿])QQ(?=[\s,，]|$)", "", zh)
    zh = re.sub(r"\s+", " ", zh)
    zh = zh.strip(" ,，·-")
    if not re.search(r"[0-9A-Za-z一-鿿]", zh):
        return ""  # only punctuation survived (e.g. garbage prefix)
    return zh


def valid_zh(original, zh):
    """A translation counts only if it is real, usable Chinese:
    has CJK, is not the input echoed back, carries no boilerplate
    hallucination, and is not wildly longer than the original."""
    if not zh or zh == (original or "").strip():
        return False
    if any(g in zh for g in GARBAGE_MARKERS):
        return False
    if cjk_count(zh) < 2:
        return False
    if len(zh) > len(original or "") * 1.6 + 20:
        return False
    return True


# MyMemory quota/usage warnings arrive disguised as the
# "translation" itself (breaking-alert learned this the hard way);
# any result carrying one of these markers is rejected outright.
API_REJECT_MARKERS = ["MYMEMORY", "INVALID", "QUOTA",
                      "USED ALL AVAILABLE", "NO QUERY SPECIFIED",
                      "PLEASE SELECT TWO LANGUAGES"]


def translate_one_api(text, lang="en", timeout=None, de_email=None):
    """One title via the MyMemory free API -> zh or "".
    Sends the original text (the API handles $/EUR amounts
    natively, better than the local model's prep_money path).
    de_email (or the MYMEMORY_DE_EMAIL env var) goes out as &de=
    and raises the daily quota from ~5k to ~50k chars."""
    base = getattr(C, "TRANSLATE_API_BASE",
                   "https://api.mymemory.translated.net/get")
    timeout = timeout or getattr(C, "TRANSLATE_API_TIMEOUT_S", 8)
    q = urllib.parse.quote((text or "")[:400])
    url = f"{base}?q={q}&langpair={lang}|zh-CN"
    de = (de_email or os.environ.get("MYMEMORY_DE_EMAIL", "")).strip()
    if de:
        url += f"&de={urllib.parse.quote(de)}"
    req = urllib.request.Request(
        url, headers={"User-Agent": "global-deal-hunter/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", "ignore"))
    if str(data.get("responseStatus")) != "200" \
            or data.get("quotaFinished"):
        return ""
    zh = html.unescape(
        ((data.get("responseData") or {}).get("translatedText")
         or "")).strip()
    if any(m in zh.upper() for m in API_REJECT_MARKERS):
        return ""
    zh = clean_output(zh)
    return zh if valid_zh(text, zh) else ""


def translate_batch_api(items, log=print, de_email=None):
    """items via the free API -> {key: zh}. Per-item requests
    (the API has no batch endpoint). After 3 consecutive failures
    the API is treated as down/quota-exhausted for this batch and
    the rest is skipped - no point hammering a dead quota once
    per title."""
    if not getattr(C, "TRANSLATE_API_ENABLED", False):
        return {}
    out = {}
    fails = 0
    for it in items:
        try:
            zh = translate_one_api(it.get("text", ""),
                                   it.get("lang", "en"),
                                   de_email=de_email)
        except Exception as exc:
            zh = ""
            if fails == 0:
                log(f"translate api: first failure: "
                    f"{type(exc).__name__}: {exc}")
        if zh:
            out[it["key"]] = zh
            fails = 0
        else:
            fails += 1
            if fails >= 3:
                log("translate api: 3 consecutive failures, "
                    "skipping the rest of this batch")
                break
    if out:
        log(f"translate api: {len(out)}/{len(items)} titles")
    return out


def translator_paths(root=None):
    root = root or ROOT
    return (os.path.join(root, ".venv-translate", "bin", "python"),
            os.path.join(root, "tools", "translate_cli.py"),
            os.path.join(root, "models"))


def translate_batch_local(items, root=None, timeout=None, log=print):
    """items: [{key, text, lang}] -> {key: zh} via the local
    model. One child process per batch (model load ~1s, then
    ~0.4s/title). Any failure - venv/model missing, timeout, bad
    output - returns what could be salvaged, usually {}."""
    if not items:
        return {}
    py, cli, models = translator_paths(root)
    if not (os.path.isfile(py) and os.path.isfile(cli)
            and os.path.isdir(models)):
        log("translate: venv/model not installed "
            "(run tools/setup_translate.sh); skipping")
        return {}
    timeout = timeout or getattr(C, "TRANSLATE_TIMEOUT_S", 120)
    payload = json.dumps({"items": items}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [py, cli], input=payload, capture_output=True, text=True,
            timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as exc:
        log(f"translate: child failed: {type(exc).__name__}: {exc}")
        return {}
    if proc.returncode != 0:
        log(f"translate: child exit {proc.returncode}: "
            f"{(proc.stderr or '')[:200]}")
        return {}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        log("translate: child returned unparseable output")
        return {}
    originals = {it["key"]: it["text"] for it in items}
    out = {}
    for r in data.get("results", []):
        zh = clean_output(r.get("zh", ""))
        if valid_zh(originals.get(r.get("key"), ""), zh):
            out[r["key"]] = zh
    return out


def translate_batch(items, root=None, timeout=None, log=print,
                    de_email=None):
    """items: [{key, text, lang}] -> {key: zh}. MyMemory only
    (Anthony, 2026-11-19): the local offline model runs ONLY when
    config.TRANSLATE_LOCAL_FALLBACK is True (currently False).
    Whatever the API misses is simply absent and the caller
    pushes the original title."""
    if not items:
        return {}
    out = {}
    try:
        out = translate_batch_api(items, log=log, de_email=de_email)
    except Exception as exc:  # belt+braces: API must never sink a round
        log(f"translate api: batch failed: {type(exc).__name__}: {exc}")
    missing = [it for it in items if it["key"] not in out]
    if missing and getattr(C, "TRANSLATE_LOCAL_FALLBACK", False):
        local = translate_batch_local(missing, root=root,
                                      timeout=timeout, log=log)
        if local:
            log(f"translate local: {len(local)}/{len(missing)} "
                f"fallback titles")
        out.update(local)
    return out
