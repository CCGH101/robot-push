"""Local title translation (EN/DE -> ZH) for Telegram pushes.

Why local: the free web translation APIs rate-limit this VM's
shared egress IP (MyMemory and Google gtx both answered HTTP 429
on 2026-11-19; breaking-alert's MyMemory path sees the same quota
exhaustion), so web-translated pushes would silently stay in the
original language most of the time. Argos Translate's open
OPUS-MT models run fully offline via CTranslate2 instead: no
quota, no credentials, ~0.4s per title, ~150 MB RSS. German has
no direct de->zh Argos package, so it pivots de->en->zh.

This module stays stdlib-only (the bot itself is stdlib-only).
The inference runs in a child process - .venv-translate/bin/python
running tools/translate_cli.py - so a missing venv/model or a
crash can never break a poll round: translation is best-effort
and the original title is pushed when no translation comes back.

Only titles that are actually about to be pushed get translated
(lazily, at push time in hunter.ensure_translations), and results
are cached in the items table (title_zh), so each title is
translated at most once. Setup: bash tools/setup_translate.sh
"""
import json
import os
import re
import subprocess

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


def translator_paths(root=None):
    root = root or ROOT
    return (os.path.join(root, ".venv-translate", "bin", "python"),
            os.path.join(root, "tools", "translate_cli.py"),
            os.path.join(root, "models"))


def translate_batch(items, root=None, timeout=None, log=print):
    """items: [{key, text, lang}] -> {key: zh}. One child process
    per batch (model load ~1s, then ~0.4s/title). Any failure -
    venv/model missing, timeout, bad output - returns what could
    be salvaged, usually {}."""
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
