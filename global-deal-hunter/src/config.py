"""Wool Monitor (羊毛监控) - configuration.

Scope (Anthony, 2026-11-19; narrowed 2026-11-20): exactly TWO
categories - CRYPTO and VPS (digital software / SOFT was cut on
2026-11-20) - and a hard completeness rule: if it is a deal in
one of the two, it gets pushed. No score floors, no caps.

Sources were expanded the same day until no more could be added:
83 candidates were live-probed from this VM (tools/probe_sources.py
+ probe2.py); every source below fetched and parsed successfully.
Two kinds of feeds:

- Dedicated feeds (default category = one of the three): the
  source publishes only that kind of deal.
- STRICT feeds (default category = None): general deal sources
  admitted only under title-keyword gating - an item is kept ONLY
  when its TITLE hits a CRYPTO/VPS keyword, so general retail
  can never leak in.

Rejected candidates are listed at the bottom with reasons so
nobody re-adds them blindly. Stdlib only.
"""
POLL_SECONDS = 2 * 3600          # timer cadence
ITEM_MAX_AGE_H = 168             # 7 days: a deal missed by a dead
                                 # round is still caught on recovery
PRUNE_DAYS = 30                  # drop DB rows older than this
PUSH_CHUNK_CHARS = 3500          # Telegram cap is 4000; chunk under it
VALUE_CAP_USD = 2000             # value estimates are capped, always
SWEEP_MAX_AGE_DAYS = 7           # unpushed rows older than this expire
SEED_PUSH_MAX_AGE_H = 48         # a newly added source pushes its
                                 # still-fresh seed items once

# Rate-limit backoff: a 429/503's Retry-After is honoured up to a
# 6h cap; a source failing 3 rounds in a row pauses 2.5h.
RATE_LIMIT_DEFAULT_PAUSE = 600
RATE_LIMIT_MAX_PAUSE = 6 * 3600
FAIL_PAUSE_AFTER = 3
FAIL_PAUSE_SECONDS = 9000

# ---- the two scopes (the whole spec) ----
CATEGORIES = {
    "CRYPTO": "🪙 Crypto羊毛",
    "VPS":    "🖥️ VPS云服务",
}

# (feed_id, source_name, region, url, tier, default_category)
# default_category None = STRICT (title-keyword gate, see header)
FEEDS = [
    # ---- CRYPTO dedicated ----
    ("airdropsio",   "Airdrops.io",   "全球", "https://airdrops.io/feed/",                        1, "CRYPTO"),
    ("airdropalert", "Airdrop Alert", "全球", "https://airdropalert.com/feed/",                   1, "CRYPTO"),
    ("freecoins24",  "FreeCoins24",   "全球", "https://freecoins24.io/feed/",                     1, "CRYPTO"),
    # ---- VPS dedicated ----
    ("lowendbox",    "LowEndBox",     "全球", "https://lowendbox.com/feed",                       1, "VPS"),
    ("let_offers",   "LowEndTalk",    "全球", "https://lowendtalk.com/categories/offers/feed.rss", 1, "VPS"),
    ("let_shared",   "LowEndTalk 共享主机", "全球", "https://lowendtalk.com/categories/shared-hosting-offers/feed.rss", 1, "VPS"),
    ("les_offers",   "LowEndSpirit",  "全球", "https://lowendspirit.com/categories/offers/feed.rss", 1, "VPS"),
    ("vpsgo",        "VPSGO",         "CN",  "https://www.vpsgo.com/feed",                        1, "VPS"),
    ("hostingdiscussion", "HostingDiscussion", "全球", "https://www.hostingdiscussion.com/external.php?type=RSS2", 1, "VPS"),
    # ---- SOFT dedicated: REMOVED 2026-11-20 (category cut) ----
    # appinn / ghxi / iplaysoft / dayanzai / ghpym / stacksocial /
    # gotd / game_gotd / sharewareonsale / humble_blog - gone with
    # the category. Do not re-add without Anthony's order.
    # ---- STRICT general sources (title-keyword gate only) ----
    ("dealnews",     "DealNews",      "US",  "https://dealnews.com/c39/Editors-Choice/?rss=1",     1, None),
    ("dansdeals",    "DansDeals",     "US",  "https://www.dansdeals.com/feed/",                    1, None),
    ("nodeseek",     "NodeSeek",      "CN",  "https://rss.nodeseek.com/",                          1, None),
    ("v2ex_promo",   "V2EX 推广",     "CN",  "https://www.v2ex.com/feed/promotions.xml",           1, None),
    ("ozbargain",    "OzBargain",     "AU",  "https://www.ozbargain.com.au/deals/feed",            1, None),
    ("hotukdeals",   "HotUKDeals",    "UK",  "https://www.hotukdeals.com/rss",                     1, None),
    ("slickdeals",   "Slickdeals",    "US",  "https://slickdeals.net/newsearch.php?mode=frontpage&searchin=first&search=&contenttype=deals&rss=1", 1, None),
    ("xda",          "XDA",           "全球", "https://www.xda-developers.com/feed/",              1, None),
    ("to5google",    "9to5Google Deals", "全球", "https://9to5google.com/deals/feed/",            1, None),
]

# Structured JSON sources: (id, name, region, url, tier, category).
# The only JSON source was Epic free games (SOFT) - removed with
# the category on 2026-11-20.
JSON_SOURCES = []

# Web listing pages (HTML cards, no usable RSS): the airdrop
# aggregators' live inventory. Items have no publish date; link
# dedupe decides what is new.
WEB_SOURCES = [
    ("airdropsio_list",   "Airdrops.io 列表",   "全球", "https://airdrops.io/",            1, "CRYPTO"),
    ("airdropalert_list", "Airdrop Alert 列表", "全球", "https://airdropalert.com/farm",   1, "CRYPTO"),
]

# Keyword rules (all lowercase). Dedicated feeds: checked against
# title + description + feed categories, first match wins, feed
# default applies when nothing matches. STRICT feeds: checked
# against the TITLE ONLY (descriptions mention everything - a
# blog's desc hit 198/200 items in probing) and no match = drop.
KEYWORDS = [
    ("CRYPTO", ["airdrop", "空投", "testnet", "测试网", "binance",
                "coinbase", "bybit", "okx", "bitget", "kucoin",
                "kraken", "bitmart", "gate.io", "crypto", "bitcoin",
                "ethereum", "solana", "usdt", "web3", "积分活动",
                "free token", "token drop"]),
    ("VPS", ["vps", "dedicated server", "服务器", "云主机", "云服务器",
             "hosting", "hetzner", "digitalocean", "vultr", "linode",
             "contabo", "oracle cloud", "google cloud", "aws ",
             "azure", "cloud credit", "云服务", "域名优惠",
             "domain deal", " droplet", "lightsail", "racknerd",
             "buyvm", "seedbox", "独立服务器"]),
]

# "kraken" is a crypto exchange AND an NZXT cooler line; cooler
# posts carry hardware words and are not crypto deals.
KRAKEN_HW_WORDS = ("nzxt", "aio", "cooler", "kühler", "wasserkühl",
                   "radiator", "liquid cooling")

# Per-feed title requirements (a feed whose stream mixes in
# non-deal content keeps only deal-shaped titles).
TITLE_REQUIRED = {
    # Airdrop Alert's feed mixes in crypto news.
    "airdropalert": ["airdrop", "空投", "claim", "testnet",
                     "whitelist", "giveaway"],
    # FreeCoins24 mixes airdrops with market news / hack stories.
    "freecoins24": ["airdrop", "空投", "claim", "giveaway",
                    "free token", "token drop"],
    # NodeSeek is a general tech-community firehose; only posts
    # whose title smells like a deal are kept (on top of STRICT).
    "nodeseek": ["免费", "优惠", "折扣", "促销", "活动", "赠送", "白嫖",
                 "上车", "好价", "特价", "降价", "free", "deal",
                 "% off", "off ", "coupon", "promo"],
}

# The ONLY content that never pushes: it is not a deal at all
# (checker tools, reviews, tutorials-in-name, news recaps).
# Deliberately minimal under the completeness rule - giveaways
# and how-to-claim posts ARE wool on dedicated sources and push.
BLOCKED_WORDS = ["checker", "review:", "评测", "教程", "recap"]

# Buy/sell/second-hand/lottery/question posts are not deals.
NEGATIVE_WORDS = ["求购", "收购", "出售", "出闲置", "二手", "转让",
                  "抽奖", "提问", "请问", "求助", "求推荐", "咨询",
                  "讨论", "拼单", "want to buy", "want to sell",
                  "wtb", "wts", "for sale used", "used for sale",
                  "raffle", "[question]", "question:"]

FREE_WORDS = ["free", "免费", "kostenlos", "gratis", "gratuit",
              "白嫖", "0元", "freebie", "complimentary", "no cost",
              "for free", "on the house", "赠送", "airdrop", "空投"]

# An item's link must live on its own source's domain.
ALLOWED_DOMAINS = {
    "airdropsio": ["airdrops.io"], "airdropalert": ["airdropalert.com"],
    "airdropsio_list": ["airdrops.io"],
    "airdropalert_list": ["airdropalert.com"],
    "freecoins24": ["freecoins24.io"],
    "lowendbox": ["lowendbox.com"], "let_offers": ["lowendtalk.com"],
    "let_shared": ["lowendtalk.com"], "les_offers": ["lowendspirit.com"],
    "vpsgo": ["vpsgo.com"], "hostingdiscussion": ["hostingdiscussion.com"],
    "dealnews": ["dealnews.com"], "dansdeals": ["dansdeals.com"],
    "nodeseek": ["nodeseek.com"], "v2ex_promo": ["v2ex.com"],
    "ozbargain": ["ozbargain.com.au"], "hotukdeals": ["hotukdeals.com"],
    "slickdeals": ["slickdeals.net"], "xda": ["xda-developers.com"],
    "to5google": ["9to5google.com"],
}

TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "ref", "ref_", "spm",
                   "source", "via", "share", "from", "referer"}

# Translation is a HARD push gate (Anthony, 2026-11-20): every
# push brief must contain Chinese. There is no skip list anymore -
# proper-noun titles get a composed Chinese brief ("<name> 空投
# 项目"), and descriptive titles that fail translation are HELD
# (left pending, retried next round) instead of pushed in English.
# See monitor.ensure_translations / push_batch.

# Rough FX to USD for value estimation (order-of-magnitude only).
FX = {"$": 1.0, "€": 1.08, "£": 1.27, "¥": 0.14, "A$": 0.65,
      "AU$": 0.65, "C$": 0.73, "CA$": 0.73, "US$": 1.0, "USD": 1.0,
      "EUR": 1.08, "GBP": 1.27}

# ---- probed 2026-11-19 and REJECTED (do not re-add blindly) ----
# CRYPTO: icodrops / icoholder / airdropbuzz / bybit blog (feed URL
# returns HTML or dead), cryptototem + earndrop (connection closed /
# SSL timeout), airdroplist (0 items), airdropsmob (newest item
# ~697 days old, dead), coinairdrops (~104 days stale - every item
# dies on the age filter), galxe blog (dead since 2023), kraken blog
# (exchange listing/trading news, not deals), coinbase blog (403).
# VPS: webhostingtalk (403), hostloc (returns HTML), zhujiceping
# (connection closed; review-heavy anyway), racknerd blog (tutorials,
# its deals live on LowEndBox), contabo blog (tutorials - desc
# keyword hits 198/200, ungateable), digitalocean blog (0 items),
# lowendspirit main discussions feed (malformed XML; its offers
# category feed works and is included), let dedicated-server slug
# (403, wrong slug).
# SOFT: bitsdujour (/feed is an HTML page, not RSS), ghacks (403 /
# empty), neowin (403), 423down + windowsdeal + techsupportalert +
# fanatical + tnw deals (HTML or malformed), androidauthority deals
# (malformed), appsliced (dead), gamingonlinux (malformed),
# reddit r/GameDeals + r/AppHookup (RSS returns 0 items from this
# VM), portablesoft (0 items), greenmangaming blog (game guides,
# not deals), appsumo / dealify / pitchground (404 / HTML, checked
# in the predecessor hunt).
# STRICT: mydealz + hip2save (fetch OK but ~0 three-category yield;
# mydealz is German retail whose titles our keywords cannot read),
# redflagdeals (malformed XML).
