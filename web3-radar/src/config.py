"""Web3 Radar - Telegram bot configuration.

Design (user request 2026-11-19): the Web3 project discovery radar
(Muse Space slug web3-xiang-mu-fa-xian-lei-da) also runs as a
Telegram bot in the robot-push fleet (@nora492bot). This repo copy
is CODE ONLY - no DB, no snapshots. Clone it, add a .env, run
systemd/install.sh, and it works: a systemd timer fires every
2 hours, each run fetches DeFiLlama's full protocol list, applies
the radar filter below, dedupes against a local SQLite DB, instantly
pushes genuinely NEW projects only, and sends ONE daily summary
at/after 08:30 CST.

RADAR FILTER (mirrors the Space's logic, incl. its audit fix):
  - tokenless: DeFiLlama symbol == '-'
  - tvl >= $1,000,000
  - category NOT in EXCLUDED_CATEGORIES (Bridge / Canonical Bridge /
    Cross Chain Bridge are wrappers of already-issued assets, CEX
    entries like Bybit/Bitfinex/Robinhood are exchanges that already
    have tokens/businesses, Chain is an L1/L2 itself - none of these
    are airdrop candidates)
  - name NOT in EXCLUDED_NAMES and containing no
    EXCLUDED_NAME_SUBSTRINGS (already-issued / wrapper assets:
    WBTC, USDT0, USDD)
  - name containing 'staked' (case-insensitive) is excluded:
    exchange / validator staking wrappers (Binance staked ETH,
    Bybit Staked SOL, Coinbase Wrapped Staked ETH, ...) wrap an
    already-issued asset and never airdrop on their own.
Live check 2026-11-19: 9,076 protocols total, 563 tokenless >=$1M,
~432 after all exclusions above.

POTENTIAL SCORE (transparent, max ~100):
  - TVL scale (log): min(40, max(0, (log10(tvl)-6)*10))
    -> $1M=0, $10M=10, $100M=20, $1B=30, $10B=40
  - 7d growth: clamp(change_7d, 0, 50)/50*25  (negative growth = 0)
  - audit bonus: +15 when audits not in (None, '', '0')
  - profile completeness: description +7, twitter +7, url +6 (=20)

FUNDING EVALUATION (added 2026-11-19, see src/funding.py):
  Every candidate is also checked against RootData (skill API,
  auto-issued key, no registration; DeFiLlama /raises is Pro-only
  at $300/mo and CryptoRank funding starts at $475/mo, both
  verified 2026-11-19): cumulative amount raised, full investor
  list, lead investors, round names/dates and valuations.
  FUNDING SCORE (0-100) = scale (log amount, max 50) + backer
  quality (tier-1 institutions up to 40, tier-1 lead +5 inside
  the cap) + round disclosure (max 10); grades S/A/B/C/D.
  COMBINED SCORE (ranking + push order) = potential*0.7 +
  funding*0.3 when funding is known; unknown funding is neutral
  (potential only, never scored as zero). Results are cached
  7 days; at most 25 lookups per poll round, new projects first.
"""
POLL_SECONDS = 2 * 3600          # timer cadence (even hours :30 CST,
                                 # so the 08:30 poll sends the digest)
DIGEST_HOUR_CST = 8              # daily summary: first poll at/after
DIGEST_MINUTE_CST = 30           # 08:30 Asia/Shanghai
MAX_INSTANT_PER_ROUND = 8        # cap projects per instant push round
DIGEST_TOP_N = 20                # Top N in the daily summary
NEW_LISTING_DAYS = 45            # listedAt within this = 🆕 新收录

API_URL = "https://api.llama.fi/protocols"
MIN_TVL = 1_000_000

EXCLUDED_CATEGORIES = {
    "Bridge", "Canonical Bridge", "Cross Chain Bridge",
    "CEX", "Chain",
}

# Already-issued / wrapper assets that DeFiLlama lists as tokenless
# protocols (Space audit fix 2026-11-19: USDT0/WBTC were mislabelled
# as unissued candidates before this list existed).
EXCLUDED_NAMES = {"WBTC", "USDT0", "USDD"}
EXCLUDED_NAME_SUBSTRINGS = ("WBTC", "USDT0", "USDD")

# Category -> Chinese label for TG messages. Covers every category
# that actually appears in the filtered list (live check 2026-11-19).
CATEGORY_ZH = {
    "Lending": "借贷",
    "Dexs": "去中心化交易所",
    "Derivatives": "衍生品",
    "Yield": "收益",
    "Yield Aggregator": "收益聚合",
    "Liquid Staking": "流动性质押",
    "Liquid Restaking": "流动性再质押",
    "Restaking": "再质押",
    "Restaked BTC": "再质押 BTC",
    "Staking Pool": "质押池",
    "CDP": "抵押债仓",
    "CDP Manager": "抵押债仓管理",
    "RWA": "真实世界资产",
    "Risk Curators": "风险策展",
    "Onchain Capital Allocator": "链上资金配置",
    "Basis Trading": "基差交易",
    "Farm": "农场",
    "Leveraged Farming": "杠杆农场",
    "Liquidity Manager": "流动性管理",
    "Prediction Market": "预测市场",
    "Launchpad": "发射台",
    "Stablecoin Wrapper": "稳定币包装",
    "Dual-Token Stablecoin": "双代币稳定币",
    "Anchor BTC": "锚定 BTC",
    "Decentralized BTC": "去中心化 BTC",
    "Collateral Markets": "抵押品市场",
    "Uncollateralized Lending": "无抵押借贷",
    "Privacy": "隐私",
    "Insurance": "保险",
    "Options": "期权",
    "Options Vault": "期权金库",
    "Interest Rate Derivatives": "利率衍生品",
    "Payments": "支付",
    "CeDeFi": "中心化去中心化金融",
    "Crypto Card Issuer": "加密卡发行",
    "Governance Incentives": "治理激励",
    "Indexes": "指数",
    "NFT Lending": "NFT 借贷",
    "NFT Automated Strategies": "NFT 自动策略",
    "NFT Marketplace": "NFT 市场",
    "Luck Games": "幸运游戏",
    "OTC Marketplace": "场外交易市场",
}


def category_zh(cat):
    return CATEGORY_ZH.get(cat, cat or "其他")
