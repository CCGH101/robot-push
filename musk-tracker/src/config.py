"""Musk statement tracker configuration.

Why this exists (2026-12-03): the day's BTC crash had two social-media
accelerants that no news wire carried in time - Cloudflare CEO's
11:25 CST post and Elon Musk's ~13:18 CST post ("Very important to
upgrade your cryptography. Older protocols are no longer secure"),
after which BTC perp volume exploded within minutes. The user asked
for a tracker for Musk's statements specifically.

Data source reality (live-tested from this VM 2026-12-03): X has no
free usable API; Nitter instances and profile scrapers are all
bot-walled from this egress; X syndication returns an empty shell.
What DOES work is the public RSSHub network's twitter/user route.
Coverage is partial (the route can miss posts and instances cache),
so several instances are listed as failover and every poll tries
them in order until one returns items. Treat a silent feed as a
source outage, not as "Musk said nothing" - the poll log records
which source answered and how many items it carried.
"""
POLL_SECONDS = 60

ACCOUNT = "elonmusk"
ACCOUNT_NAME = "Elon Musk"

FEED_URLS = [
    "https://rsshub.woodland.cafe/twitter/user/elonmusk",
    "https://rsshub.rssforever.com/twitter/user/elonmusk",
    "https://rsshub.app/twitter/user/elonmusk",
]

# ---- impact tiers -------------------------------------------------
# Tier 1 (red): topics that have demonstrably moved markets within
# minutes when Musk posts about them - crypto, encryption/security,
# macro, war, regulation of his companies.
TIER1_PATTERNS = [
    r"\bbitcoin\b", r"\bbtc\b", r"\bcryptocurrency\b", r"\bcrypto\b",
    r"\bethereum\b", r"\beth\b", r"\bdogecoin\b", r"\bdoge\b",
    r"\bcryptograph\w*", r"\bencryption\b", r"\bquantum\b",
    r"\bnsa\b", r"\bfederal reserve\b", r"\binterest rates?\b",
    r"\binflation\b", r"\brecession\b", r"\btariffs?\b",
    r"\bstock market\b", r"\bmarket crash\b", r"\bshorts?\b.*\btesla\b",
    r"\$tsla\b", r"\btesla stock\b", r"\btesla shares\b",
    r"\bsec\b", r"\bftc\b", r"\bdoj\b",
    r"\bnuclear\b", r"\bmissiles?\b", r"\bwar\b", r"\binvasion\b",
    r"\bai regulation\b", r"\bdebt ceiling\b", r"\bdefault\b",
    r"\bbankrupt\w*", r"\bgoing private\b", r"\bfunding secured\b",
]
# Tier 2 (yellow): his companies and US politics - market-relevant
# context, pushed with a lower-key header.
TIER2_PATTERNS = [
    r"\btesla\b", r"\bspacex\b", r"\bstarlink\b", r"\bneuralink\b",
    r"\bxai\b", r"\bgrok\b", r"\brobotaxi\b", r"\bcybertruck\b",
    r"\boptimus\b", r"\bstarship\b", r"\bfalcon\b", r"\bboring company\b",
    r"\btrump\b", r"\bcongress\b", r"\bsenate\b", r"\bwhite house\b",
    r"\belection\b", r"\bchina\b", r"\beurope\b", r"\beu\b",
    r"\bautopilot\b", r"\bfsd\b", r"\brecall\b",
]
