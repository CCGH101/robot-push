"""Breaking-alert configuration.

Design (user request 2026-11-18): a MAJOR BREAKING alert fires not on
keywords alone, but when MULTIPLE INDEPENDENT outlets suddenly report
the SAME event within a short window (burst corroboration).

Independence is counted by OUTLET, not by feed: BBC World + BBC Top
are one outlet. Aggregators (Google News) are deliberately NOT used
as sources - an aggregator re-lists the same outlets and would fake
corroboration.

All feeds below were live-verified from this VM on 2026-11-18
(HTTP 200 with items), except DW which needs the RDF-tolerant parser
in sources.py (verified bytes>0; item count checked in selfcheck).
"""
POLL_SECONDS = 60

# (feed_id, outlet, url, tier)  tier1 = major wire / broadcaster
FEEDS = [
    ("bbc_world",      "BBC",           "https://feeds.bbci.co.uk/news/world/rss.xml", 1),
    ("bbc_top",        "BBC",           "https://feeds.bbci.co.uk/news/rss.xml", 1),
    ("guardian_world", "Guardian",      "https://www.theguardian.com/world/rss", 1),
    ("guardian_biz",   "Guardian",      "https://www.theguardian.com/business/rss", 1),
    ("aljazeera",      "Al Jazeera",    "https://www.aljazeera.com/xml/rss/all.xml", 1),
    ("france24",       "France 24",     "https://www.france24.com/en/rss", 1),
    ("dw",             "DW",            "https://rss.dw.com/rdf/rss-en-all", 1),
    ("npr",            "NPR",           "https://feeds.npr.org/1001/rss.xml", 1),
    ("cnbc",           "CNBC",          "https://www.cnbc.com/id/100003114/device/rss/rss.html", 1),
    ("marketwatch",    "MarketWatch",   "https://feeds.content.dowjones.io/public/rss/mw_topstories", 1),
    ("euronews",       "Euronews",      "https://www.euronews.com/rss?format=mrss", 1),
    ("sky",            "Sky News",      "https://feeds.skynews.com/feeds/rss/world.xml", 1),
    ("cbc",            "CBC",           "https://www.cbc.ca/webfeed/rss/rss-world", 2),
    ("abc_au",         "ABC Australia", "https://www.abc.net.au/news/feed/51120/rss.xml", 2),
    ("nhk",            "NHK",           "https://www3.nhk.or.jp/rss/news/cat0.xml", 1),
    ("scmp",           "SCMP",          "https://www.scmp.com/rss/91/feed", 2),
    ("straitstimes",   "Straits Times", "https://www.straitstimes.com/news/world/rss.xml", 2),
    ("anadolu",        "Anadolu",       "https://www.aa.com.tr/en/rss/default?cat=guncel", 2),
    ("xinhua",         "Xinhua",        "http://www.xinhuanet.com/english/rss/worldrss.xml", 2),
    ("un_news",        "UN News",       "https://news.un.org/feed/subscribe/en/news/all/rss.xml", 2),
    ("coindesk",       "CoinDesk",      "https://www.coindesk.com/arc/outboundfeeds/rss/", 2),
    ("cointelegraph",  "Cointelegraph", "https://cointelegraph.com/rss", 2),
    ("usgs",           "USGS",          "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_month.atom", 1),
    ("gdacs",          "GDACS",         "https://www.gdacs.org/xml/rss.xml", 1),
]

OUTLET_TIER = {}
for _fid, _outlet, _url, _tier in FEEDS:
    OUTLET_TIER[_outlet] = min(OUTLET_TIER.get(_outlet, 9), _tier)

# ---- burst thresholds (the push rule) ----
BURST_MIN_OUTLETS = 3          # >=3 distinct outlets ...
BURST_WINDOW_MIN = 30          # ... whose first reports span <=30 min
BROAD_MIN_OUTLETS = 4          # or >=4 outlets ...
BROAD_WINDOW_MIN = 60          # ... spanning <=60 min
SEVERITY_WINDOW_MIN = 45       # severity stories: >=3 outlets <=45 min
FOLLOWUP_OUTLETS = (6, 10)     # follow-up pushes at these outlet counts
CLUSTER_ACTIVE_H = 2           # cluster accepts new members for 2h
CLUSTER_MAX_AGE_H = 4          # HARD cap: no cluster takes new members
                               # more than 4h after its first item, no
                               # matter how often last_ts is refreshed
                               # (anti-zombie rule, 2026-12-03: cluster
                               # 1280 snowballed for 2 days / 1192 items
                               # by self-refreshing and swallowed the
                               # NSA/Bitcoin burst without ever alerting)
CLUSTER_MATCH_RECENT_ITEMS = 20  # matching token set is built ONLY from
                               # a cluster's 20 most recent items, never
                               # the union of its whole history
ITEM_MAX_AGE_H = 3             # ignore items published >3h ago
ROUTINE_MIN_OUTLETS = 5        # sport/entertainment routine needs >=5

# ---- severity / category keywords (accelerator + label, NOT a gate;
# the burst itself is the gate, per the user's definition) ----
CATEGORIES = [
    ("🌋 自然灾害", ["earthquake", "tsunami", "volcano", "eruption",
                      "hurricane", "typhoon", "cyclone", "tornado",
                      "flood", "landslide", "wildfire", "avalanche"]),
    ("💥 事故爆炸", ["explosion", "blast", "plane crash", "derail",
                      "collision", "capsize", "sinking", "building collapse",
                      "bridge collapse", "fire at", "gas leak"]),
    ("⚔️ 战争冲突", ["invasion", "airstrike", "air strike", "missile",
                      "bombardment", "offensive", "ceasefire collapse",
                      "martial law", "coup"]),
    ("🏛️ 政治突发", ["assassination", "resigns", "resignation", "impeach",
                      "no confidence", "dissolves parliament",
                      "state of emergency", "evacuation order"]),
    ("🦠 公共卫生", ["pandemic", "outbreak", "epidemic", "quarantine",
                      "public health emergency", "contamination"]),
    ("💹 金融突发", ["market crash", "circuit breaker", "bank failure",
                      "bank run", "defaults on", "trading halted",
                      "emergency rate"]),
    ("🔫 暴力事件", ["mass shooting", "shooting", "hostage", "terror",
                      "bomb", "stabbing", "gunman"]),
]
SEVERITY_WORDS = sorted({w for _c, ws in CATEGORIES for w in ws} |
                        {"killed", "dead", "death toll", "injured",
                         "missing", "trapped", "emergency", "evacuat"})

ROUTINE_PATTERNS = [
    "premier league", "champions league", "nba", "nfl", "world cup",
    "grand prix", "box office", "horoscope", "weather forecast",
    "recipe", "celebrity", "royal family", "fashion week",
    "live blog", "match report", "transfer news",
]

STOPWORDS = set("""a an the and or but if then else of at by for with
about into through after over under again further once here there when
where why how all any both each few more most other some such no nor
not only own same so than too very can will just is are was were be
been being have has had having do does did doing would should could
ought i you he she it we they them his her its our their this that
these those am as from in on to says said say new live updates update
latest breaking news video watch read full story analysis opinion
review liveblog blog minute reportedly report reports according""".split())

# synonym canonicalisation: variant -> canonical token
SYNONYMS = {}
for _canon, _vars in {
    "earthquake": ["quake", "tremor", "earthquakes", "quakes"],
    "explosion": ["blast", "explosions", "blasts"],
    "crash": ["crashed", "crashes", "crashing", "collision", "collided"],
    "kill": ["killed", "kills", "killing", "dead", "death", "deaths",
             "dies", "died", "fatalities"],
    "injure": ["injured", "injures", "wounded", "injuries"],
    "attack": ["attacked", "attacks", "attacking"],
    "strike": ["strikes", "struck", "airstrike", "airstrikes"],
    "fire": ["blaze", "fires", "burning"],
    "flood": ["flooding", "floods", "flooded"],
    "storm": ["hurricane", "typhoon", "cyclone", "tornado"],
    "president": ["presidential"],
    "government": ["govt"],
    "police": ["cops"],
    "child": ["children", "kids"],
    "man": ["men"],
    "woman": ["women"],
    "announce": ["announced", "announces", "announcement"],
    "resign": ["resigns", "resigned", "resignation"],
    "approve": ["approved", "approves", "approval"],
    "ban": ["banned", "bans", "banning"],
    "war": ["warfare"],
    "oil": ["crude"],
    "market": ["markets", "stocks", "shares"],
    "bank": ["banks", "banking"],
}.items():
    for _v in _vars:
        SYNONYMS[_v] = _canon
    SYNONYMS[_canon] = _canon
