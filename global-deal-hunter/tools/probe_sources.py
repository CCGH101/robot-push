#!/usr/bin/env python3
"""Probe candidate RSS sources for the wool monitor expansion.

Uses the project's own http_get (HTTP/1.0 + curl fallback), parses
each candidate as RSS/Atom, and reports: item count, how many items
carry a keyword hit in one of the three categories (for STRICT
gating estimates), newest item age, and 2 sample titles.
Run: python3 tools/probe_sources.py [id ...]
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import sources
from src import config as C

# (id, url, intended: CRYPTO/VPS/SOFT/STRICT)
CANDIDATES = [
    # ---- CRYPTO dedicated ----
    ("icodrops", "https://icodrops.com/feed/", "CRYPTO"),
    ("cryptototem", "https://cryptototem.io/feed/", "CRYPTO"),
    ("icoholder", "https://icoholder.com/feed", "CRYPTO"),
    ("airdropsmob", "https://airdropsmob.com/feed/", "CRYPTO"),
    ("freecoins24", "https://freecoins24.io/feed/", "CRYPTO"),
    ("airdropbuzz", "https://airdropbuzz.com/feed/", "CRYPTO"),
    ("coinairdrops", "https://www.coinairdrops.com/feed/", "CRYPTO"),
    ("bybit_blog", "https://blog.bybit.com/feed/", "CRYPTO"),
    ("galxe_blog", "https://blog.galxe.com/feed/", "CRYPTO"),
    ("kraken_blog", "https://blog.kraken.com/feed", "STRICT"),
    ("coinbase_blog", "https://www.coinbase.com/blog/feed", "STRICT"),
    # ---- VPS dedicated ----
    ("lowendspirit", "https://lowendspirit.com/discussions/feed", "VPS"),
    ("les_offers", "https://lowendspirit.com/categories/offers/feed.rss", "VPS"),
    ("wht_vps", "https://www.webhostingtalk.com/external.php?type=RSS2&forumids=36", "VPS"),
    ("wht_dedi", "https://www.webhostingtalk.com/external.php?type=RSS2&forumids=45", "VPS"),
    ("hostloc_rss", "https://hostloc.com/forum.php?mod=rss", "STRICT"),
    ("vpsgo", "https://www.vpsgo.com/feed", "VPS"),
    ("zhujiceping", "https://www.zhujiceping.com/feed", "STRICT"),
    ("racknerd_blog", "https://blog.racknerd.com/feed/", "VPS"),
    ("let_shared", "https://lowendtalk.com/categories/shared-hosting-offers/feed.rss", "VPS"),
    ("contabo_blog", "https://contabo.com/blog/feed/", "STRICT"),
    ("do_blog", "https://www.digitalocean.com/blog/feed", "STRICT"),
    ("hostingdiscussion", "https://www.hostingdiscussion.com/external.php?type=RSS2", "VPS"),
    # ---- SOFT dedicated ----
    ("gotd", "https://www.giveawayoftheday.com/feed", "SOFT"),
    ("sharewareonsale", "https://sharewareonsale.com/feed", "SOFT"),
    ("bitsdujour", "https://www.bitsdujour.com/feed", "SOFT"),
    ("humble_blog", "https://blog.humblebundle.com/feed", "SOFT"),
    ("ghacks_deals", "https://www.ghacks.net/category/deals/feed", "SOFT"),
    ("ghacks_main", "https://www.ghacks.net/feed", "STRICT"),
    ("neowin_main", "https://www.neowin.net/feed", "STRICT"),
    ("dayanzai", "https://www.dayanzai.me/feed", "SOFT"),
    ("down423", "https://www.423down.com/feed", "SOFT"),
    ("windowsdeal", "https://www.windowsdeal.com/feed", "SOFT"),
    ("techsupportalert", "https://www.techsupportalert.com/feed", "SOFT"),
    ("gamingonlinux", "https://www.gamingonlinux.com/all_rss/", "STRICT"),
    ("androidauth_deals", "https://www.androidauthority.com/feed/deals/", "STRICT"),
    ("fanatical_blog", "https://www.fanatical.com/en/blog/feed", "SOFT"),
    ("appsliced", "https://appsliced.co/feed", "SOFT"),
    ("reddit_gamedeals", "https://www.reddit.com/r/GameDeals/.rss", "SOFT"),
    ("reddit_apphookup", "https://www.reddit.com/r/AppHookup/.rss", "SOFT"),
    ("tnw_deals", "https://thenextweb.com/feed/deals", "SOFT"),
    # ---- general deal sources under STRICT keyword gating ----
    ("dealnews", "https://dealnews.com/c39/Editors-Choice/?rss=1", "STRICT"),
    ("dansdeals", "https://www.dansdeals.com/feed/", "STRICT"),
    ("nodeseek", "https://rss.nodeseek.com/", "STRICT"),
    ("v2ex_promo", "https://www.v2ex.com/feed/promotions.xml", "STRICT"),
    ("ozbargain", "https://www.ozbargain.com.au/deals/feed", "STRICT"),
    ("hotukdeals", "https://www.hotukdeals.com/rss", "STRICT"),
    ("mydealz", "https://www.mydealz.de/rss", "STRICT"),
    ("hip2save", "https://hip2save.com/feed/", "STRICT"),
    ("redflagdeals", "https://www.redflagdeals.com/feed/", "STRICT"),
    ("slickdeals_fp", "https://slickdeals.net/newsearch.php?mode=frontpage&searchin=first&search=&contenttype=deals&rss=1", "STRICT"),
]


def kw_hits(items):
    hits = {"CRYPTO": 0, "VPS": 0, "SOFT": 0}
    for it in items:
        text = (it["title"] + " " + it.get("desc", "")).lower()
        for cat, kws in C.KEYWORDS:
            if any(kw in text for kw in kws):
                if not (cat == "CRYPTO" and "kraken" in text
                        and any(h in text for h in C.KRAKEN_HW_WORDS)):
                    hits[cat] += 1
                break
    return hits


def probe(cand):
    cid, url, intended = cand
    t0 = time.time()
    try:
        items = sources.fetch_feed(url)
        now = time.time()
        ages = [now - it["pub_ts"] for it in items if it.get("pub_ts")]
        newest_h = round(min(ages) / 3600, 1) if ages else None
        hits = kw_hits(items)
        samples = [it["title"][:60] for it in items[:2]]
        return (cid, intended, "OK", len(items), hits, newest_h,
                round(time.time() - t0, 1), samples)
    except Exception as exc:
        return (cid, intended, f"FAIL {type(exc).__name__}: {str(exc)[:80]}",
                0, {}, None, round(time.time() - t0, 1), [])


def main():
    only = sys.argv[1:]
    cands = [c for c in CANDIDATES if not only or c[0] in only]
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(probe, cands))
    for cid, intended, status, n, hits, newest_h, secs, samples in results:
        print(f"{cid:20s} want={intended:6s} {status}  items={n} "
              f"hits={hits} newest_h={newest_h} ({secs}s)")
        for s in samples:
            print(f"    · {s}")
    ok = [r for r in results if r[2] == "OK"]
    print(f"\n{len(ok)}/{len(results)} candidates fetchable")


if __name__ == "__main__":
    main()
