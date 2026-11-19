"""Feed fetching. Stdlib only.

http_get carries the house patch pattern (gzip + 3 retries) used by
polymarket-monitor / first-shock-detector / breaking-alert: the egress
proxy intermittently truncates large uncompressed responses.

The parser is namespace-tolerant: it matches elements by local name,
so RSS 2.0 (<item>) and Atom (<entry>) both parse. On top of the
breaking-alert fields it also extracts a plain-text description
(HTML stripped, whitespace collapsed, truncated), the item's
<category> labels, and OzBargain's ozb:meta expiry attribute when a
feed provides one.
"""
import gzip
import html as html_mod
import http.client
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

UA = {"User-Agent": "Mozilla/5.0 global-deal-hunter",
      "Accept-Encoding": "gzip"}

DESC_MAX = 500
INLINE_WAIT_MAX = 20   # Retry-After <= this is waited out on the spot


class RateLimitedError(Exception):
    """Upstream answered 429/503. retry_after is the server's own
    Retry-After hint in seconds (None when it sent none)."""

    def __init__(self, retry_after=None):
        super().__init__(f"rate limited (retry_after={retry_after})")
        self.retry_after = retry_after


def parse_retry_after(value, now=None):
    """Retry-After header -> seconds. Accepts delta-seconds or an
    HTTP-date; None when unparseable."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        dt = parsedate_to_datetime(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int(dt.timestamp() - (now or time.time())))
    except Exception:
        return None


def http_get(url, headers=None, timeout=25, retries=3):
    headers = dict(headers or UA)
    headers.setdefault("Accept-Encoding", "gzip")
    last_exc = None
    waited = False
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503):
                ra = parse_retry_after(
                    exc.headers.get("Retry-After") if exc.headers
                    else None)
                if ra is not None and ra <= INLINE_WAIT_MAX \
                        and not waited:
                    waited = True
                    time.sleep(ra)
                    continue
                raise RateLimitedError(ra)
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * attempt)
        except (http.client.IncompleteRead, urllib.error.URLError,
                OSError, ValueError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * attempt)
    raise last_exc


def _local(tag):
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(el, names):
    for child in el:
        if _local(child.tag) in names and child.text:
            return child.text.strip()
    return ""


def _all_child_texts(el, name):
    out = []
    for child in el:
        if _local(child.tag) == name and child.text:
            t = child.text.strip()
            if t:
                out.append(t)
    return out


def strip_html(text):
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_mod.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_ts(text):
    if not text:
        return None
    try:
        return parsedate_to_datetime(text).timestamp()
    except Exception:
        pass
    text = text.strip()
    if text.endswith("Z"):  # ISO Zulu, e.g. Epic's 2026-11-12T16:00:00.000Z
        text = text[:-1] + "+0000"
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(text.strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            continue
    return None


def fetch_feed(url, headers=None):
    """Return list of {title, link, guid, pub_ts, desc, cats, expiry_ts}."""
    raw = http_get(url, headers=headers)
    root = ET.fromstring(raw)
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = _child_text(el, ("title",))
        link = _child_text(el, ("link",))
        if not link:  # Atom: <link href="...">
            for child in el:
                if _local(child.tag) == "link" and child.get("href"):
                    link = child.get("href")
                    break
        guid = _child_text(el, ("guid", "id")) or link
        pub = _child_text(el, ("pubdate", "published", "updated",
                               "date"))
        desc = strip_html(_child_text(
            el, ("description", "summary", "encoded")))[:DESC_MAX]
        cats = _all_child_texts(el, "category")
        expiry_ts = None
        for child in el:  # OzBargain ozb:meta expiry="...T...+11:00"
            if _local(child.tag) == "meta" and child.get("expiry"):
                expiry_ts = _parse_ts(child.get("expiry"))
                break
        if title and link:
            items.append({"title": title, "link": link, "guid": guid,
                          "pub_ts": _parse_ts(pub), "desc": desc,
                          "cats": cats, "expiry_ts": expiry_ts})
    return items


def fetch_epic(url):
    """Epic free-games promotions JSON -> the same item dict shape as
    fetch_feed. Only promotions whose discount is 100% and whose
    window is open RIGHT NOW are returned (PerkRadar's rule); the
    promotion end becomes expiry_ts, the start becomes pub_ts."""
    import json as _json
    raw = http_get(url, headers={"User-Agent": UA["User-Agent"],
                                 "Accept": "application/json",
                                 "Accept-Encoding": "gzip"})
    data = _json.loads(raw)
    elements = data["data"]["Catalog"]["searchStore"]["elements"]
    now = time.time()
    items = []
    for e in elements:
        active = None
        groups = (e.get("promotions") or {}).get("promotionalOffers") \
            or []
        for group in groups:
            for o in group.get("promotionalOffers", []):
                if o.get("discountSetting", {}) \
                        .get("discountPercentage") != 0:
                    continue
                start = _parse_ts(o.get("startDate"))
                end = _parse_ts(o.get("endDate"))
                if start and end and start <= now <= end:
                    active = (start, end)
        if not active:
            continue
        slug = None
        for m in (e.get("catalogNs") or {}).get("mappings") or []:
            if m.get("pageSlug"):
                slug = m["pageSlug"]
                break
        link = (f"https://store.epicgames.com/en-US/p/{slug}" if slug
                else "https://store.epicgames.com/en-US/free-games")
        price = (e.get("price") or {}).get("totalPrice") or {}
        orig = price.get("originalPrice") or 0
        desc = strip_html(e.get("description") or "")
        if orig:
            desc = (f"Epic 限时免费领取，原价 ${orig / 100:.2f}。"
                    + desc)[:DESC_MAX]
        items.append({"title": e.get("title") or "", "link": link,
                      "guid": "epic-" + (e.get("id") or slug or ""),
                      "pub_ts": active[0], "desc": desc,
                      "cats": ["Games", "Epic Free"],
                      "expiry_ts": active[1]})
    return items


def parse_openrouter_free(data):
    """OpenRouter /api/v1/models payload -> items for models that
    are free to call (prompt and completion price both '0').
    pub_ts is None on purpose: most free models were created more
    than ITEM_MAX_AGE_H ago, so a real timestamp would filter the
    whole seed stock out. Like the web listings, first sight of a
    model id (link dedupe) is the newness signal - a model that
    turns free later also appears then, since paid models are
    never stored."""
    items = []
    models = [m for m in data.get("data", [])
              if (m.get("pricing") or {}).get("prompt") == "0"
              and (m.get("pricing") or {}).get("completion") == "0"]
    models.sort(key=lambda m: -(m.get("created") or 0))
    for m in models[:40]:
        mid = m.get("id") or ""
        name = (m.get("name") or mid).strip()
        if not mid or not name:
            continue
        ctx = m.get("context_length") or 0
        desc = (f"OpenRouter free LLM (zero-cost API): {mid}"
                + (f", context {ctx // 1000}K tokens" if ctx else ""))
        items.append({"title": name, "link":
                      f"https://openrouter.ai/{mid}",
                      "guid": "openrouter-" + mid,
                      "pub_ts": None,
                      "desc": desc[:DESC_MAX], "cats": [],
                      "expiry_ts": None})
    return items


def fetch_openrouter_free(url):
    import json as _json
    raw = http_get(url, headers={"User-Agent": UA["User-Agent"],
                                 "Accept": "application/json",
                                 "Accept-Encoding": "gzip"})
    return parse_openrouter_free(_json.loads(raw))


_JSON_PARSERS = {
    "epic": fetch_epic,
    "openrouter": fetch_openrouter_free,
}


def fetch_json_source(feed_id, url):
    return _JSON_PARSERS[feed_id](url)


# ------------------------------------------------------- web listings
# Airdrop aggregators keep their real inventory in HTML listing
# pages, not RSS (their feeds are evergreen guides). Two parsers,
# both against markup verified live on 2026-11-19. Items carry
# pub_ts=None: the listing itself is the freshness signal and the
# link-based dedupe decides what is new.

def parse_airdrops_io(html_text):
    """airdrops.io homepage cards: <article class='... project ...'>
    with an h3 project name, an Ongoing status pill and an
    'Actions:' line describing how to farm it."""
    items = []
    seen = set()
    blocks = re.findall(
        r'<article[^>]*class="[^"]*\bproject\b[^"]*"[^>]*>(.*?)</article>',
        html_text, re.S)
    for block in blocks:
        status = re.search(
            r'status-indicator[^"]*">\s*(?:<span[^>]*></span>)?\s*([^<]+)',
            block)
        if status and "ongoing" not in status.group(1).lower():
            continue
        m = re.search(
            r'<a href="?([^\s">]+)"?>\s*<h3[^>]*>([^<]+)</h3>', block)
        if m:
            link, title = m.group(1), m.group(2)
        else:
            m2 = re.search(r'card-link-overlay" href="([^"]+)"', block)
            t2 = re.search(r'<h3[^>]*>([^<]+)</h3>', block)
            if not (m2 and t2):
                continue
            link, title = m2.group(1), t2.group(1)
        title = html_mod.unescape(title).strip()
        if not title or not link.startswith("https://airdrops.io/") \
                or link in seen:
            continue
        seen.add(link)
        act = re.search(r"Actions:\s*<span>([^<]+)</span>", block)
        desc = "Crypto airdrop (ongoing) on Airdrops.io"
        if act:
            desc += f": {html_mod.unescape(act.group(1)).strip()}"
        items.append({"title": title, "link": link, "guid": link,
                      "pub_ts": None, "desc": desc[:DESC_MAX],
                      "cats": [], "expiry_ts": None})
    return items


def parse_airdropalert_list(html_text):
    """airdropalert.com/farm cards: a data-href to the /airdrops/
    detail page, an h4.title project name and footer amount lines
    ('Earn $BTC', 'free Bonus Miner', ...)."""
    items = []
    seen = set()
    for m in re.finditer(
            r'data-href="(https://airdropalert\.com/airdrops/[^"]+)"',
            html_text):
        link = m.group(1)
        if link in seen:
            continue
        seen.add(link)
        block = html_text[m.start():m.start() + 6000]
        t = re.search(r'<h4 class="title">\s*([^<]+)', block)
        if not t:
            continue
        title = html_mod.unescape(t.group(1)).strip()
        if not title:
            continue
        amounts = [html_mod.unescape(a).strip() for a in re.findall(
            r'<div class="amount">\s*([^<]+)', block)][:2]
        desc = "Crypto airdrop on Airdrop Alert"
        if amounts:
            desc += ": " + "; ".join(amounts)
        items.append({"title": title, "link": link, "guid": link,
                      "pub_ts": None, "desc": desc[:DESC_MAX],
                      "cats": [], "expiry_ts": None})
    return items


_WEB_PARSERS = {
    "airdropsio_list": parse_airdrops_io,
    "airdropalert_list": parse_airdropalert_list,
}


def fetch_web_source(feed_id, url):
    raw = http_get(url, headers={"User-Agent": UA["User-Agent"],
                                 "Accept": "text/html",
                                 "Accept-Encoding": "gzip"})
    text = raw.decode("utf-8", errors="ignore")
    return _WEB_PARSERS[feed_id](text)[:40]
