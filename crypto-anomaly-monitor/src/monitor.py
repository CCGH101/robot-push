#!/usr/bin/env python3
"""Real-time crypto anomaly monitor -> Telegram (@nora492bot).

Three alert types only:
  1. Price anomaly   - rolling 1m / 5m / 15m % move beyond threshold (OKX tickers WS, sub-second)
  2. Volume anomaly  - current 1m candle quote-volume >= multiple of trailing 60-candle average (OKX candle1m WS)
  3. Liquidations    - single liquidation >= threshold, or 5m cluster >= threshold (OKX liquidation-orders WS)

Data source: OKX USDT perpetuals (BTC-USDT-SWAP etc.) via WebSocket on port 443
(Binance/Bybit are geo-blocked from this egress; OKX verified live 2026-11-29).
Config (watched symbols / thresholds / toggles) is managed from the Telegram
bot menu and persisted to config.json. Default watchlist: BTC only.
"""
import asyncio
import json
import os
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone, timedelta

import requests
import websockets

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE, "config.json")
CST = timezone(timedelta(hours=8))

OKX_REST = "https://www.okx.com"
WS_PUBLIC = "wss://ws.okx.com:443/ws/v5/public"     # tickers + liquidation-orders
WS_BUSINESS = "wss://ws.okx.com:443/ws/v5/business"  # candle1m
PROXY = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or os.environ.get("http_proxy")

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

DEFAULT_CONFIG = {
    "symbols": ["BTC"],
    "thresholds": {
        "price_1m_pct": 0.6,
        "price_5m_pct": 1.2,
        "price_15m_pct": 2.0,
        "volume_multiple": 3.0,
        "liq_single_usd": 500000,
        "liq_cluster_usd": 2000000,
    },
    "toggles": {"price": True, "volume": True, "liq": True},
    "tg_offset": 0,
}
QUICK_COINS = ["ETH", "SOL", "SUI", "MNT", "XRP", "DOGE", "HYPE", "BNB"]


def now_cst():
    return datetime.now(CST).strftime("%H:%M:%S")


def log(msg):
    print(f"[{datetime.now(CST).strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if os.path.exists(CONFIG_PATH):
        try:
            saved = json.load(open(CONFIG_PATH))
            cfg.update({k: saved[k] for k in saved if k in cfg})
            cfg["thresholds"].update(saved.get("thresholds", {}))
            cfg["toggles"].update(saved.get("toggles", {}))
        except Exception as e:
            log(f"config load failed, using defaults: {e}")
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, CONFIG_PATH)


CFG = load_config()
CFG_LOCK = threading.Lock()


def inst_id(sym):
    return f"{sym}-USDT-SWAP"


def fmt_usd(v):
    if v >= 1_000_000:
        return f"${v/1_000_000:.2f}M"
    if v >= 1_000:
        return f"${v/1_000:.0f}K"
    return f"${v:.0f}"


def fmt_px(v):
    if v >= 100:
        return f"${v:,.1f}"
    if v >= 1:
        return f"${v:,.3f}"
    return f"${v:,.5f}"


# ---------------- Telegram send (sync, called via executor from async code) ----------------

def tg_post(method, payload, timeout=15):
    try:
        r = requests.post(f"{TG_API}/{method}", json=payload, timeout=timeout)
        data = r.json()
        if not data.get("ok"):
            log(f"TG {method} failed: {str(data)[:200]}")
        return data
    except Exception as e:
        log(f"TG {method} error: {e}")
        return {}


def tg_send(text, reply_markup=None):
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return tg_post("sendMessage", payload)


# ---------------- Per-symbol live state ----------------

class SymbolState:
    def __init__(self, sym):
        self.sym = sym
        self.prices = deque()          # (ts_sec, price)
        self.last_price = None
        self.candle_vols = deque(maxlen=120)  # closed 1m quote volumes (USDT)
        self.cur_candle_ts = None
        self.cur_candle_vol = 0.0
        self.cur_candle_alerted = False
        self.liqs = deque()            # (ts_sec, usd, is_long_liq)
        self.ct_val = None
        self.cool = {"price": 0.0, "volume": 0.0, "liq_single": 0.0, "liq_cluster": 0.0}
        self.last_alert = {}
        self.vol_alert_ts = 0.0    # last volume alert time (15-min escalation rule)
        self.vol_alert_mult = 0.0  # multiple of the last volume alert

    def price_at(self, target_ts):
        """Sample closest to target_ts but not after it."""
        best = None
        for ts, px in self.prices:
            if ts <= target_ts:
                best = (ts, px)
            else:
                break
        return best

    def change_pct(self, window_sec):
        if not self.last_price or len(self.prices) < 2:
            return None
        now = self.prices[-1][0]
        # Need history covering at least 75% of the window; the reference is
        # the sample at (now - window), or the earliest sample we have when
        # the window reaches back past the start of our history.
        if now - self.prices[0][0] < window_sec * 0.75:
            return None
        ref = self.price_at(now - window_sec) or self.prices[0]
        return (self.last_price - ref[1]) / ref[1] * 100.0, ref[1]

    def vol_avg(self):
        """Median (not mean) of the last 60 closed 1m quote volumes, so one
        crash-hour of huge candles does not inflate the baseline for an hour."""
        if len(self.candle_vols) < 20:
            return None
        import statistics
        return statistics.median(list(self.candle_vols)[-60:])

    def liq_sum_5m(self):
        now = time.time()
        long_usd = short_usd = 0.0
        for ts, usd, is_long in self.liqs:
            if now - ts <= 300:
                if is_long:
                    long_usd += usd
                else:
                    short_usd += usd
        return long_usd, short_usd


STATES = {}  # sym -> SymbolState


def get_state(sym):
    if sym not in STATES:
        STATES[sym] = SymbolState(sym)
    return STATES[sym]


# ---------------- OKX REST helpers ----------------

def okx_get(path, params):
    r = requests.get(OKX_REST + path, params=params, timeout=12)
    data = r.json()
    if data.get("code") != "0":
        raise RuntimeError(f"OKX {path}: {data.get('msg')}")
    return data.get("data", [])


def validate_symbol(sym):
    try:
        data = okx_get("/api/v5/market/ticker", {"instId": inst_id(sym)})
        return len(data) > 0
    except Exception:
        return False


def bootstrap_symbol(sym):
    """Fetch ctVal + last 100 closed 1m candles for the volume baseline."""
    st = get_state(sym)
    try:
        insts = okx_get("/api/v5/public/instruments", {"instType": "SWAP", "instId": inst_id(sym)})
        if insts:
            st.ct_val = float(insts[0].get("ctVal") or 0) or None
    except Exception as e:
        log(f"{sym} ctVal fetch failed: {e}")
    try:
        candles = okx_get("/api/v5/market/history-candles",
                          {"instId": inst_id(sym), "bar": "1m", "limit": "100"})
        vols = []
        for c in reversed(candles):  # API returns newest first
            if len(c) > 8 and c[8] == "1":  # confirmed/closed only
                vols.append(float(c[7]))
        st.candle_vols.clear()
        st.candle_vols.extend(vols[-120:])
        log(f"{sym} volume baseline: {len(vols)} closed candles, avg {fmt_usd(st.vol_avg() or 0)}/min")
    except Exception as e:
        log(f"{sym} candle bootstrap failed: {e}")


# ---------------- Alert dispatch ----------------

LOOP = None  # main asyncio loop, set in main()


def fire_alert(text):
    log("ALERT " + text.replace("\n", " | "))
    if LOOP:
        LOOP.run_in_executor(None, tg_send, text)


def check_price(sym):
    if not CFG["toggles"].get("price"):
        return
    st = get_state(sym)
    now = time.time()
    if now < st.cool["price"]:
        return
    th = CFG["thresholds"]
    for window, key in ((60, "price_1m_pct"), (300, "price_5m_pct"), (900, "price_15m_pct")):
        res = st.change_pct(window)
        if not res:
            continue
        pct, ref_px = res
        if abs(pct) >= float(th[key]):
            arrow = "🚀 拉升" if pct > 0 else "🔻 砸盘"
            wlabel = {60: "1分钟", 300: "5分钟", 900: "15分钟"}[window]
            fire_alert(
                f"{arrow} <b>{sym} 价格异动</b>\n"
                f"{wlabel} {'+' if pct > 0 else ''}{pct:.2f}%（阈值 {th[key]}%）\n"
                f"{fmt_px(ref_px)} → <b>{fmt_px(st.last_price)}</b>\n"
                f"⏱ {now_cst()} · OKX 永续 · 实时推送"
            )
            st.cool["price"] = now + 900
            st.last_alert["price"] = now
            return


def check_volume(sym, candle_ts_ms, vol_quote, confirm):
    if not CFG["toggles"].get("volume"):
        return
    st = get_state(sym)
    avg = st.vol_avg()
    if not avg:
        return
    if st.cur_candle_ts != candle_ts_ms:
        st.cur_candle_ts = candle_ts_ms
        st.cur_candle_alerted = False
    st.cur_candle_vol = vol_quote
    if confirm == "1":
        st.candle_vols.append(vol_quote)
        return
    # intra-minute: only judge once at least ~20s of the minute has elapsed
    elapsed = time.time() - candle_ts_ms / 1000.0
    if elapsed < 20 or st.cur_candle_alerted:
        return
    mult = float(CFG["thresholds"]["volume_multiple"])
    if vol_quote >= avg * mult:
        ratio = vol_quote / avg
        now = time.time()
        # 15-minute escalation rule (user rule 2026-11-29, replaces the earlier
        # 5-minute blanket dedupe): within 15 min of this symbol's last volume
        # alert, re-alert only when the multiple beats the last alerted one.
        if now - st.vol_alert_ts < 900 and ratio <= st.vol_alert_mult:
            st.cur_candle_alerted = True
            return
        fire_alert(
            f"📊 <b>{sym} 成交量异动</b>\n"
            f"本分钟已成交 <b>{fmt_usd(vol_quote)}</b>，是平时每分钟（{fmt_usd(avg)}，近1h中位数）的 <b>{ratio:.1f} 倍</b>（阈值 {mult} 倍）\n"
            f"现价 {fmt_px(st.last_price or 0)}\n"
            f"⏱ {now_cst()} · OKX 永续 · 实时推送"
        )
        st.cur_candle_alerted = True
        st.vol_alert_ts = now
        st.vol_alert_mult = ratio
        st.last_alert["volume"] = now


def check_liquidation(sym, usd, is_long, px):
    st = get_state(sym)
    now = time.time()
    st.liqs.append((now, usd, is_long))
    while st.liqs and now - st.liqs[0][0] > 600:
        st.liqs.popleft()
    if not CFG["toggles"].get("liq"):
        return
    th = CFG["thresholds"]
    side_label = "多头爆仓" if is_long else "空头爆仓"
    if usd >= float(th["liq_single_usd"]) and now >= st.cool["liq_single"]:
        fire_alert(
            f"💥 <b>{sym} 大额爆仓</b>\n"
            f"单笔{side_label} <b>{fmt_usd(usd)}</b>（阈值 {fmt_usd(float(th['liq_single_usd']))}）\n"
            f"强平价 {fmt_px(px)} · 现价 {fmt_px(st.last_price or px)}\n"
            f"⏱ {now_cst()} · OKX 永续 · 实时推送"
        )
        st.cool["liq_single"] = now + 300
        st.last_alert["liq"] = now
        return
    long_usd, short_usd = st.liq_sum_5m()
    total = long_usd + short_usd
    if total >= float(th["liq_cluster_usd"]) and now >= st.cool["liq_cluster"]:
        fire_alert(
            f"💥💥 <b>{sym} 爆仓潮</b>\n"
            f"近5分钟累计爆仓 <b>{fmt_usd(total)}</b>（阈值 {fmt_usd(float(th['liq_cluster_usd']))}）\n"
            f"多头爆仓 {fmt_usd(long_usd)} · 空头爆仓 {fmt_usd(short_usd)}\n"
            f"现价 {fmt_px(st.last_price or px)}\n"
            f"⏱ {now_cst()} · OKX 永续 · 实时推送"
        )
        st.cool["liq_cluster"] = now + 600
        st.last_alert["liq"] = now


# ---------------- WebSocket feeds ----------------

class Feed:
    """One OKX WS connection with auto-reconnect and dynamic (un)subscribe."""

    def __init__(self, url, kind):
        self.url = url
        self.kind = kind  # "public" | "business"
        self.ws = None
        self.subscribed = set()  # arg-keys currently subscribed
        self.lock = asyncio.Lock()

    def desired_args(self):
        syms = list(CFG["symbols"])
        if self.kind == "public":
            args = [{"channel": "tickers", "instId": inst_id(s)} for s in syms]
            args.append({"channel": "liquidation-orders", "instType": "SWAP"})
            return args
        return [{"channel": "candle1m", "instId": inst_id(s)} for s in syms]

    @staticmethod
    def key(arg):
        return json.dumps(arg, sort_keys=True)

    async def _send_op(self, op, args):
        if self.ws and args:
            await self.ws.send(json.dumps({"op": op, "args": args}))

    async def sync_subscriptions(self):
        async with self.lock:
            if not self.ws:
                return
            want = {self.key(a): a for a in self.desired_args()}
            to_sub = [want[k] for k in want.keys() - self.subscribed]
            to_unsub = [json.loads(k) for k in self.subscribed - want.keys()]
            if to_sub:
                await self._send_op("subscribe", to_sub)
                self.subscribed |= {self.key(a) for a in to_sub}
                log(f"{self.kind} subscribed: {[a.get('instId') or a.get('channel') for a in to_sub]}")
            if to_unsub:
                await self._send_op("unsubscribe", to_unsub)
                self.subscribed -= {self.key(a) for a in to_unsub}
                log(f"{self.kind} unsubscribed: {[a.get('instId') or a.get('channel') for a in to_unsub]}")

    async def run(self):
        backoff = 2
        while True:
            try:
                async with websockets.connect(self.url, ping_interval=None, open_timeout=15,
                                              proxy=PROXY) as ws:
                    self.ws = ws
                    self.subscribed = set()
                    await self.sync_subscriptions()
                    log(f"{self.kind} WS connected")
                    backoff = 2
                    last_msg = time.time()
                    while True:
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=25)
                            last_msg = time.time()
                        except asyncio.TimeoutError:
                            await ws.send("ping")
                            continue
                        if msg == "ping":
                            await ws.send("pong")
                            continue
                        if msg == "pong":
                            continue
                        try:
                            data = json.loads(msg)
                        except Exception:
                            continue
                        handle_message(self.kind, data)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log(f"{self.kind} WS error: {type(e).__name__} {str(e)[:120]}; reconnect in {backoff}s")
                self.ws = None
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)


FEEDS = []


async def apply_symbol_changes():
    for feed in FEEDS:
        await feed.sync_subscriptions()


def handle_message(kind, data):
    if "event" in data:
        if data.get("event") == "error":
            log(f"WS error event: {str(data)[:200]}")
        return
    arg = data.get("arg", {})
    channel = arg.get("channel")
    payload = data.get("data") or []
    if channel == "tickers":
        for t in payload:
            sym = t["instId"].split("-")[0]
            st = get_state(sym)
            try:
                px = float(t["last"])
            except Exception:
                continue
            now = time.time()
            st.last_price = px
            st.prices.append((now, px))
            while st.prices and now - st.prices[0][0] > 1500:
                st.prices.popleft()
    elif channel == "candle1m":
        sym = arg.get("instId", "").split("-")[0]
        if not sym:
            return
        for c in payload:
            if len(c) < 9:
                continue
            try:
                check_volume(sym, int(c[0]), float(c[7]), c[8])
            except Exception as e:
                log(f"volume check error {sym}: {e}")
    elif channel == "liquidation-orders":
        watched = set(CFG["symbols"])
        for item in payload:
            sym = item.get("instId", "").split("-")[0]
            if sym not in watched:
                continue
            st = get_state(sym)
            if st.ct_val is None:
                continue
            for d in item.get("details", []):
                try:
                    sz = float(d["sz"])
                    bk_px = float(d["bkPx"])
                    usd = sz * st.ct_val * bk_px
                    is_long = d.get("side") == "sell"  # sell = long position liquidated
                    check_liquidation(sym, usd, is_long, bk_px)
                except Exception:
                    continue


async def price_eval_loop():
    while True:
        await asyncio.sleep(3)
        for sym in list(CFG["symbols"]):
            try:
                check_price(sym)
            except Exception as e:
                log(f"price check error {sym}: {e}")


async def heartbeat_loop():
    while True:
        await asyncio.sleep(60)
        parts = []
        for sym in CFG["symbols"]:
            st = get_state(sym)
            chg = st.change_pct(300)
            chg_s = f"{chg[0]:+.2f}%/5m" if chg else "n/a"
            avg = st.vol_avg()
            ratio = (st.cur_candle_vol / avg) if avg else 0
            lq, sq = st.liq_sum_5m()
            parts.append(f"{sym} {fmt_px(st.last_price or 0)} {chg_s} volx{ratio:.1f} liq5m {fmt_usd(lq + sq)}")
        log("HB " + " | ".join(parts))


# ---------------- Telegram menu ----------------

AWAITING_ADD = {"active": False}

def kb(rows):
    return {"inline_keyboard": rows}

def btn(text, data):
    return {"text": text, "callback_data": data}

def main_menu_kb():
    return kb([
        [btn("📋 监测列表", "menu:list"), btn("📊 实时状态", "menu:status")],
        [btn("➕ 添加币种", "menu:add"), btn("➖ 删除币种", "menu:del")],
        [btn("🔔 提醒开关", "menu:toggles"), btn("⚙️ 阈值设置", "menu:thresholds")],
    ])

def menu_text():
    th = CFG["thresholds"]
    return (
        "🛰 <b>加密货币实时异动监控</b>\n"
        f"监测中：<b>{'、'.join(CFG['symbols'])}</b>（OKX 永续，WebSocket 秒级）\n"
        f"价格：1m≥{th['price_1m_pct']}% / 5m≥{th['price_5m_pct']}% / 15m≥{th['price_15m_pct']}%\n"
        f"成交量：≥均量 {th['volume_multiple']} 倍 · 爆仓：单笔≥{fmt_usd(th['liq_single_usd'])} / 5分钟≥{fmt_usd(th['liq_cluster_usd'])}\n\n"
        "点下面按钮管理，或直接发命令：/add ETH、/del ETH、/set price5 1.5"
    )

def status_text():
    lines = ["📊 <b>实时状态</b>"]
    for sym in CFG["symbols"]:
        st = get_state(sym)
        c1 = st.change_pct(60)
        c5 = st.change_pct(300)
        avg = st.vol_avg()
        ratio = (st.cur_candle_vol / avg) if avg else 0
        lq, sq = st.liq_sum_5m()
        lines.append(
            f"\n<b>{sym}</b> {fmt_px(st.last_price or 0)}\n"
            f"1m {('%+.2f%%' % c1[0]) if c1 else '—'} · 5m {('%+.2f%%' % c5[0]) if c5 else '—'}\n"
            f"本分钟量比 {ratio:.1f}x · 近5m爆仓 {fmt_usd(lq + sq)}（多{fmt_usd(lq)}/空{fmt_usd(sq)}）"
        )
    lines.append(f"\n⏱ {now_cst()} · 数据源 OKX 永续 WS")
    return "\n".join(lines)

def toggles_kb():
    t = CFG["toggles"]
    mark = lambda on: "✅ 开" if on else "❌ 关"
    return kb([
        [btn(f"价格异动 {mark(t['price'])}", "tog:price")],
        [btn(f"成交量异动 {mark(t['volume'])}", "tog:volume")],
        [btn(f"爆仓提醒 {mark(t['liq'])}", "tog:liq")],
        [btn("⬅️ 返回主菜单", "menu:main")],
    ])

def thresholds_kb():
    th = CFG["thresholds"]
    return kb([
        [btn(f"价格5m {th['price_5m_pct']}%", "noop"),
         btn("1.0%", "th:p5:1.0"), btn("1.5%", "th:p5:1.5"), btn("2.0%", "th:p5:2.0")],
        [btn(f"量倍数 {th['volume_multiple']}x", "noop"),
         btn("2x", "th:vol:2"), btn("3x", "th:vol:3"), btn("5x", "th:vol:5")],
        [btn(f"爆仓5m {fmt_usd(th['liq_cluster_usd'])}", "noop"),
         btn("$1M", "th:liq:1000000"), btn("$2M", "th:liq:2000000"), btn("$5M", "th:liq:5000000")],
        [btn("⬅️ 返回主菜单", "menu:main")],
    ])

def add_kb():
    rows = []
    avail = [c for c in QUICK_COINS if c not in CFG["symbols"]]
    for i in range(0, len(avail), 4):
        rows.append([btn(c, f"add:{c}") for c in avail[i:i + 4]])
    rows.append([btn("✍️ 输入其他币种代码", "menu:input")])
    rows.append([btn("⬅️ 返回主菜单", "menu:main")])
    return kb(rows)

def del_kb():
    rows = [[btn(f"❌ {s}", f"del:{s}")] for s in CFG["symbols"]]
    rows.append([btn("⬅️ 返回主菜单", "menu:main")])
    return kb(rows)


def schedule_symbol_apply():
    if LOOP:
        asyncio.run_coroutine_threadsafe(apply_symbol_changes(), LOOP)


def do_add_symbol(sym, notify=True):
    sym = sym.upper().strip().replace("USDT", "").replace("-USDT-SWAP", "").replace("/", "")
    if not sym.isalnum() or len(sym) > 12:
        return f"⚠️ 代码格式不对：{sym}"
    with CFG_LOCK:
        if sym in CFG["symbols"]:
            return f"{sym} 已经在监测列表里了"
    if LOOP:
        ok = asyncio.run_coroutine_threadsafe(_validate_and_bootstrap(sym), LOOP).result(timeout=30)
    else:
        ok = False
    if not ok:
        return f"⚠️ OKX 永续上没找到 {sym}-USDT-SWAP，这个币可能没有永续合约"
    with CFG_LOCK:
        CFG["symbols"].append(sym)
        save_config(CFG)
    schedule_symbol_apply()
    if notify:
        log(f"symbol added: {sym}")
    return f"✅ 已添加 <b>{sym}</b>，开始实时监测（价格/成交量/爆仓）\n当前列表：{'、'.join(CFG['symbols'])}"


async def _validate_and_bootstrap(sym):
    loop = asyncio.get_running_loop()
    ok = await loop.run_in_executor(None, validate_symbol, sym)
    if ok:
        await loop.run_in_executor(None, bootstrap_symbol, sym)
    return ok


def do_del_symbol(sym):
    with CFG_LOCK:
        if sym not in CFG["symbols"]:
            return f"{sym} 不在监测列表里"
        if len(CFG["symbols"]) <= 1:
            return "⚠️ 至少保留一个监测币种，先添加新的再删这个"
        CFG["symbols"].remove(sym)
        save_config(CFG)
    STATES.pop(sym, None)
    schedule_symbol_apply()
    log(f"symbol removed: {sym}")
    return f"🗑 已停止监测 <b>{sym}</b>\n当前列表：{'、'.join(CFG['symbols'])}"


SET_KEYS = {
    "price1": ("price_1m_pct", "价格1分钟阈值", "%"),
    "price5": ("price_5m_pct", "价格5分钟阈值", "%"),
    "price15": ("price_15m_pct", "价格15分钟阈值", "%"),
    "vol": ("volume_multiple", "成交量倍数阈值", "x"),
    "liq1": ("liq_single_usd", "单笔爆仓阈值", " USD"),
    "liq5": ("liq_cluster_usd", "5分钟爆仓阈值", " USD"),
}

def do_set(argstr):
    parts = argstr.split()
    if len(parts) != 2 or parts[0].lower() not in SET_KEYS:
        return ("用法：/set price1 0.6 · /set price5 1.2 · /set price15 2.0\n"
                "/set vol 3 · /set liq1 500000 · /set liq5 2000000（爆仓单位 USD）")
    key, label, unit = SET_KEYS[parts[0].lower()]
    try:
        val = float(parts[1])
        assert val > 0
    except Exception:
        return "⚠️ 数值不对，要正数"
    with CFG_LOCK:
        CFG["thresholds"][key] = val
        save_config(CFG)
    return f"✅ {label} 已设为 {val}{unit}"


def handle_command(text):
    t = text.strip()
    low = t.lower()
    if low.startswith("/start") or low.startswith("/menu") or low.startswith("/help"):
        tg_send(menu_text(), main_menu_kb())
    elif low.startswith("/list"):
        tg_send(f"📋 <b>监测列表</b>：{'、'.join(CFG['symbols'])}\n（默认 BTC，可用 /add 代码 添加）", main_menu_kb())
    elif low.startswith("/status"):
        tg_send(status_text(), main_menu_kb())
    elif low.startswith("/add"):
        parts = t.split()
        if len(parts) == 2:
            tg_send(do_add_symbol(parts[1]))
        else:
            AWAITING_ADD["active"] = True
            tg_send("发我币种代码就行，比如 ETH、SOL、SUI（OKX 永续）", add_kb())
    elif low.startswith("/del") or low.startswith("/remove"):
        parts = t.split()
        if len(parts) == 2:
            tg_send(do_del_symbol(parts[1].upper()))
        else:
            tg_send("点要删除的币种：", del_kb())
    elif low.startswith("/set"):
        tg_send(do_set(t[4:].strip()))
    elif AWAITING_ADD["active"]:
        AWAITING_ADD["active"] = False
        tg_send(do_add_symbol(t))
    else:
        tg_send("没认出这个命令。发 /menu 打开菜单，或 /add ETH 添加币种。")


def handle_callback(cb):
    data = cb.get("data", "")
    msg = cb.get("message", {})
    chat_id = str(msg.get("chat", {}).get("id", ""))
    mid = msg.get("message_id")
    if chat_id != CHAT_ID:
        return
    tg_post("answerCallbackQuery", {"callback_query_id": cb["id"]})

    def edit(text, markup=None):
        payload = {"chat_id": CHAT_ID, "message_id": mid, "text": text, "parse_mode": "HTML"}
        if markup:
            payload["reply_markup"] = markup
        tg_post("editMessageText", payload)

    if data == "menu:main":
        edit(menu_text(), main_menu_kb())
    elif data == "menu:list":
        edit(f"📋 <b>监测列表</b>：{'、'.join(CFG['symbols'])}", main_menu_kb())
    elif data == "menu:status":
        edit(status_text(), main_menu_kb())
    elif data == "menu:add":
        edit("➕ 点常用币直接添加，或选输入代码：\n当前：" + "、".join(CFG["symbols"]), add_kb())
    elif data == "menu:input":
        AWAITING_ADD["active"] = True
        tg_send("发我币种代码就行，比如 ETH、SOL、SUI（OKX 永续）")
    elif data == "menu:del":
        edit("➖ 点要删除的币种：", del_kb())
    elif data == "menu:toggles":
        edit("🔔 点开关切换提醒类型：", toggles_kb())
    elif data == "menu:thresholds":
        edit("⚙️ 点预设值直接改阈值，精细值用 /set（如 /set price5 1.5）：", thresholds_kb())
    elif data.startswith("add:"):
        res = do_add_symbol(data[4:])
        edit(res, main_menu_kb())
    elif data.startswith("del:"):
        res = do_del_symbol(data[4:])
        edit(res, main_menu_kb())
    elif data.startswith("tog:"):
        key = data[4:]
        with CFG_LOCK:
            CFG["toggles"][key] = not CFG["toggles"].get(key, True)
            save_config(CFG)
        edit("🔔 点开关切换提醒类型：", toggles_kb())
    elif data.startswith("th:"):
        _, which, val = data.split(":")
        key = {"p5": "price_5m_pct", "vol": "volume_multiple", "liq": "liq_cluster_usd"}[which]
        with CFG_LOCK:
            CFG["thresholds"][key] = float(val)
            save_config(CFG)
        edit("⚙️ 已更新。点预设值直接改阈值，精细值用 /set：", thresholds_kb())


def tg_poll_loop():
    tg_post("setMyCommands", {"commands": [
        {"command": "menu", "description": "打开监测菜单"},
        {"command": "status", "description": "实时状态"},
        {"command": "list", "description": "监测币种列表"},
        {"command": "add", "description": "添加监测币种，如 /add ETH"},
        {"command": "del", "description": "删除监测币种，如 /del ETH"},
        {"command": "set", "description": "改阈值，如 /set price5 1.5"},
    ]})
    offset = int(CFG.get("tg_offset", 0))
    log("TG menu polling started")
    while True:
        try:
            r = requests.get(f"{TG_API}/getUpdates",
                             params={"offset": offset, "timeout": 30,
                                     "allowed_updates": json.dumps(["message", "callback_query"])},
                             timeout=40)
            data = r.json()
            if not data.get("ok"):
                time.sleep(3)
                continue
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                with CFG_LOCK:
                    CFG["tg_offset"] = offset
                    save_config(CFG)
                try:
                    if "callback_query" in upd:
                        handle_callback(upd["callback_query"])
                    elif "message" in upd:
                        m = upd["message"]
                        if str(m.get("chat", {}).get("id", "")) != CHAT_ID:
                            continue
                        if m.get("text"):
                            handle_command(m["text"])
                except Exception as e:
                    log(f"TG update handling error: {e}")
        except Exception as e:
            log(f"TG poll error: {e}")
            time.sleep(5)


# ---------------- main ----------------

async def amain():
    global LOOP, FEEDS
    LOOP = asyncio.get_running_loop()
    if not BOT_TOKEN or not CHAT_ID:
        log("FATAL: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        sys.exit(1)
    for sym in CFG["symbols"]:
        await LOOP.run_in_executor(None, bootstrap_symbol, sym)
    FEEDS = [Feed(WS_PUBLIC, "public"), Feed(WS_BUSINESS, "business")]
    threading.Thread(target=tg_poll_loop, daemon=True).start()
    th = CFG["thresholds"]
    tg_send(
        "✅ <b>实时异动监控已启动</b>\n"
        f"监测：<b>{'、'.join(CFG['symbols'])}</b>（默认 BTC）· 数据源 OKX 永续 WebSocket，秒级实时，不是快照\n"
        f"🔻🚀 价格：1m≥{th['price_1m_pct']}% / 5m≥{th['price_5m_pct']}% / 15m≥{th['price_15m_pct']}%\n"
        f"📊 成交量：本分钟 ≥ 平时每分钟量（近1h中位数） {th['volume_multiple']} 倍\n"
        f"💥 爆仓：单笔≥{fmt_usd(th['liq_single_usd'])} 或 5分钟累计≥{fmt_usd(th['liq_cluster_usd'])}\n"
        "发 /menu 管理监测币种和阈值，触发即推，秒级送达。",
        main_menu_kb(),
    )
    log(f"monitor started: symbols={CFG['symbols']} thresholds={CFG['thresholds']}")
    await asyncio.gather(
        FEEDS[0].run(), FEEDS[1].run(), price_eval_loop(), heartbeat_loop(),
    )


if __name__ == "__main__":
    asyncio.run(amain())
