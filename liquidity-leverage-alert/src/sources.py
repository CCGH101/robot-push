"""Fetch layer: OKX public API (only source since v2).

Source choice was live-tested 2026-11-21 from this VM:
- Binance fapi returns HTTP 451 (geo-blocked via the egress proxy) and
  Bybit returns 403 on every endpoint/host/UA tried, so neither can be
  a primary source here. Binance Vision spot works but carries no
  futures OI / funding / liquidations.
- OKX public endpoints all work with no API key, including the REAL
  filled-liquidation-orders feed (uly=<COIN>-USDT) -- that is what
  makes the liquidation track real data instead of a proxy.
- v2 dropped the Hyperliquid cross-check together with the
  cross-exchange-gap rule (Anthony's 2026-11-21 redesign: BTC/ETH
  only, liquidity = walls only). Per Anthony's standing rule, a dead
  source gets replaced and figures get cross-compared across sources
  rather than trusted from one feed; the leverage track does this by
  printing position-value, account-count and taker-flow side by side.

Stdlib only. Every function returns None (or {}) on failure and never
raises into the caller; the monitor logs and carries on with the
sources that did answer.
"""
import gzip
import http.client
import json
import sys
import urllib.error
import urllib.request

OKX = "https://www.okx.com"
UA = {"User-Agent": "Mozilla/5.0 liquidity-leverage-alert/1.0",
      "Accept-Encoding": "gzip"}


def _request(url, data=None, timeout=20, retries=2):
    last = None
    for _ in range(retries):
        try:
            headers = dict(UA)
            if data is not None:
                # Hyperliquid rejects POSTs without a JSON content type
                # (found by selfcheck 2026-11-21: form-encoded = flaky).
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=data, headers=headers)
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


# ------------------------------------------------------------------ OKX bulk
def instruments():
    """instId -> contract value (in the underlying coin). Needed to turn
    book / liquidation sizes (contracts) into USD."""
    out = {}
    for it in _okx("/api/v5/public/instruments?instType=SWAP"):
        try:
            out[it["instId"]] = float(it["ctVal"])
        except (KeyError, ValueError):
            continue
    return out


def tickers():
    """instId -> raw ticker dict (all SWAP tickers in one call)."""
    return {t["instId"]: t for t in _okx("/api/v5/market/tickers?instType=SWAP")}


def open_interest():
    """instId -> OI in USD (all SWAP in one call)."""
    out = {}
    for row in _okx("/api/v5/public/open-interest?instType=SWAP"):
        try:
            out[row["instId"]] = float(row["oiUsd"])
        except (KeyError, ValueError):
            continue
    return out


# --------------------------------------------------------------- OKX per-sym
def books(inst_id, sz=400):
    data = _okx(f"/api/v5/market/books?instId={inst_id}&sz={sz}")
    return data[0] if data else None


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
    money, not account counts. The plain account-ratio series was
    deleted in v2 (backtest: refire machine, no edge beyond trend)."""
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
