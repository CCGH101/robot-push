#!/usr/bin/env python3
"""Self-check for the first-shock detector.

Part 1: live connectivity probe of every connected source (recorded,
not asserted - a transient outage must not mask an engine verdict).
Part 2: replay assertions through src/scoring.py - the exact code the
live loop runs. All four required assertions must pass:
  A1 2022-10-13 CPI (super-hot core print)      -> effective >= 15
  A2 2023-12-12 CPI (exactly in line)           -> effective <  15
  A3 ordinary watchlist earnings beat (R6 type) -> effective <  12
  A4 Cointelegraph-style rumor (social, fake   -> effective <= 8
     ETF approval post)
Plus one bonus check:
  B1 NVDA 2023-05 guidance shock (+53%)         -> effective >= 15
Fixtures use the actual/consensus values recorded in the case library
(case_library_and_taxonomy.md) and pre-day VIX closes.
"""
import gzip
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import scoring  # noqa: E402

UA = {"User-Agent": "Mozilla/5.0 first-shock-detector selfcheck",
      "Accept-Encoding": "gzip"}
UA_EDGAR = {"User-Agent": "first-shock-detector research admin@example.com",
            "Accept-Encoding": "gzip", "Accept": "application/json"}

SOURCES = [
    ("fed_calendar.json", "https://www.federalreserve.gov/json/calendar.json", UA),
    ("fed_rss_all", "https://www.federalreserve.gov/feeds/press_all.xml", UA),
    ("fed_rss_monetary", "https://www.federalreserve.gov/feeds/press_monetary.xml", UA),
    ("nasdaq_econ", "https://api.nasdaq.com/api/calendar/economicevents?date=2026-11-25", UA),
    ("nasdaq_earnings", "https://api.nasdaq.com/api/calendar/earnings?date=2026-11-17", UA),
    ("faireconomy_week", "https://nfs.faireconomy.media/ff_calendar_thisweek.json", UA),
    ("cnbc_rss", "https://www.cnbc.com/id/100003114/device/rss/rss.html", UA),
    ("marketwatch_rss", "https://feeds.content.dowjones.io/public/rss/mw_topstories", UA),
    ("coindesk_rss", "https://www.coindesk.com/arc/outboundfeeds/rss/", UA),
    ("whitehouse_news_feed", "https://www.whitehouse.gov/news/feed/", UA),
    ("whitehouse_actions_feed", "https://www.whitehouse.gov/presidential-actions/feed/", UA),
    ("sec_press_rss", "https://www.sec.gov/news/pressreleases.rss", UA_EDGAR),
    ("edgar_submissions", "https://data.sec.gov/submissions/CIK0000320193.json", UA_EDGAR),
    ("edgar_fulltext", "https://efts.sec.gov/LATEST/search-index?q=%22bankruptcy%22&forms=8-K", UA_EDGAR),
    ("yahoo_vix_spx", "https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?range=5d&interval=1d", UA),
    ("binance_vision", "https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=3", UA),
]


def probe():
    print("== Part 1: source connectivity ==")
    results = {}
    for name, url, hdr in SOURCES:
        try:
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                results[name] = (r.status, len(raw))
                print(f"  {name}: HTTP {r.status} {len(raw)}B")
        except Exception as exc:
            results[name] = (None, 0)
            print(f"  {name}: FAIL {type(exc).__name__}: {str(exc)[:100]}")
    return results


def check(name, cond, detail):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}: {detail}")
    return bool(cond)


def replays():
    print("== Part 2: replay assertions ==")
    ok = True
    # A1: 2022-10-13 CPI - core m/m +0.6% vs +0.5% consensus, core y/y
    # hit a 40-year high against the 'peak inflation' narrative
    # (trend_flip=True per case library), pre-day VIX close 33.55.
    r = scoring.score_scheduled("cpi_core_mm", actual=0.6, consensus=0.5,
                                previous=0.6, prev2=0.6, trend_flip=True,
                                vix=33.55)
    ok &= check("A1 CPI 2022-10-13 hot print >= 15", r["effective"] >= 15,
                f"effective={r['effective']} dims={r['dims']} z={r['z']}")
    # A2: 2023-12-12 CPI - core m/m +0.3% exactly in line, VIX 12.37.
    r = scoring.score_scheduled("cpi_core_mm", actual=0.3, consensus=0.3,
                                previous=0.3, prev2=0.2, vix=12.37)
    ok &= check("A2 CPI 2023-12-12 in-line < 15", r["effective"] < 15,
                f"effective={r['effective']} dims={r['dims']} z={r['z']}")
    # A3: ordinary earnings beat, +5.2% EPS surprise, no guidance shock
    # (full-run archetype R6: ordinary beats must not even reach watch).
    r = scoring.score_earnings("NVDA", eps_actual=1.21, eps_forecast=1.15,
                               surprise_pct=5.22, vix=15.0)
    ok &= check("A3 ordinary earnings beat < 12", r["effective"] < 12,
                f"effective={r['effective']} dims={r['dims']}")
    # A4: Cointelegraph-style rumor - fake spot-ETF approval carried by
    # a social post, unconfirmed (pilot case #30, scored 7.0 there).
    r = scoring.score_headline(
        "SEC approves BlackRock spot Bitcoin ETF, according to a post on X (unconfirmed)",
        source_id="social", vix=33.0)
    ok &= check("A4 rumor template <= 8", r is not None and r["effective"] <= 8,
                f"effective={r and r['effective']} dims={r and r['dims']} "
                f"rumor_capped={r and r['rumor_capped']}")
    # B1 (bonus): NVDA 2023-05-24 - guidance $11.0B vs $7.15B consensus
    # (+53%), pre-day VIX 20.03.
    r = scoring.score_earnings("NVDA", eps_actual=1.09, eps_forecast=0.92,
                               surprise_pct=18.5, guidance_dev_pct=53.0,
                               vix=20.03)
    ok &= check("B1 NVDA 2023-05 guidance shock >= 15", r["effective"] >= 15,
                f"effective={r['effective']} dims={r['dims']}")
    return ok


if __name__ == "__main__":
    probe()
    passed = replays()
    print("SELFCHECK:", "ALL ASSERTIONS PASS" if passed else "ASSERTIONS FAILED")
    sys.exit(0 if passed else 1)
