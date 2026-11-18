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


def http_get(url, headers=None, timeout=25, retries=3):
    headers = dict(headers or UA)
    headers.setdefault("Accept-Encoding", "gzip")
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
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
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ",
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
