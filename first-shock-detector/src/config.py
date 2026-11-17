"""First-shock detector configuration - all scoring rules live here.

Rules implement the FROZEN v2 rubric
(~/workspace/market-move-attribution/hidden_files/v2_rubric.md) as
deterministic code. Do not tune thresholds against live outcomes; any
change must be justified against the backtest reports, not live misses.
"""
import re

POLL_SECONDS = 300

# ---------------------------------------------------------------- VIX / D6
# Rubric section 7: multiplier from the PREVIOUS day's VIX close.
def vix_multiplier(vix):
    if vix is None:
        return 1.0
    if vix < 20:
        return 1.0
    if vix < 25:
        return 1.1
    if vix < 35:
        return 1.2
    if vix < 60:
        return 1.4
    return 1.6


def band(effective):
    if effective is None:
        return "watch"          # recorded but unscored (missing actual etc.)
    if effective >= 15:
        return "push"
    if effective >= 12:
        return "watch"
    return "archive"


def d1_from_z(z):
    """Rubric D1 bands for quantified surprises."""
    if z >= 2:
        return 3
    if z >= 1:
        return 2
    if z >= 0.5:
        return 1
    return 0


# ------------------------------------------------------- scheduled data
# sigma = typical absolute surprise scale of the series (native units),
# calibrated so the pilot CPI cases land on the rubric's z bands:
#   2022-10-13 core CPI m/m surprise +0.1pp -> z=1 -> D1=2 (pilot: hit)
#   2022-09-13 core CPI m/m surprise +0.3pp -> z=3 -> D1=3 (pilot: hit)
# d4 per rubric D4: CPI/FOMC/PCE move the discount rate for the whole
# market = 3; PPI/retail = single broad channel = 2.
SCHEDULED_EVENTS = {
    "cpi_core_mm":  {"label": "核心CPI(月率)", "d4": 3, "sigma": 0.1, "unit": "pp"},
    "cpi_mm":       {"label": "CPI(月率)", "d4": 3, "sigma": 0.1, "unit": "pp"},
    "cpi_yy":       {"label": "CPI(年率)", "d4": 3, "sigma": 0.15, "unit": "pp"},
    "cpi_core_yy":  {"label": "核心CPI(年率)", "d4": 3, "sigma": 0.15, "unit": "pp"},
    "pce_core_mm":  {"label": "核心PCE(月率)", "d4": 3, "sigma": 0.1, "unit": "pp"},
    "nfp":          {"label": "非农就业", "d4": 3, "sigma": 80.0, "unit": "k"},
    "unemployment": {"label": "失业率", "d4": 2, "sigma": 0.15, "unit": "pp"},
    "ppi_mm":       {"label": "PPI(月率)", "d4": 2, "sigma": 0.15, "unit": "pp"},
    "ppi_core_mm":  {"label": "核心PPI(月率)", "d4": 2, "sigma": 0.15, "unit": "pp"},
    "retail_mm":    {"label": "零售销售(月率)", "d4": 2, "sigma": 0.4, "unit": "pp"},
    "gdp":          {"label": "GDP", "d4": 2, "sigma": 0.5, "unit": "pp"},
    "foreign_cb":   {"label": "海外央行决议", "d4": 2, "sigma": 25.0, "unit": "bp"},
}

# Nasdaq economicevents eventName -> kind. First match wins; order matters
# (core before headline, ex-food-energy before plain).
NASDAQ_EVENT_MAP = [
    ("core consumer price index", "cpi_core_mm"),
    ("consumer price index ex", "cpi_core_mm"),
    ("core cpi", "cpi_core_mm"),
    ("cpi (yoy)", "cpi_yy"),
    ("consumer price index (yoy)", "cpi_yy"),
    ("cpi", "cpi_mm"),
    ("consumer price index", "cpi_mm"),
    ("core pce", "pce_core_mm"),
    ("pce price index ex", "pce_core_mm"),
    ("nonfarm payroll", "nfp"),
    ("non-farm payroll", "nfp"),
    ("employment situation", "nfp"),
    ("unemployment rate", "unemployment"),
    ("core producer price index", "ppi_core_mm"),
    ("producer price index ex", "ppi_core_mm"),
    ("core ppi", "ppi_core_mm"),
    ("ppi", "ppi_mm"),
    ("producer price index", "ppi_mm"),
    ("retail sales ex", "retail_mm"),
    ("retail sales", "retail_mm"),
    ("gross domestic product", "gdp"),
    ("gdp", "gdp"),
    ("fed interest rate decision", "fomc_decision"),
    ("fomc statement", "fomc_decision"),
    ("ecb interest rate decision", "foreign_cb"),
    ("boe interest rate decision", "foreign_cb"),
    ("boj interest rate decision", "foreign_cb"),
    ("bank of england interest rate", "foreign_cb"),
    ("bank of japan interest rate", "foreign_cb"),
]

# FairEconomy title -> kind (supplements consensus/previous + impact).
FE_EVENT_MAP = [
    ("core cpi m/m", "cpi_core_mm"),
    ("cpi m/m", "cpi_mm"),
    ("cpi y/y", "cpi_yy"),
    ("core cpi y/y", "cpi_core_yy"),
    ("core pce price index m/m", "pce_core_mm"),
    ("non-farm employment change", "nfp"),
    ("unemployment rate", "unemployment"),
    ("core ppi m/m", "ppi_core_mm"),
    ("ppi m/m", "ppi_mm"),
    ("retail sales m/m", "retail_mm"),
    ("advance gdp q/q", "gdp"),
    ("prelim gdp q/q", "gdp"),
    ("gdp q/q", "gdp"),
]

# ------------------------------------------------------------- earnings
# CIKs are SEC company identifiers (public facts, not credentials).
EARNINGS_WATCHLIST = {
    "NVDA":  {"cik": "0001045810", "name": "NVIDIA", "ai_chain": True},
    "MSFT":  {"cik": "0000789019", "name": "Microsoft", "ai_chain": True},
    "AAPL":  {"cik": "0000320193", "name": "Apple", "ai_chain": False},
    "AMZN":  {"cik": "0001018724", "name": "Amazon", "ai_chain": True},
    "GOOGL": {"cik": "0001652044", "name": "Alphabet", "ai_chain": True},
    "META":  {"cik": "0001326801", "name": "Meta", "ai_chain": True},
    "TSLA":  {"cik": "0001318605", "name": "Tesla", "ai_chain": False},
    "AVGO":  {"cik": "0001730168", "name": "Broadcom", "ai_chain": True},
    "JPM":   {"cik": "0000019617", "name": "JPMorgan", "ai_chain": False},
    "BAC":   {"cik": "0000070858", "name": "Bank of America", "ai_chain": False},
    "WMT":   {"cik": "0000104169", "name": "Walmart", "ai_chain": False},
    "COST":  {"cik": "0000909832", "name": "Costco", "ai_chain": False},
    "ORCL":  {"cik": "0001341439", "name": "Oracle", "ai_chain": True},
}

# ------------------------------------------------------ headline templates
# Baseline D1/D3/D4/D5 per template; D2 comes from the source (see
# SOURCE_D2). Baselines follow the full-run first_shock archetypes.
# `groups` = list of regex groups; ALL groups must match (case-insensitive).
TEMPLATES = [
    {"id": "cb_emergency_action",
     "label": "央行紧急动作",
     "groups": [r"(emergency|unscheduled|inter-?meeting|surprise)",
                r"(rate (cut|hike)|cuts? rates?|raises? rates?|interest rate)"],
     "d1": 3, "d3": 3, "d4": 3, "d5": 3},
    {"id": "bank_failure",
     "label": "银行倒闭/接管",
     "groups": [r"(bank|fdic|regulators?)",
                r"(seiz|clos(e|ed|ure)|receivership|collapse|fail(ed|ure)|take ?over|rescue)"],
     "d1": 3, "d3": 3, "d4": 2, "d5": 3},
    {"id": "exchange_collapse",
     "label": "交易所/加密机构崩溃",
     "groups": [r"(exchange|ftx|crypto|binance|coinbase|kraken)",
                r"(halts? withdrawals|files? for bankruptcy|chapter 11|collaps|insolven|hack(ed)?|exploit)"],
     "d1": 3, "d3": 3, "d4": 2, "d5": 2},
    {"id": "tariff_action",
     "label": "关税/贸易行政动作",
     "groups": [r"tariff",
                r"(signs?|impos|announc|executive order|takes effect|raises?|levies)"],
     "d1": 2, "d3": 2, "d4": 3, "d5": 2},
    {"id": "sanctions_major",
     "label": "重大制裁/出口管制",
     "groups": [r"(sanction|export control|embargo)",
                r"(swift|russia|china|oil|semiconductor|chip)"],
     "d1": 2, "d3": 2, "d4": 2, "d5": 3},
    {"id": "war_first",
     "label": "战争/军事首发",
     "groups": [r"(invad|invasion|missile strike|airstrike|air strike|declares war|ground offensive|bombard)"],
     "d1": 2, "d3": 3, "d4": 2, "d5": 2},
    {"id": "pandemic_declaration",
     "label": "公共卫生紧急宣布",
     "groups": [r"(who|world health organization|cdc)",
                r"(pandemic|public health emergency|variant of concern)"],
     "d1": 2, "d3": 3, "d4": 3, "d5": 3},
    {"id": "sec_enforcement_major",
     "label": "SEC重大执法",
     "groups": [r"(charges|settlement|fraud|lawsuit|sues)",
                r"(binance|coinbase|kraken|exchange|billion|bank)"],
     "d1": 2, "d3": 2, "d4": 2, "d5": 3},
    {"id": "court_ruling_major",
     "label": "重大司法裁决",
     "groups": [r"(court|judge|supreme court)",
                r"(rules|overturns|blocks|strikes down|upholds)",
                r"(tariff|etf|sec|fed|election|antitrust|merger)"],
     "d1": 2, "d3": 2, "d4": 2, "d5": 3},
    {"id": "regulatory_approval",
     "label": "重大监管批准",
     "groups": [r"(sec|regulator|commission)",
                r"(approv|greenlight|clears?)",
                r"(etf|fund|merger|listing)"],
     "d1": 2, "d3": 1, "d4": 2, "d5": 3},
    {"id": "guidance_shock",
     "label": "权重股指引冲击",
     "groups": [r"(guidance|outlook|forecast)",
                r"(raises?|slashes?|cuts?|boosts?|lowers?|warns?)"],
     "d1": 2, "d3": 2, "d4": 1, "d5": 3},
]

# Rumor markers: a market-moving claim carried ONLY by social/unverified
# channels. Rubric D2 caps social at 1 and D5=0 for unverified claims;
# the pilot scored the Cointelegraph fake-ETF case at 7.0. Rule-ized
# here as a hard cap: rumor-template items can never exceed 8.0.
RUMOR_CLAIM_PATTERNS = [
    r"(etf|rate cut|tariff|merger|bankrupt|default|approv)",
]
RUMOR_SOURCE_HINTS = [
    r"(posts? on (x|twitter)|tweet|truth social|telegram|unconfirmed|rumou?r)",
]
UNVERIFIED_RUMOR_CAP = 8.0

# D2 by source id (rubric section 2). Social sources are NOT connected in
# this deployment at all; the cap exists for completeness/forwards-compat.
SOURCE_D2 = {
    "fed_rss": 3,          # Tier 0 - Fed itself
    "sec_press": 3,        # Tier 0/1 - SEC press releases
    "whitehouse": 3,       # Tier 1 - formal White House documents only
    "edgar_fts": 3,        # Tier 0 - primary filings
    "nasdaq_data": 3,      # Tier 0 - scheduled data actuals
    "earnings_ir": 3,      # Tier 0 - company reported figures via Nasdaq
    "cnbc": 2,             # Tier 1 newswire
    "marketwatch": 2,      # Tier 1 newswire
    "coindesk": 2,         # Tier 1 newswire (crypto)
    "social": 1,           # capped by rubric; not connected
}

# D3 novelty decay for headline templates, from the count of same-template
# items already in the local archive within the trailing 90 days
# (occurrence number -> D3 cap). Cold start: archive is empty at launch,
# so early items score at template baseline - see DEPLOY_REPORT.
D3_OCCURRENCE_CAP = [(1, 3), (3, 2), (6, 1), (10 ** 9, 0)]

# Cascade track (Tier 2, V4): price/volume proxy - free sources have no
# real liquidation feed, so this is explicitly a PROXY signal.
CASCADE_1H_PCT = 4.0          # |1h move| >= 4% -> cascade alert
CASCADE_PROXY_PCT = 2.5       # |1h move| >= 2.5% AND volume spike...
CASCADE_PROXY_VOLX = 3.0      # ...>= 3x trailing-24h mean hourly volume
CASCADE_COOLDOWN_H = 6

ALERT_COOLDOWN_H = 72         # rubric: same-topic 72h episode dedup
ALERT_RESCORE_DELTA = 3.0     # re-alert within cooldown only if +>=3 pts
