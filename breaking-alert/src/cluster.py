"""Same-event clustering - pure functions, unit-tested in selfcheck.

Titles from different outlets phrase the same event differently, so
matching uses canonicalised content tokens (synonyms folded), shared
numbers (very discriminative), and containment rather than a strict
Jaccard: a short wire headline can be fully contained in a longer one.
"""
import re
from . import config as C

_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(bbc news|bbc|the guardian|guardian|al jazeera|"
    r"france 24|dw|npr|cnbc|marketwatch|euronews|sky news|cbc|"
    r"abc news|nhk|scmp|straits times|anadolu|reuters|ap news)\s*$",
    re.I)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?")


def clean_title(title):
    t = _SUFFIX_RE.sub("", title or "")
    return re.sub(r"\s+", " ", t).strip()


def tokenize(title):
    """-> (content_token_set, number_set) with synonyms folded."""
    raw = _TOKEN_RE.findall(clean_title(title).lower())
    toks, nums = set(), set()
    for tok in raw:
        if tok.replace(".", "").isdigit():
            nums.add(tok.rstrip("0").rstrip(".") if "." in tok else tok)
            toks.add(tok)
            continue
        canon = C.SYNONYMS.get(tok, tok)
        if canon in C.STOPWORDS or tok in C.STOPWORDS:
            continue
        if len(canon) < 3 and canon not in ("oil", "war", "un", "eu"):
            continue
        toks.add(canon)
    return toks, nums


def has_severity(title):
    low = (title or "").lower()
    return any(w in low for w in C.SEVERITY_WORDS)


def category_of(titles):
    joined = " ".join(titles).lower()
    for label, words in C.CATEGORIES:
        if any(w in joined for w in words):
            return label
    return "📌 其他突发"


def is_routine(titles):
    joined = " ".join(titles).lower()
    return any(p in joined for p in C.ROUTINE_PATTERNS)


def match_score(item_toks, item_nums, cluster_toks, cluster_nums):
    """Return (matched: bool, shared: set)."""
    shared = item_toks & cluster_toks
    shared_nums = item_nums & cluster_nums
    if not shared:
        return False, shared
    containment = len(shared) / max(1, len(item_toks))
    union = item_toks | cluster_toks
    jaccard = len(shared) / max(1, len(union))
    if len(cluster_toks) > 120:
        # Anti-snowball guard (2026-12-03): an oversized cluster token
        # set matches almost anything by chance, so demand a much
        # stronger overlap before letting it grow further.
        if len(shared) >= 4 and containment >= 0.45:
            return True, shared
        return False, shared
    if shared_nums and len(shared) >= 2:
        return True, shared
    if len(shared) >= 3 and containment >= 0.30:
        return True, shared
    if len(shared) >= 4 and jaccard >= 0.15:
        return True, shared
    return False, shared
