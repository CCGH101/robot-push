"""Fetch layer v3 (2026-11-21 source swap, Anthony: 不稳定的不要).

What was wrong with v2: the poll depended on two OKX BULK endpoints
-- /api/v5/market/tickers?instType=SWAP (549 contracts, ~36 KB) and
/api/v5/public/open-interest?instType=SWAP. Through this VM's egress
proxy those large responses are truncated (IncompleteRead /
RemoteDisconnected): 2026-11-21 13:18-13:57 the bot was blind for
40 min, and from 14:52 the bulk-ticker success rate over ~30 min was
~30% (logs.txt + store.db fetch_log). Small per-symbol responses
never showed that pattern, so v3 deletes the bulk endpoints (and the
bulk instruments list) entirely and builds every track on
per-symbol small packets plus independent exchanges for failover.

Live probe 2026-11-21 ~15:30-15:45 CST from this VM, 5 tries each,
1.2 s apart (full table in the delivery report; raw results kept
outside the repo under ~/workspace/source-probe-liquidity/):

  OKX single ticker BTC/ETH     5/5   ~900 ms
  OKX single OI / books(sz400)  5/5   ~870 / ~935 ms
  OKX single candles / liq /
    Rubik pos / acct / taker    5/5   ~885-970 ms
  OKX instruments single        5/5   ~975 ms
  OKX bulk tickers / bulk OI    5/5 in this window, but ~30% over
                                the preceding 30 min of production
                                logs -> DELETED anyway (unstable)
  aws.okx.com (any endpoint)    0/5   RemoteDisconnected -> rejected
  Hyperliquid l2Book / ctx /
    candleSnapshot              5/5   ~880-1040 ms
  Deribit order_book d100 /
    book_summary                5/5   ~780-820 ms (ticker 4/5,
                                not used; the book carries price)
  Coinbase ticker/book/candles  5/5   spot only, no OI -> not used
  Kraken Ticker/Depth/OHLC      5/5   spot only, no OI -> not used
  Bitget ticker/depth/OI/cand.  5/5   viable spare, not wired in
  Gate futures ticker/book      5/5   ~1.4-1.6 s, slowest -> spare
  Binance fapi                  0/1   HTTP 451 (re-confirmed)
  Bybit                         0/1   HTTP 403 (re-confirmed)

Production chains (per symbol, first success wins, every switch is
logged by the monitor):
  price : OKX single ticker -> Hyperliquid markPx -> Deribit book
          last_price. All available quotes are cross-checked: the
          stored price is the OKX quote when it sits within 0.5%
          of the cross-source median, otherwise the median itself.
  book  : OKX books sz=400 -> Deribit get_order_book depth=100 ->
          Hyperliquid l2Book (20 levels/side only, last resort).
          Books are normalised to (price, USD) levels here -- see
          the unit notes on each fetcher; the monitor never sees
          raw exchange sizes.
  OI    : OKX single open-interest (oiUsd) -> Hyperliquid
          openInterest x markPx -> Deribit book open_interest
          (already USD). OI series are NOT mixed across sources:
          the monitor tags each snapshot with its OI source and
          the engine only ever compares same-source values,
          because absolute OI differs per exchange (probe window:
          OKX $1.92B / Hyperliquid $2.11B / Deribit $0.90B for BTC).
  vol   : OKX 5m candles -> Hyperliquid candleSnapshot.
  liq / pos-ratio / acct / taker: OKX per-symbol small endpoints
          only (5/5 in the probe; no free equivalent exists for
          REAL filled liquidation orders or the top-trader
          position-value ratio). They are decoupled from the price
          chain: their failure degrades only their own track.

Stdlib only. Every function returns None (or {}) on failure and
never raises into the caller; `safe` logs the real exception.
"""
import gzip
import http.client
import json
import statistics
import sys
import time
import urllib.error
import urllib.request

OKX = "https://www.okx.com"
HL = "https://api.hyperliquid.xyz/info"
DERIBIT = "https://www.deribit.com/api/v2/public"
UA = {"User-Agent": "Mozilla/5.0 liquidity-leverage-alert/3.0",
      "Accept-Encoding": "gzip"}

# Cross-source price sanity band: a primary quote further than this
# from the median of the other quotes is treated as the outlier.
PRICE_DEV_MAX = 0.005


def _request(url, data=None, timeout=15, retries=2):
    last = None
    for _ in range(retries):
        try:
            headers = dict(UA)
            body = None
            if data is not None:
                body = json.dumps(data).encode("utf-8")
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8", "ignore"))
        except (urllib.error.URLError, http.client.HTTPException,
                ValueError, OSError) as exc:
            last = exc
    raise last


def _okx(path):
    d = _request(OKX + path)
    if str(d.get("code")) != "0":
        raise ValueError(f"OKX {path}: code={d.get('code')} {d.get('msg')}")
    return d.get("data") or []


def safe(fn, default=None):
    try:
        return fn()
    except Exception as exc:
        # Never fail silently: a swallowed source error once hid a 35-min
        # OKX outage (2026-11-21). stderr lands in the service log.
        print(f"[sources] {getattr(fn, '__name__', fn)} failed: "
              f"{type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr,
              flush=True)
        return default


# ------------------------------------------------------------- OKX per-symbol
def ctval(inst_id):
    """Contract value (underlying coin per contract) for ONE symbol.
    Replaces the v2 bulk instruments list (same truncation risk)."""
    data = _okx(f"/api/v5/public/instruments?instType=SWAP&instId={inst_id}")
    return float(data[0]["ctVal"])


def okx_ticker(inst_id):
    """{price, open24h} for one swap, or raise."""
    t = _okx(f"/api/v5/market/ticker?instId={inst_id}")[0]
    return {"price": float(t["last"]),
            "open24h": float(t["open24h"]) if t.get("open24h") else None}


def okx_oi_usd(inst_id):
    """Open interest in USD for one swap (oiUsd field, direct)."""
    row = _okx(f"/api/v5/public/open-interest?instId={inst_id}")[0]
    return float(row["oiUsd"])


def okx_book(inst_id, ctval_, sz=400):
    """Normalised book: {"bids": [(price, usd), ...], "asks": [...]}
    best-first. OKX book sizes are CONTRACT counts, so
    usd = price * contracts * ctVal (ctVal = coin per contract)."""
    data = _okx(f"/api/v5/market/books?instId={inst_id}&sz={sz}")
    raw = data[0]
    bids = [(float(p), float(p) * float(s) * ctval_)
            for p, s, *_ in raw.get("bids") or []]
    asks = [(float(p), float(p) * float(s) * ctval_)
            for p, s, *_ in raw.get("asks") or []]
    if not bids or not asks:
        raise ValueError("OKX book empty")
    return {"bids": bids, "asks": asks}


def liquidations(symbol):
    """Filled liquidation orders for one underlying (all its swaps).
    Returns raw groups; parsing lives in the monitor so the ctVal map
    is applied in exactly one place."""
    return _okx("/api/v5/public/liquidation-orders?instType=SWAP"
                f"&uly={symbol}-USDT&state=filled&limit=100")


def _rubik_latest(path):
    data = _okx(path)
    if not data:
        return None
    try:
        return float(max(data, key=lambda r: int(r[0]))[1])
    except (ValueError, IndexError):
        return None


def pos_ratio(inst_id):
    """Top-trader long/short POSITION-VALUE ratio (Rubik): long
    notional / short notional inside the top-5%-by-position-value
    cohort for this contract. This is the CoinGlass 多空额口径 --
    money, not account counts."""
    return _rubik_latest(
        "/api/v5/rubik/stat/contracts/"
        f"long-short-position-ratio-contract-top-trader?instId={inst_id}"
        "&period=5m")


def acct_ratio_top(inst_id):
    """Top-trader ACCOUNT ratio for the same cohort -- cross-check
    context only (people vs money), never an alert input."""
    return _rubik_latest(
        "/api/v5/rubik/stat/contracts/"
        f"long-short-account-ratio-contract-top-trader?instId={inst_id}"
        "&period=5m")


def taker_buy_share(symbol):
    """Latest 5m taker buy share of notional (0..1), or None.
    OKX taker-volume rows are [ts, sellVol, buyVol] in ccy terms;
    the share is unit-free so the ccy denomination cancels."""
    data = _okx("/api/v5/rubik/stat/taker-volume"
                f"?ccy={symbol}&instType=CONTRACTS&period=5m")
    if not data:
        return None
    try:
        row = max(data, key=lambda r: int(r[0]))
        sell, buy = float(row[1]), float(row[2])
        return buy / (buy + sell) if buy + sell > 0 else None
    except (ValueError, IndexError):
        return None


def candles(inst_id, limit=25):
    """5m candles, newest-first, raw OKX arrays:
    [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]"""
    return _okx(f"/api/v5/market/candles?instId={inst_id}&bar=5m&limit={limit}")


# --------------------------------------------------------------- Hyperliquid
def hl_ctxs():
    """One POST for ALL perps -> {symbol: {mark, oi_usd}} for BTC/ETH.
    Hyperliquid openInterest is denominated in the BASE COIN, so
    oi_usd = openInterest * markPx (verified live 2026-11-21:
    BTC 36,330 coin x $58,186 = $2.11B, same order as OKX)."""
    meta, ctxs = _request(HL, {"type": "metaAndAssetCtxs"})
    out = {}
    for info, ctx in zip(meta["universe"], ctxs):
        name = info["name"]
        if name not in ("BTC", "ETH"):
            continue
        mark = float(ctx["markPx"])
        out[name] = {"mark": mark,
                     "oi_usd": float(ctx["openInterest"]) * mark}
    if not out:
        raise ValueError("HL ctxs empty")
    return out


def hl_book(symbol):
    """Normalised book from l2Book. Sizes are BASE COIN amounts, so
    usd = px * sz (no contract multiplier). Only 20 levels per side
    (~+/-0.03% for BTC) -- last-resort book source."""
    d = _request(HL, {"type": "l2Book", "coin": symbol})
    bids = [(float(x["px"]), float(x["px"]) * float(x["sz"]))
            for x in d["levels"][0]]
    asks = [(float(x["px"]), float(x["px"]) * float(x["sz"]))
            for x in d["levels"][1]]
    if not bids or not asks:
        raise ValueError("HL book empty")
    return {"bids": bids, "asks": asks}


def hl_vol(symbol):
    """(last CLOSED 5m quote vol, mean of previous 20) or raise.
    Candle field v is BASE-COIN volume, so quote vol = v * close;
    the spike ratio is computed inside this one series, so the
    conversion only needs to be consistent, which it is."""
    now_ms = int(time.time() * 1000)
    rows = _request(HL, {"type": "candleSnapshot", "req": {
        "coin": symbol, "interval": "5m",
        "startTime": now_ms - 26 * 300 * 1000, "endTime": now_ms}})
    closed = [r for r in rows if int(r["T"]) < now_ms]
    if len(closed) < 21:
        raise ValueError(f"HL candles short: {len(closed)}")
    vols = [float(r["v"]) * float(r["c"]) for r in closed]
    prev = vols[-21:-1]
    if not prev or sum(prev) <= 0:
        raise ValueError("HL candle vols empty")
    return vols[-1], sum(prev) / len(prev)


# ------------------------------------------------------------------ Deribit
def deribit_book(symbol):
    """One call -> {book, last, oi_usd} for <SYM>-PERPETUAL.
    Deribit perpetual book amounts are ALREADY USD notional (the
    contract is a $10 inverse perpetual quoted in USD amounts;
    verified live: best-bid amount 207,380 at $58,110 and
    open_interest 904,010,630 ~= $904M -- both USD, no multiplier).
    depth=100 spans roughly +/-0.5% for BTC."""
    d = _request(f"{DERIBIT}/get_order_book"
                 f"?instrument_name={symbol}-PERPETUAL&depth=100")
    r = d["result"]
    bids = [(float(p), float(a)) for p, a in r["bids"]]
    asks = [(float(p), float(a)) for p, a in r["asks"]]
    if not bids or not asks:
        raise ValueError("Deribit book empty")
    return {"bids": bids, "asks": asks,
            "last": float(r["last_price"]),
            "oi_usd": float(r["open_interest"])}


# ------------------------------------------------------------ price resolver
def resolve_price(cands):
    """cands: ordered [(source, price), ...] (primary first, Nones
    already removed). Returns (price, used_source, max_dev) where
    max_dev is the largest relative deviation from the median.
    With >=2 quotes the median anchors the truth: the primary is
    kept when it sits within PRICE_DEV_MAX of the median, otherwise
    the median wins (a single glitching feed cannot poison the
    stored price -- Anthony's cross-compare rule)."""
    if not cands:
        return None, None, None
    if len(cands) == 1:
        return cands[0][1], cands[0][0], 0.0
    med = statistics.median(p for _s, p in cands)
    max_dev = max(abs(p / med - 1) for _s, p in cands)
    src0, p0 = cands[0]
    if abs(p0 / med - 1) <= PRICE_DEV_MAX:
        return p0, src0, max_dev
    return med, "median", max_dev
