#!/usr/bin/env python3
"""Probe round 2: retest round-1 failures (after the regex parser
fallback landed, low concurrency to avoid proxy contention) plus
a second wave of new candidates."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probe_sources as P
from concurrent.futures import ThreadPoolExecutor

ROUND2 = [
    # ---- retest round-1 failures ----
    ("icodrops", "https://icodrops.com/feed/", "CRYPTO"),
    ("cryptototem", "https://cryptototem.io/feed/", "CRYPTO"),
    ("icoholder", "https://icoholder.com/feed", "CRYPTO"),
    ("airdropbuzz", "https://airdropbuzz.com/feed/", "CRYPTO"),
    ("bybit_blog", "https://blog.bybit.com/feed/", "CRYPTO"),
    ("lowendspirit", "https://lowendspirit.com/discussions/feed", "VPS"),
    ("wht_vps", "https://www.webhostingtalk.com/external.php?type=RSS2&forumids=36", "VPS"),
    ("hostloc_rss", "https://hostloc.com/forum.php?mod=rss", "STRICT"),
    ("bitsdujour", "https://www.bitsdujour.com/feed", "SOFT"),
    ("ghacks_deals", "https://www.ghacks.net/category/deals/feed", "SOFT"),
    ("dayanzai", "https://www.dayanzai.me/feed", "SOFT"),
    ("down423", "https://www.423down.com/feed", "SOFT"),
    ("windowsdeal", "https://www.windowsdeal.com/feed", "SOFT"),
    ("techsupportalert", "https://www.techsupportalert.com/feed", "SOFT"),
    ("gamingonlinux", "https://www.gamingonlinux.com/all_rss/", "STRICT"),
    ("androidauth_deals", "https://www.androidauthority.com/feed/deals/", "STRICT"),
    ("fanatical_blog", "https://www.fanatical.com/en/blog/feed", "SOFT"),
    ("appsliced", "https://appsliced.co/feed", "SOFT"),
    ("tnw_deals", "https://thenextweb.com/feed/deals", "SOFT"),
    ("nodeseek", "https://rss.nodeseek.com/", "STRICT"),
    ("redflagdeals", "https://www.redflagdeals.com/feed/", "STRICT"),
    ("zhujiceping", "https://www.zhujiceping.com/feed", "STRICT"),
    # ---- new candidates ----
    ("earndrop", "https://earndrop.io/feed/", "CRYPTO"),
    ("airdroplist", "https://airdroplist.co/feed/", "CRYPTO"),
    ("let_dedi", "https://lowendtalk.com/categories/dedicated-server-offers/feed.rss", "VPS"),
    ("game_gotd", "https://game.giveawayoftheday.com/feed", "SOFT"),
    ("ghpym", "https://www.ghpym.com/feed", "SOFT"),
    ("portablesoft", "https://www.portablesoft.org/feed", "SOFT"),
    ("androidpolice_deals", "https://www.androidpolice.com/deals/feed/", "STRICT"),
    ("to5google_deals", "https://9to5google.com/deals/feed/", "STRICT"),
    ("xda_main", "https://www.xda-developers.com/feed/", "STRICT"),
    ("gmg_blog", "https://www.greenmangaming.com/blog/feed/", "SOFT"),
]

only = sys.argv[1:]
cands = [c for c in ROUND2 if not only or c[0] in only]
with ThreadPoolExecutor(max_workers=3) as ex:
    results = list(ex.map(P.probe, cands))
for cid, intended, status, n, hits, newest_h, secs, samples in results:
    print(f"{cid:20s} want={intended:6s} {status}  items={n} "
          f"hits={hits} newest_h={newest_h} ({secs}s)")
    for s in samples:
        print(f"    · {s}")
ok = [r for r in results if r[2] == "OK"]
print(f"\n{len(ok)}/{len(results)} fetchable")
