"""Feed fetching. Stdlib only.

http_get carries the house patch pattern (gzip + 3 retries) used by
polymarket-monitor / first-shock-detector: the egress proxy
intermittently truncates large uncompressed responses.

The parser is namespace-tolerant: it matches elements by local name,
so RSS 2.0 (<item>), Atom (<entry>) and RDF/RSS 1.0 (DW) all parse.
"""
import gzip
import http.client
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

UA = {"User-Agent": "Mozilla/5.0 breaking-alert",
      "Accept-Encoding": "gzip"}


def http_get(url, headers=None, timeout=20, retries=3):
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


def _parse_ts(text):
    if not text:
        return None
    try:
        return parsedate_to_datetime(text).timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ",
                "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text.strip(), fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            continue
    return None


def fetch_feed(url, headers=None):
    """Return list of {title, link, guid, pub_ts}."""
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
        if title:
            items.append({"title": title, "link": link, "guid": guid,
                          "pub_ts": _parse_ts(pub)})
    return items
