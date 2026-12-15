"""CZ statement tracker configuration.

CZ = Changpeng Zhao (@cz_binance), Binance founder. His posts move
BNB and any token he names / hints at listing, often within minutes,
same class of information gap as the Musk tracker built 2026-12-03.
User ordered CZ added to the statement trackers on 2026-12-04.

Data source: same public RSSHub network twitter/user route as
musk-tracker (X has no free usable API from this VM). Woodland
instance live-verified for cz_binance on 2026-12-04.
Coverage is partial (instances cache / can miss posts); a total
source outage is logged as an outage, never as silence.
"""
POLL_SECONDS = 60

ACCOUNT = "cz_binance"
ACCOUNT_NAME = "CZ (Changpeng Zhao)"

FEED_URLS = [
    "https://rsshub.woodland.cafe/twitter/user/cz_binance",
    "https://rsshub.rssforever.com/twitter/user/cz_binance",
    "https://rsshub.app/twitter/user/cz_binance",
]

# ---- impact tiers -------------------------------------------------
# Tier 1 (red): anything that can move a price directly - a named
# coin / ticker, BTC/ETH/BNB, Binance listing/delisting, regulators /
# legal, hacks, stablecoins, ETF, market crash / liquidation calls.
TIER1_PATTERNS = [
    r"\bbitcoin\b", r"\bbtc\b", r"\bethereum\b", r"\beth\b",
    r"\bbnb\b", r"\bcryptocurrency\b", r"\bcrypto\b",
    r"\$[a-z]{2,10}\b",
    r"\blisting\b", r"\blisted on binance\b", r"\bdelist\w*",
    r"\bsec\b", r"\bdoj\b", r"\bcftc\b", r"\blawsuit\b",
    r"\bsettlement\b", r"\bcourt\b", r"\bregulat\w*",
    r"\betf\b", r"\bhack\w*", r"\bexploit\b", r"\bbreach\b",
    r"\bstolen\b", r"\bstablecoin\b", r"\busdt\b", r"\busdc\b",
    r"\bfdusd\b", r"\bmarket crash\b", r"\bliquidation\w*",
    r"\bairdrop\b", r"\bbull market\b", r"\bbear market\b",
    r"\bnew token\b", r"\btoken launch\b", r"\blaunchpool\b",
    r"\blaunchpad\b", r"\bmegadrop\b",
]
# Tier 2 (yellow): Binance / ecosystem / industry context -
# market-relevant, pushed with a lower-key header.
TIER2_PATTERNS = [
    r"\bbinance\b", r"\bweb3\b", r"\bdefi\b", r"\bnft\b",
    r"\bblockchain\b", r"\byzi\b", r"\bgiggle academy\b",
    r"\binvest\w*", r"\btoken\b", r"\bcoin\b", r"\bwallet\b",
    r"\bexchange\b", r"\btrading\b", r"\btrump\b",
    r"\bchina\b", r"\bdubai\b", r"\buae\b", r"\babu dhabi\b",
    r"\badoption\b", r"\bpayments?\b",
]
