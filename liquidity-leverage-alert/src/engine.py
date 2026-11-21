"""Pure alert evaluation: snapshots in, alert dicts out.

No I/O here -- the monitor feeds this module the current snapshot, the
trailing snapshot history, the liquidation window aggregates and the
candle-volume summary, and the selfcheck replays synthetic versions of
the same shapes. Order-book walls are stateful (they must persist,
shrink, be approached), so the wall state machine lives in the
monitor; everything here is a pure function of one snapshot + history.

Alert dict: {symbol, category, type, severity, title, detail}
  category: 流动性 / 杠杆 / 强平 / 价量
  severity: warn / severe / cascade (cascade only for the combo rule)
"""
from . import config as C

SEV_RANK = {"warn": 1, "severe": 2, "cascade": 3}
_OI_LABEL = {"okx": "OKX 永续", "hyperliquid": "Hyperliquid 永续",
             "deribit": "Deribit 永续"}


def fmt_usd(v):
    if v is None:
        return "-"
    if v >= 1e8:
        return f"${v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"${v / 1e4:.1f}万"
    return f"${v:.0f}"


def fmt_price(v):
    if v is None:
        return "-"
    if v >= 1000:
        return f"${v:,.0f}"
    if v >= 1:
        return f"${v:,.3f}"
    return f"${v:.4g}"


def fmt_pct(x, digits=2):
    return f"{x * 100:+.{digits}f}%"


def _snapshot_near(hist, field, seconds, now):
    """Value of `field` from the snapshot closest to now-seconds, or
    None when nothing is within tolerance (warmup: a young bot must
    stay silent, not guess)."""
    target = now - seconds
    tol = max(180, seconds * 0.4)
    best = None
    for s in hist:
        if s.get(field) is None:
            continue
        d = abs(s["ts"] - target)
        if d <= tol and (best is None or d < best[0]):
            best = (d, s[field])
    return best[1] if best else None


def _change(hist, field, seconds, now, cur_val):
    """Relative change of `field` vs ~seconds ago (None on warmup)."""
    if cur_val is None:
        return None
    old = _snapshot_near(hist, field, seconds, now)
    if not old:
        return None
    return cur_val / old - 1.0


def _alert(symbol, category, type_, severity, title, detail):
    return {"symbol": symbol, "category": category, "type": type_,
            "severity": severity, "title": title, "detail": detail}


def _pos_context(cur):
    """Cross-check line for pos alerts: money vs people vs flow.
    Anthony's rule: never trust one source -- print all three."""
    parts = []
    if cur.get("acct_top") is not None:
        parts.append(f"精英账户比 {cur['acct_top']:.2f}（人）")
    if cur.get("taker_buy") is not None:
        parts.append(f"主动买入额占比 {cur['taker_buy'] * 100:.0f}%（量）")
    return "，".join(parts)


def evaluate(symbol, cur, hist, liq, vol, now):
    """cur: current snapshot dict; hist: past snapshots (ascending ts,
    excluding cur); liq: window aggregates or None; vol: (last closed
    5m quote volume, mean of previous 20) or None."""
    tier = C.SYMBOLS[symbol]
    out = []
    price = cur.get("price")

    # ------------------------------------------------------------ 强平
    liq15_total = 0.0
    if liq:
        w5, s5 = C.LIQ_5M[tier]
        tot5 = liq["liq5_long"] + liq["liq5_short"]
        liq15_total = liq["liq15_long"] + liq["liq15_short"]
        if tot5 >= w5:
            sev = "severe" if tot5 >= s5 else "warn"
            dom = ("多头被强平为主" if liq["liq5_long"] >= liq["liq5_short"]
                   else "空头被强平为主")
            out.append(_alert(
                symbol, "强平", "liq_5m", sev,
                f"5分钟强平 {fmt_usd(tot5)}",
                f"多头强平 {fmt_usd(liq['liq5_long'])} / "
                f"空头强平 {fmt_usd(liq['liq5_short'])}，{dom}（OKX 实盘强平单）"))
        if liq["single_max"] >= C.LIQ_SINGLE[tier]:
            out.append(_alert(
                symbol, "强平", "liq_single", "warn",
                f"单笔大额强平 {fmt_usd(liq['single_max'])}",
                f"{'多头' if liq['single_side'] == 'long' else '空头'}"
                f"仓位单笔被强平（OKX 实盘强平单）"))
        if liq15_total >= s5 * C.CASC_LIQ_MULT:
            out.append(_alert(
                symbol, "强平", "liq_15m", "severe",
                f"15分钟强平累计 {fmt_usd(liq15_total)}",
                f"多头 {fmt_usd(liq['liq15_long'])} / "
                f"空头 {fmt_usd(liq['liq15_short'])}（OKX 实盘强平单）"))

    # ------------------------------------------------------------ 价量
    pchg = {}
    for label, secs in (("5m", 300), ("15m", 900), ("1h", 3600)):
        ch = _change(hist, "price", secs, now, price)
        pchg[label] = ch
        if ch is None:
            continue
        thr = C.PRICE_MOVE[tier][("5m", "15m", "1h").index(label)]
        if abs(ch) >= thr:
            sev = "severe" if abs(ch) >= thr * 1.8 else "warn"
            arrow = "急跌" if ch < 0 else "急涨"
            out.append(_alert(
                symbol, "价量", f"price_{label}", sev,
                f"{label} {arrow} {fmt_pct(ch)}",
                f"现价 {fmt_price(price)}，{label}涨跌 {fmt_pct(ch)}"))
    if vol and vol[1]:
        ratio = vol[0] / vol[1]
        ch5 = pchg.get("5m")
        if ratio >= C.VOL_SPIKE_WARN and ch5 is not None and \
                abs(ch5) >= C.PRICE_MOVE[tier][0] * 0.6:
            sev = "severe" if ratio >= C.VOL_SPIKE_SEVERE else "warn"
            out.append(_alert(
                symbol, "价量", "vol_spike", sev,
                f"5分钟放量 {ratio:.1f} 倍",
                f"最近一根已收盘5m K线成交额 {fmt_usd(vol[0])}，"
                f"为前20根均值 {fmt_usd(vol[1])} 的 {ratio:.1f} 倍，"
                f"同期价格 {fmt_pct(ch5)}"))

    # ------------------------------------------------- 杠杆：持仓量异动
    oi1h = _change(hist, "oi_usd", 3600, now, cur.get("oi_usd"))
    if oi1h is not None:
        if oi1h >= C.OI_SURGE_1H[tier]:
            out.append(_alert(
                symbol, "杠杆", "oi_surge_1h", "warn",
                f"持仓量1h激增 {fmt_pct(oi1h)}",
                f"未平仓合约 {fmt_usd(cur.get('oi_usd'))}（{_OI_LABEL.get(cur.get('oi_src'), 'OKX 永续')}），"
                f"杠杆资金快速进场"))
        elif oi1h <= -C.OI_DROP_1H[tier]:
            out.append(_alert(
                symbol, "杠杆", "oi_drop_1h", "warn",
                f"持仓量1h骤降 {fmt_pct(oi1h)}",
                f"未平仓合约 {fmt_usd(cur.get('oi_usd'))}（{_OI_LABEL.get(cur.get('oi_src'), 'OKX 永续')}），"
                f"杠杆仓位集中离场/被平"))
    oi15 = _change(hist, "oi_usd", 900, now, cur.get("oi_usd"))
    if oi15 is not None and oi15 >= C.OI_SURGE_15M[tier]:
        out.append(_alert(
            symbol, "杠杆", "oi_surge_15m", "warn",
            f"持仓量15m激增 {fmt_pct(oi15)}",
            f"未平仓合约 {fmt_usd(cur.get('oi_usd'))}（{_OI_LABEL.get(cur.get('oi_src'), 'OKX 永续')}）"))

    # --------------------------------------- 杠杆：多空额（精英持仓额）
    share = cur.get("pos_share")
    if share is not None:
        ctx = _pos_context(cur)
        ctx = f"；交叉比对：{ctx}" if ctx else ""
        extreme = share >= C.POS_SHARE_HIGH or share <= C.POS_SHARE_LOW
        if extreme:
            out.append(_alert(
                symbol, "杠杆", "pos_extreme",
                "severe" if (share >= 0.58 or share <= 0.37) else "warn",
                f"精英多空额极端：多头占 {share * 100:.1f}%",
                f"OKX 精英（持仓额前5%）多空持仓额比 "
                f"{cur.get('pos_ratio', 0):.2f}，多头额占 "
                f"{share * 100:.1f}% / 空头额占 {(1 - share) * 100:.1f}%"
                f"（CoinGlass 同口径）{ctx}"))
        for secs, thr, label in (() if extreme else
                                 ((3600, C.POS_SHIFT_1H_PT, "1h"),
                                  (14400, C.POS_SHIFT_4H_PT, "4h"))):
            old = _snapshot_near(hist, "pos_share", secs, now)
            if old is None:
                continue
            d = share - old
            if abs(d) >= thr:
                out.append(_alert(
                    symbol, "杠杆", "pos_shift", "warn",
                    f"精英多空额{label}移仓 {d * 100:+.1f} 个百分点",
                    f"多头额占比 {old * 100:.1f}% → {share * 100:.1f}%"
                    f"（OKX 精英持仓额，CoinGlass 同口径）{ctx}"))
                break  # 1h firing is enough; don't double-report 4h

    # --------------------------------------- 强平级联（组合，最高级别）
    if liq and liq15_total >= C.LIQ_5M[tier][1] * C.CASC_LIQ_MULT \
            and pchg.get("15m") is not None \
            and abs(pchg["15m"]) >= C.PRICE_MOVE[tier][1] \
            and oi15 is not None and oi15 <= -C.CASC_OI_DROP:
        out.append(_alert(
            symbol, "强平", "cascade", "cascade",
            "强平级联（三信号共振）",
            f"15m强平 {fmt_usd(liq15_total)} + 价格15m {fmt_pct(pchg['15m'])} "
            f"+ 持仓量15m {fmt_pct(oi15)}：杠杆多/空头被连续强平、"
            f"卖盘自我强化的典型级联形态"))
    return out
