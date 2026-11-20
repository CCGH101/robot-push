"""Feed fetching. Stdlib only (curl fallback when available).

http_get carries the fleet house patch (gzip + retries) plus two
fixes proven live on 2026-11-19 against this VM's egress proxy,
which truncates HTTP/1.1 responses from several deal-site CDNs
mid-body (IncompleteRead at ~12-19 KB, every time, while other
feeds pass): connections are made as HTTP/1.0, and if urllib
still fails, curl (which handles the proxy correctly) is tried
as a fallback. The RSS parser is namespace-tolerant: it matches
elements by local name, so RSS 2.0 (<item>) and Atom (<entry>)
both parse.
"""
import gzip
import html as html_mod
import http.client
import re
import shutil
import subprocess
import time
import zlib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

# HTTP/1.0 for every connection from this process: the egress
# proxy truncates HTTP/1.1 responses from several CDNs (see above).
http.client.HTTPConnection._http_vsn = 10
http.client.HTTPConnection._http_vsn_str = "HTTP/1.0"
http.client.HTTPSConnection._http_vsn = 10
http.client.HTTPSConnection._http_vsn_str = "HTTP/1.0"

UA = {"User-Agent": "Mozilla/5.0 wool-monitor",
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
                if not raw.strip():
                    # An HTTP/1.0 close-delimited empty body is a
                    # silent truncation, not a real response - none
                    # of our sources ever legitimately return empty.
                    raise urllib.error.URLError("empty body")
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
                OSError, ValueError, EOFError, zlib.error) as exc:
            # EOFError / zlib.error: an HTTP/1.0 close-delimited body
            # truncated by the proxy reads "successfully" but the
            # gzip stream is incomplete - a retryable failure, and
            # exactly what the curl fallback below exists for.
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * attempt)
    # curl fallback: it gets through the egress proxy on feeds
    # urllib cannot (verified live 2026-11-19: airdrops.io feed
    # truncated by urllib at ~19 KB, curl fetched all 136 KB).
    if shutil.which("curl"):
        try:
            out = subprocess.run(
                ["curl", "-sL", "--compressed", "--max-time", "30",
                 "-A", headers.get("User-Agent", UA["User-Agent"]),
                 url], capture_output=True, timeout=40)
            if out.returncode == 0 and out.stdout:
                return out.stdout
        except Exception:
            pass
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


def _regex_feed_fallback(raw):
    """Salvage items from malformed RSS/Atom via regex when the
    strict XML parser rejects the document (unescaped & in titles,
    stray declarations - common on real WordPress/forum feeds,
    found live on icodrops / ghacks / dayanzai / nodeseek etc.).
    Extracts complete <item>/<entry> blocks only."""
    text = raw.decode("utf-8", errors="ignore")
    items = []
    blocks = re.findall(r"<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>",
                        text, re.S | re.I)
    for block in blocks:
        def grab(tag):
            m = re.search(rf"<{tag}\b[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>",
                          block, re.S | re.I)
            return html_mod.unescape(m.group(1).strip()) if m else ""
        title = grab("title")
        link = grab("link")
        if not link:
            m = re.search(r'<link\b[^>]*href="([^"]+)"', block, re.I)
            link = m.group(1) if m else ""
        if not title or not link:
            continue
        pub = grab("pubDate") or grab("published") or grab("updated")
        desc = strip_html(grab("description") or grab("summary"))
        cats = [html_mod.unescape(c) for c in
                re.findall(r"<category\b[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</category>",
                           block, re.S | re.I)]
        items.append({"title": title, "link": link,
                      "guid": grab("guid") or grab("id") or link,
                      "pub_ts": _parse_ts(pub), "desc": desc[:DESC_MAX],
                      "cats": cats, "expiry_ts": None})
    return items


def fetch_feed(url, headers=None):
    """Return list of {title, link, guid, pub_ts, desc, cats, expiry_ts}."""
    raw = http_get(url, headers=headers)
    try:
        root = ET.fromstring(raw.lstrip(b"\xef\xbb\xbf \t\r\n"))
    except ET.ParseError:
        items = _regex_feed_fallback(raw)
        if items:
            return items
        raise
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
        if title and link:
            items.append({"title": title, "link": link, "guid": guid,
                          "pub_ts": _parse_ts(pub), "desc": desc,
                          "cats": cats, "expiry_ts": None})
    return items


def fetch_epic(url):
    """Epic free-games promotions JSON -> the same item dict shape.
    Only promotions whose discount is 100% and whose window is
    open RIGHT NOW are returned; the promotion end becomes
    expiry_ts and the original price rides along as value_hint."""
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
                      "expiry_ts": active[1],
                      "value_hint": round(orig / 100.0, 2) if orig else 0})
    return items


_JSON_PARSERS = {"epic": fetch_epic}


def fetch_json_source(feed_id, url):
    return _JSON_PARSERS[feed_id](url)


# ------------------------------------------------------- web listings
# Airdrop aggregators keep their real inventory in HTML listing
# pages, not RSS. Items carry pub_ts=None: the listing itself is
# the freshness signal and link dedupe decides what is new.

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
    detail page, an h4.title project name and footer amount lines."""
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
