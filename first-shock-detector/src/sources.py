"""Source fetchers. Stdlib only.

http_get_json carries the polymarket-monitor local patch pattern:
request gzip (the egress proxy intermittently truncates large
uncompressed responses) and retry failed/truncated reads up to 3x.
SEC EDGAR requests must declare a User-Agent (EDGAR fair-access rule).
"""
import gzip
import http.client
import json
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

UA = {"User-Agent": "Mozilla/5.0 first-shock-detector",
      "Accept-Encoding": "gzip"}
UA_EDGAR = {"User-Agent": "first-shock-detector research admin@example.com",
            "Accept-Encoding": "gzip", "Accept": "application/json"}

FED_CALENDAR_URL = "https://www.federalreserve.gov/json/calendar.json"
NASDAQ_ECON_URL = "https://api.nasdaq.com/api/calendar/economicevents?date={date}"
NASDAQ_EARN_URL = "https://api.nasdaq.com/api/calendar/earnings?date={date}"
FAIRECONOMY_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
EDGAR_SUBM_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
EDGAR_FTS_URL = ("https://efts.sec.gov/LATEST/search-index?"
                 "q=%22{query}%22&forms={forms}")
YAHOO_CHART_URL = ("https://query1.finance.yahoo.com/v8/finance/chart/"
                   "{symbol}?range={range}&interval={interval}")
BINANCE_KLINES_URL = ("https://data-api.binance.vision/api/v3/klines?"
                      "symbol={symbol}&interval={interval}&limit={limit}")
BINANCE_TICKER24_URL = ("https://data-api.binance.vision/api/v3/ticker/24hr?"
                        "symbol={symbol}")

RSS_FEEDS = [
    ("fed_rss", "https://www.federalreserve.gov/feeds/press_all.xml", UA),
    ("sec_press", "https://www.sec.gov/news/pressreleases.rss", UA_EDGAR),
    ("whitehouse", "https://www.whitehouse.gov/presidential-actions/feed/", UA),
    ("whitehouse", "https://www.whitehouse.gov/news/feed/", UA),
    ("cnbc", "https://www.cnbc.com/id/100003114/device/rss/rss.html", UA),
    ("marketwatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", UA),
    ("coindesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", UA),
]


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


def http_get_json(url, headers=None, timeout=25):
    raw = http_get(url, headers=headers, timeout=timeout)
    return json.loads(raw.decode("utf-8-sig"))


def fetch_rss(url, headers=None):
    """Return list of {title, link, guid, pub_ts} (pub_ts = epoch or None)."""
    raw = http_get(url, headers=headers)
    root = ET.fromstring(raw)
    items = []
    for item in root.iter("item"):
        def txt(tag):
            el = item.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        pub_ts = None
        pub = txt("pubDate")
        if pub:
            try:
                pub_ts = parsedate_to_datetime(pub).timestamp()
            except Exception:
                pub_ts = None
        items.append({"title": txt("title"), "link": txt("link"),
                      "guid": txt("guid") or txt("link"), "pub_ts": pub_ts})
    return items


def fetch_fed_calendar():
    return http_get_json(FED_CALENDAR_URL)


def fetch_nasdaq_econ(date_str):
    data = http_get_json(NASDAQ_ECON_URL.format(date=date_str))
    return (data.get("data") or {}).get("rows") or []


def fetch_nasdaq_earnings(date_str):
    data = http_get_json(NASDAQ_EARN_URL.format(date=date_str))
    return (data.get("data") or {}).get("rows") or []


def fetch_faireconomy():
    return http_get_json(FAIRECONOMY_URL)


def fetch_edgar_submissions(cik):
    return http_get_json(EDGAR_SUBM_URL.format(cik=cik), headers=UA_EDGAR,
                         timeout=30)


def fetch_edgar_fts(query, forms="8-K"):
    url = EDGAR_FTS_URL.format(query=query.replace(" ", "%20"), forms=forms)
    return http_get_json(url, headers=UA_EDGAR, timeout=30)


def fetch_yahoo_chart(symbol, range_="5d", interval="1d"):
    url = YAHOO_CHART_URL.format(symbol=symbol, range=range_, interval=interval)
    return http_get_json(url)


def fetch_binance_klines(symbol, interval="1h", limit=30):
    url = BINANCE_KLINES_URL.format(symbol=symbol, interval=interval,
                                    limit=limit)
    return http_get_json(url)


def fetch_binance_ticker24(symbol):
    return http_get_json(BINANCE_TICKER24_URL.format(symbol=symbol))
