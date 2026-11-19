"""Global Deal Hunter - Telegram bot configuration.

Design (user request 2026-11-19): the deal-hunter also runs as a
Telegram bot in the same fleet as the other robot-push projects
(@nora492bot). This repo copy is CODE ONLY - no deal data, no
snapshots. Clone it, add a .env, run systemd/install.sh, and it works:
a systemd timer fires every 2 hours, each run polls the feeds below,
dedupes against a local SQLite DB, instantly pushes high-value finds,
and folds the rest into a daily 09:00 CST digest.

All feeds were live-verified from the deployment VM on 2026-11-19
(HTTP 200, parseable RSS/JSON, item counts noted). The CN software
blogs, V2EX and the Epic JSON source were added the same day after a
comparison with PerkRadar (luobinger/PerkRadar) - see the git history.
Sources that failed verification are listed at the bottom so nobody
re-adds them blindly.

The companion Muse Space dashboard (same name) keeps its own
AI-collected board; this bot is the independent, feed-based channel.
"""
POLL_SECONDS = 2 * 3600          # timer cadence (also the loop sleep)

# Rate-limit backoff (PerkRadar-style): a 429/503's Retry-After is
# honoured up to a 6h cap; without one the source pauses 10 min.
# A source failing 3 rounds in a row pauses 2.5h (skips >=1 round).
RATE_LIMIT_DEFAULT_PAUSE = 600
RATE_LIMIT_MAX_PAUSE = 6 * 3600
FAIL_PAUSE_AFTER = 3
FAIL_PAUSE_SECONDS = 9000
DIGEST_HOUR_CST = 9              # daily digest fires on first run >= 09:00
ITEM_MAX_AGE_H = 96              # ignore feed items published >96h ago
# (96h, not 48h: slow editorial blogs like iplaysoft post every
# 2-4 days - at 48h their newest post was already 55h old and the
# source starved. Bumped old forum threads are usually weeks old
# and still get filtered.)
PRUNE_DAYS = 30                  # drop DB rows older than this
MAX_INSTANT_PER_ROUND = 3        # cap high-value entries per instant push
DIGEST_TOP_N = 5                 # cap entries in the daily digest
DIGEST_OTHER_MAX = 0             # OTHER is out of the digest entirely
DIGEST_MIN_SCORE = 40            # digest floor (0-score junk got in before)
DIGEST_PER_FEED_MAX = 2          # no single source floods the digest
VALUE_CAP_USD = 2000             # value estimates are capped, always
# Plan A slimming (Anthony, 2026-11-19, "宁缺毋滥"): pushes were
# ~19/day of mostly general retail. Instant pushes now need hard
# numbers (see hunter.is_high_value), the digest is focus-only
# Top 5 with a score floor, and BLOCKED_WORDS keep giveaways /
# tutorials / reviews / news roundups out of BOTH push channels
# even when their numbers look big.
BLOCKED_WORDS = ["giveaway", "win a ", "win an ", "checker",
                 "how to", "how-to", "roundup", "recap", "review:",
                 "评测", "教程", "sale is now live", "deals at "]
# The project's actual scopes. OTHER (综合优惠) is a catch-all, not a
# scope: it never instant-pushes and is quota-capped in the digest.
# (Audit 2026-11-19: OTHER was 92% of stock and 90% of instant
# pushes - general retail firehoses + value>=100 regardless of
# category crowded out every focus category.)
FOCUS_CATEGORIES = ("AI", "CRYPTO", "CARD", "BANK", "VPS", "SOFT")

# (feed_id, source_name, region, url, tier, default_category)
# tier 1 = editorial / curated (deal editors pick the items)
# tier 2 = community (user-posted, noisier - score gets no tier bonus)
FEEDS = [
    ("dealnews",   "DealNews",        "US",  "https://dealnews.com/c39/Editors-Choice/?rss=1",        1, "OTHER"),
    ("dansdeals",  "DansDeals",       "US",  "https://www.dansdeals.com/feed/",                        1, "OTHER"),
    ("lowendbox",  "LowEndBox",       "全球", "https://lowendbox.com/feed",                             1, "VPS"),
    ("let_offers", "LowEndTalk",      "全球", "https://lowendtalk.com/categories/offers/feed.rss",      1, "VPS"),
    # Plan A cut (2026-11-19): the five pure-retail community
    # firehoses (OzBargain / HotUKDeals / mydealz / Hip2Save /
    # RedFlagDeals) are REMOVED - they were ~45% of inflow and
    # nearly all of the useless pushes (US/DE/AU retail the user
    # cannot realistically use). Do not re-add without asking.
    ("nodeseek",   "NodeSeek",        "CN",  "https://rss.nodeseek.com/",                              2, "OTHER"),
    ("v2ex",       "V2EX 推广",       "CN",  "https://www.v2ex.com/feed/promotions.xml",               2, "OTHER"),
    ("appinn",     "小众软件",         "CN",  "https://www.appinn.com/feed/",                           1, "SOFT"),
    ("ghxi",       "果核剥壳",         "CN",  "https://www.ghxi.com/feed",                              1, "SOFT"),
    ("iplaysoft",  "异次元软件",       "CN",  "https://www.iplaysoft.com/feed/",                        1, "SOFT"),
    # Focus-category supply added 2026-11-19 (the audit found BANK
    # stock = 2, CRYPTO = 1: the original 15 feeds are mostly
    # general retail). Each verified live the same day; classified
    # mixes noted in the README table.
    ("doctorofcredit", "Doctor of Credit", "US", "https://www.doctorofcredit.com/feed/",               1, "BANK"),
    ("hustlermoneyblog", "Hustler Money Blog", "US", "https://hustlermoneyblog.com/feed/",             1, "BANK"),
    ("uscreditcardguide", "美卡指南",   "US",  "https://www.uscreditcardguide.com/feed/",              1, "CARD"),
    ("fm_quickdeals", "Frequent Miler", "US",  "https://frequentmiler.com/category/quick-deals/feed/", 1, "CARD"),
    ("airdropsio",   "Airdrops.io",     "全球", "https://airdrops.io/feed/",                            1, "CRYPTO"),
    ("airdropalert", "Airdrop Alert",   "全球", "https://airdropalert.com/feed/",                       1, "CRYPTO"),
    ("stacksocial",  "StackSocial",     "US",  "https://www.stacksocial.com/feed",                     1, "SOFT"),
]

# Structured JSON sources (not RSS): (id, name, region, url, tier,
# default_category). Epic lists free-games promotions; only offers
# whose discount is 100% AND whose window is currently open are kept,
# with the real promotion end as expiry (parser: sources.fetch_epic).
JSON_SOURCES = [
    ("epic", "Epic Games", "全球",
     "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions?locale=en-US&country=US&allowCountries=US",
     1, "SOFT"),
    # OpenRouter's public model list: models whose prompt AND
    # completion price are both 0 are free to call via API. New
    # free models appear a few times a month (parser:
    # sources.fetch_openrouter_free). Added 2026-11-19 (AI supply).
    ("openrouter", "OpenRouter 免费模型", "全球",
     "https://openrouter.ai/api/v1/models", 1, "AI"),
]

# Web listing pages (HTML, parsed by sources.fetch_web_source):
# airdrop aggregators keep their live inventory in listing cards,
# not RSS - their feeds are evergreen guides that the 96h freshness
# filter blocks entirely. Listing items have no publish date; the
# listing itself is the freshness signal and link dedupe decides
# what is new. Added 2026-11-19 to thicken CRYPTO supply.
WEB_SOURCES = [
    ("airdropsio_list", "Airdrops.io 列表", "全球",
     "https://airdrops.io/", 1, "CRYPTO"),
    ("airdropalert_list", "Airdrop Alert 列表", "全球",
     "https://airdropalert.com/farm", 1, "CRYPTO"),
]

# Negative title signals (PerkRadar-style signal scoring, simplified):
# buy/sell/second-hand/lottery/question posts are not deals. On
# community (tier-2) feeds they are dropped outright; on editorial
# (tier-1) feeds they only demote the score.
NEGATIVE_WORDS = ["求购", "收购", "出售", "出闲置", "二手", "转让",
                  "抽奖", "提问", "请问", "求助", "求推荐", "咨询",
                  "讨论", "拼单", "want to buy", "want to sell",
                  "wtb", "wts", "for sale used", "used for sale",
                  "raffle", "[question]", "question:"]

# Link hygiene (borrowed from PerkRadar): an item's link must live on
# one of its own source's domains, or the item is dropped. Feeds not
# listed here are unchecked.
ALLOWED_DOMAINS = {
    "dealnews": ["dealnews.com"], "dansdeals": ["dansdeals.com"],
    "lowendbox": ["lowendbox.com"], "let_offers": ["lowendtalk.com"],
    "nodeseek": ["nodeseek.com"],
    "v2ex": ["v2ex.com"], "appinn": ["appinn.com"],
    "ghxi": ["ghxi.com"], "iplaysoft": ["iplaysoft.com"],
    "epic": ["epicgames.com"],
    "openrouter": ["openrouter.ai"],
    "doctorofcredit": ["doctorofcredit.com"],
    "hustlermoneyblog": ["hustlermoneyblog.com"],
    "uscreditcardguide": ["uscreditcardguide.com"],
    "fm_quickdeals": ["frequentmiler.com"],
    "airdropsio": ["airdrops.io"],
    "airdropalert": ["airdropalert.com"],
    "airdropsio_list": ["airdrops.io"],
    "airdropalert_list": ["airdropalert.com"],
    "stacksocial": ["stacksocial.com"],
}

# Query params stripped during link normalization (tracking noise;
# stripping them is also what makes cross-post dedupe work).
TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "ref", "ref_", "spm",
                   "source", "via", "share", "from", "referer"}

# NodeSeek's RSS is a general tech-community firehose (reviews, chatter,
# trades). Only posts whose title smells like a deal are kept.
TITLE_REQUIRED = {
    "nodeseek": ["免费", "优惠", "折扣", "促销", "活动", "赠送", "白嫖",
                 "上车", "好价", "特价", "降价", "free", "deal", "% off",
                 "off ", "coupon", "promo"],
    # Airdrop Alert's feed now mixes in crypto news (Fed minutes,
    # hack stories); only airdrop-shaped posts are deals here.
    "airdropalert": ["airdrop", "空投", "claim", "testnet", "whitelist",
                     "giveaway"],
}

# ---- categories (the 7 collection scopes of the original spec) ----
CATEGORIES = {
    "AI":    "🤖 AI订阅",
    "CRYPTO": "🪙 Crypto羊毛",
    "CARD":  "💳 U卡/银行卡",
    "BANK":  "🏦 海外银行",
    "VPS":   "🖥️ VPS云服务",
    "SOFT":  "🧩 软件数字",
    "OTHER": "🎁 综合优惠",
}

# Keyword rules, checked in this order against title + description +
# feed categories (all lowercase). First match wins; the feed's default
# category applies when nothing matches.
KEYWORDS = [
    ("AI", ["chatgpt", "claude", "gemini", "openai", "anthropic",
            "midjourney", "perplexity", "copilot", "cursor", "suno",
            "elevenlabs", "runway", "leonardo.ai", "poe.com",
            "google ai pro", "ai premium", "ai subscription",
            "chatgpt plus", "notion ai", "ai plan", "ai credits",
            "openrouter", "llm", "大模型", "ai 模型", "free model"]),
    ("CRYPTO", ["airdrop", "空投", "testnet", "测试网", "binance",
                "coinbase", "bybit", "okx", "bitget", "kucoin",
                "kraken", "bitmart", "gate.io", "crypto", "bitcoin",
                "ethereum", "solana", "usdt", "web3", "积分活动"]),
    ("CARD", ["virtual card", "debit card", "credit card", "u卡",
              "u 卡", "u card", "wise card", "crypto card",
              "prepaid card", "redotpay", "bybit card",
              "coinbase card", "开卡", "cashback card", "虚拟卡",
              "实体卡", "amex", "american express", "chase sapphire",
              "sapphire preferred", "sapphire reserve",
              "wells fargo", "citibank", "capital one",
              "welcome bonus", "welcome offer", "card offer"]),
    ("BANK", ["bank account", "bank bonus", "checking account",
              "savings account", "开户", "hsbc", "chase bank",
              "brokerage", "券商", "mercury bank", "relay bank",
              "deposit bonus", "银行奖励", "开户奖励",
              "checking bonus", "savings bonus", "direct deposit",
              "account opening", "sofi", "schwab", "fidelity"]),
    ("VPS", ["vps", "dedicated server", "服务器", "云主机", "hosting",
             "hetzner", "digitalocean", "vultr", "linode", "contabo",
             "oracle cloud", "google cloud", "aws ", "azure",
             "cloud credit", "云服务", "域名优惠", "domain deal",
             " droplet", "lightsail", "racknerd", "buyvm"]),
    ("SOFT", ["lifetime deal", "appsumo", "stacksocial", "nordvpn",
              "surfshark", "vpn deal", "office 365", "microsoft 365",
              "adobe", "终身会员", "终身版", "激活码", "license key",
              "humble bundle", "free game", "游戏免费", "epic games",
              "steam key", "saas deal", "software deal"]),
]

FREE_WORDS = ["free", "免费", "kostenlos", "gratis", "gratuit",
              "白嫖", "0元", "freebie", "complimentary", "no cost",
              "for free", "on the house", "giveaway", "赠送",
              "airdrop", "空投"]

# ---- title translation (MyMemory free API only) ----
# Push titles are translated EN/DE -> ZH before pushing by the
# MyMemory free API (no key; de->zh direct). MYMEMORY_DE_EMAIL in
# .env is passed as &de= and raises the daily quota from ~5,000
# to ~50,000 chars (this bot pushes a few thousand chars/day).
# Best-effort: a title the API misses or fails validation on is
# pushed as-is. The local OPUS-MT fallback is DISABLED at
# Anthony's request (2026-11-19, "只用 MyMemory") - flip
# TRANSLATE_LOCAL_FALLBACK to True to bring it back.
TRANSLATE_ENABLED = True
TRANSLATE_API_ENABLED = True
TRANSLATE_API_BASE = "https://api.mymemory.translated.net/get"
TRANSLATE_API_TIMEOUT_S = 8      # per title
TRANSLATE_LOCAL_FALLBACK = False
TRANSLATE_TIMEOUT_S = 120        # whole local batch (load + titles)
FEED_LANG = {}                   # every feed defaults to en (the
                                 # only DE feed, mydealz, was cut)
# Feeds whose titles stay as-is: the Chinese sources are already
# Chinese, and Epic titles are game proper nouns that machine
# translation would only mangle.
NO_TRANSLATE_FEEDS = {"nodeseek", "v2ex", "appinn", "ghxi",
                      "iplaysoft", "epic", "openrouter",
                      "airdropsio_list", "airdropalert_list"}

# rough FX to USD for value estimation (static, order-of-magnitude only)
FX = {"$": 1.0, "€": 1.08, "£": 1.27, "¥": 0.14, "A$": 0.65,
      "AU$": 0.65, "C$": 0.73, "CA$": 0.73, "US$": 1.0, "USD": 1.0,
      "EUR": 1.08, "GBP": 1.27}

# NOT used, verified broken / unusable on 2026-11-19 - do not re-add
# without re-verifying:
# - Slickdeals RSS (fp-sd.rss / newsearch rss): 404
# - Pepper alternates via /rss/alle-deals etc.: 404 (use /rss instead)
# - LINUX DO welfare RSS: Cloudflare blocks direct fetch; the
#   r.jina.ai mirror now answers 401 without an API key
# - Reddit r/GameDeals, r/buildapcsales .rss: 404 from this VM
# - thekrazycouponlady.com/feed: returns HTML, not RSS
# - icodrops.com/feed and appsumo.com/feed: 404 (checked when the
#   focus-category sources were added)
# - The Points Guy / Upgraded Points main feeds and Frequent
#   Miler's main feed: reachable, but guide/news/commentary-heavy -
#   they would relabel news as CARD deals. Frequent Miler is used
#   via its Quick Deals category feed instead.
# - More airdrop aggregators checked 2026-11-19: cryptototem 500,
#   icoholder 404, earndrop 403, airdropsmob reachable but its
#   newest post is ~2 years old. Airdrops.io (kept) is evergreen
#   too - all current posts >96h old, so it only contributes when
#   it publishes something new; Airdrop Alert is the fresh one.
# - AI-source hunt 2026-11-19: dealmirror feed is malformed XML,
#   dealify /feed returns HTML, pitchground 404, rockethub and
#   theresanai close the connection, AppSumo is a JS shell (no
#   server-rendered listings, /feed 404), Product Hunt's feed is
#   a launch firehose of bare product names (not deals). The one
#   structured winner was OpenRouter's free-model list (JSON).
