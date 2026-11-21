"""Rules for liquidity-leverage-alert. All thresholds live here.

Scope v2 (Anthony's redesign, 2026-11-21 14:15): BTC and ETH only.
  流动性 liquidity   ONLY order-book walls: new wall, wall removed,
                     price approaching a wall. (Spread / depth-drop /
                     imbalance / cross-exchange rules were deleted.)
  杠杆 leverage      OI surges/drops + long/short POSITION-VALUE
                     comparison (OKX top-trader position ratio -- the
                     CoinGlass 口径, 多空额 not 多空账户数). Funding and
                     the account-count LS ratio were deleted: the
                     backtest showed the account ratio is a refire
                     machine with no edge beyond trend, and funding
                     never came near its line even in a -18% selloff.
  强平 / 价量        unchanged from v1.

Tier rows for B/C are kept below only so the archived v1 backtest
(backtest/run_backtest.py) stays re-runnable against its own spec;
the live SYMBOLS map is BTC/ETH only.

Wall calibration (live OKX books, 2026-11-21): the largest single
price level was ~$0.83M / 9.1% of side depth for BTC and ~$1.0M /
7.4% for ETH, so a wall = >= $1.5M (BTC) / $1.0M (ETH) AND >= 20% of
the side's +/-1% depth, seen in 2 consecutive polls.

Position-ratio calibration (OKX top-5%-by-value cohort, 5 days of
5m points pulled 2026-11-21): long share of position value sat in
45.3%-47.9% for both symbols the whole week (this cohort is hedged
and slow; 1h share moves maxed at 0.76pt). Extremes are therefore
>= 52% / <= 43% and shifts >= 1.0pt/1h or 1.5pt/4h -- outside
everything observed, so a fire means a genuine regime change.
Cross-checks printed in every pos alert: top-trader ACCOUNT ratio
and taker buy/sell notional share (people vs money vs flow).
"""

POLL_SECONDS = 60
SLOW_EVERY = 5  # pos-ratio / taker / candles fetched every 5th poll

# symbol -> tier
SYMBOLS = {
    "BTC": "A", "ETH": "A",
}

def inst_id(symbol):
    return f"{symbol}-USDT-SWAP"

def uly(symbol):
    return f"{symbol}-USDT"

# --- price / volume (fraction moves, e.g. 0.012 = 1.2%) -------------------
PRICE_MOVE = {  # tier -> (5m, 15m, 1h) warn thresholds
    "A": (0.012, 0.020, 0.035),
    "B": (0.020, 0.035, 0.060),
    "C": (0.025, 0.045, 0.075),
}
VOL_SPIKE_WARN = 3.0    # last closed 5m vol vs mean of previous 20
VOL_SPIKE_SEVERE = 5.0

# --- liquidations (USD, OKX real filled liquidation orders) ---------------
LIQ_5M = {  # tier -> (warn, severe) rolling-5m total
    "A": (5_000_000, 15_000_000),
    "B": (1_500_000, 5_000_000),
    "C": (600_000, 2_000_000),
}
LIQ_SINGLE = {"A": 1_000_000, "B": 400_000, "C": 200_000}
# cascade combo: liq15m >= severe * CASC_LIQ_MULT, |price15m| >= tier 15m
# threshold, and OI fell >= CASC_OI_DROP over the same 15m
CASC_LIQ_MULT = 1.5
CASC_OI_DROP = 0.025

# --- leverage: OI ----------------------------------------------------------------
OI_SURGE_1H = {"A": 0.07, "B": 0.09, "C": 0.12}    # warn, 1h OI growth
OI_DROP_1H = {"A": 0.06, "B": 0.08, "C": 0.10}     # warn, 1h OI shrink
OI_SURGE_15M = {"A": 0.035, "B": 0.045, "C": 0.06}  # warn, 15m OI growth

# --- leverage: long/short POSITION VALUE (top-trader, CoinGlass 口径) -------------
# long share = ratio / (1 + ratio), stored as a fraction (0.47 = 47%).
POS_SHARE_HIGH = 0.52   # elite money crowded long
POS_SHARE_LOW = 0.43    # elite money crowded short
POS_SHIFT_1H_PT = 0.010   # >= 1.0 percentage point within 1h
POS_SHIFT_4H_PT = 0.015   # >= 1.5 percentage points within 4h

# --- liquidity: order-book walls (single price level, within +/-1%) --------------
WALL_MIN_USD = {"BTC": 1_500_000, "ETH": 1_000_000}
WALL_MIN_SHARE = 0.20     # of that side's total +/-1% depth
WALL_PERSIST_POLLS = 2    # must be seen in N consecutive polls to count
WALL_GONE_DROP = 0.30     # level size < 30% of its peak = shrinking away
WALL_GONE_POLLS = 2       # ...for N consecutive polls = removed
WALL_APPROACH = 0.0025    # price within 0.25% of the wall = approaching

# --- dedup / pacing ----------------------------------------------------------
COOLDOWN_MIN = {"warn": 45, "severe": 90, "cascade": 120}
MAX_ALERTS_PER_POLL = 8
RETENTION_HOURS = 48
