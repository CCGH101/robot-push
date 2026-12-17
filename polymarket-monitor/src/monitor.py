#!/usr/bin/env python3
"""Polymarket monitor: breaking movers + volume spikes + new markets (instant
push) and a daily 08:00 digest (hot Top 10 + settling-today), via Telegram.

Rules (set with Thomas, 2026-11-16; dedup + sports revised 2026-12-15):
- Instant push only for markets that are NOT about to settle: current price
  must be within 5%-95%. Near-settled moves are settlement mechanics, not news.
- Same-day-expiry / recurring / weather markets are excluded from instant
  push; high-volume settling events go into the daily digest's settling
  section instead.
- Sports markets are excluded from ALL pushes — instant, new-market, daily
  hot Top 10 and settling alike (user, 2026-12-15: 体育事件不推). This
  covers the official "sports" category tag plus league/sport sub-tags
  (nba, nfl, soccer, tennis, esports, ...), so championship futures and
  season-long markets are cut too, not just single games ("games" tag).
- Entertainment / culture markets (official category tag "pop-culture"
  plus its sub-tags: celebrities, movies, tv, music, awards, gaming, ...)
  are excluded from ALL pushes — instant, new-market, daily hot Top 10
  and settling sections alike (Anthony, 2026-11-20: 娱乐类不推砍掉).
- Movers: 24h volume >= $20k and (|1d change| >= 10pt or |1h change| >= 3pt).
- Volume spikes: 24h volume >= $100k even if price has barely moved (top 3).
- New markets: genuinely new events (not recurring / hide-from-new / sports /
  weather), announced once.
- Dedup (user, 2026-12-15: 重复事件短时间不推，变动到上次的 1.5 倍
  时可以推): three cooldown layers — per-market 12h (movers) / 24h
  (volume spikes); per-event 12h — once any sub-market of an event
  pushes, the whole event is muted; per-family 6h — near-duplicate
  events whose slugs differ only by date/number tokens (e.g.
  ceasefire-through-Dec-15 vs -Dec-18) mute each other. Inside a
  window a repeat pushes ONLY on a 1.5x breakthrough: a mover's
  movement (max of |1d|, |1h| change) must reach 1.5x the movement
  recorded at the last push (plus >=3pt of fresh price displacement
  on the same market), a spike's 24h volume must reach 1.5x the last
  alerted volume. Each breakthrough raises the bar for the next one.
  After the window, normal. Within one scan, movers/spikes/new
  collapse to the strongest one per event+family, and one instant
  message batches at most 6 movers + 2 spikes + 2 new so a busy scan
  lands as one message instead of a drip of follow-ups.
- Daily digest at 08:00 CST: hot events Top 10 by 24h volume (sports and
  entertainment excluded) + settling events (ending -12h..+36h, event 24h
  vol >= $250k, sports excluded).

Data source: Gamma API (https://gamma-api.polymarket.com), no key needed.
Stdlib only. Telegram credentials come from ../.env (never committed).
Market titles/questions/outcomes are pushed in Chinese: Gamma locale=zh
covers most, residual English is batch-translated via AMD Token Factory
(cached in state zh_cache, fail-open) before pushing — user rule
2026-12-14 (all TG push projects translate to Chinese first).
"""
import gzip
import http.client
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from .common import (now_cst, log, load_env, tg_html,
                     analyze_market_impact,
                     translate_amd_batch)

CST = timezone(timedelta(hours=8))
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(BASE, "data", "state.json")
GAMMA = "https://gamma-api.polymarket.com"
POLL_SECONDS = 300
FETCH_PAGES = 4  # 4 x 50 = top 200 events by 24h volume

# Entertainment / culture (Anthony, 2026-11-20: 娱乐类不推，全部砍掉).
# Polymarket's official culture category tag is "pop-culture" (label
# "Culture" / 文化) — every entertainment event in a live top-500 scan
# carried it; the sub-tags are belt-and-braces in case the parent tag is
# ever dropped from an event.
ENTERTAINMENT_TAG_SLUGS = {
    "pop-culture", "entertainment", "celebrities", "movies", "tv",
    "music", "awards", "oscars", "gaming", "video-games", "youtube",
    "twitch", "streamer", "live-streams", "box-office",
}
# Sports (user, 2026-12-15: 体育事件不推 — all sports, not just single
# games). The official category tag is "sports"; a live top-200 scan on
# 2026-12-15 showed every sports event carrying it (52/52, esports
# included). The league/sport sub-tags are belt-and-braces in case the
# parent tag is ever dropped. Tag comparison is case-insensitive
# (Gamma ships e.g. "EPL" uppercase).
SPORTS_TAG_SLUGS = {
    "sports", "games", "esports", "basketball", "nba", "nba-finals",
    "wnba", "ncaa", "ncaa-basketball", "college-basketball", "euroleague",
    "football", "nfl", "super-bowl", "college-football", "cfb", "cfp",
    "soccer", "epl", "premier-league", "ucl", "champions-league", "uel",
    "europa-league", "europa-conference-league", "la-liga", "serie-a",
    "bundesliga", "ligue-1", "mls", "fifa", "world-cup", "copa-america",
    "copa-del-rey", "saudi-professional-league", "primeira-liga",
    "hockey", "nhl", "stanley-cup", "baseball", "mlb", "tennis",
    "atp", "wta", "golf", "pga", "mma", "ufc", "boxing", "f1",
    "formula-1", "racing", "nascar", "cricket", "rugby", "olympics",
    "counter-strike-2", "dota-2", "league-of-legends", "valorant",
    "props", "player-props", "exact-score", "correct-score",
}
EXCLUDE_TAG_SLUGS = {"weather", "recurring", "hide-from-new",
                     "up-or-down"} | ENTERTAINMENT_TAG_SLUGS | SPORTS_TAG_SLUGS
MOVER_MIN_V24 = 20_000
MOVER_D1 = 0.10
MOVER_H1 = 0.03
SPIKE_MIN_V24 = 100_000
SETTLE_MIN_EVENT_V24 = 250_000
# Dedup cooldowns (user, 2026-12-15): inside a window a repeat
# pushes only on a REALERT_FACTOR breakthrough vs the last push.
# Tune here; state keys are m:/s:/e:/f: prefixed.
ALERT_COOLDOWN_H = 12       # per market slug, movers
SPIKE_COOLDOWN_H = 24       # per market slug, volume spikes
EVENT_COOLDOWN_H = 12       # per event slug, all instant sections
FAMILY_COOLDOWN_H = 6       # per date-stripped event family
REALERT_FACTOR = 1.5        # movement/volume must reach 1.5x last push
REALERT_MIN_DISPLACEMENT = 0.03  # movers: +>=3pt fresh move on same market
MAX_MOVERS_PER_MSG = 6
MAX_SPIKES_PER_MSG = 2
MAX_NEW_PER_MSG = 2


def http_get_json(url, timeout=25, retries=3):
    # Local patch (2026-11-17, not in upstream repo): Gamma's /events
    # pages are ~12 MB uncompressed and the egress proxy intermittently
    # truncates them mid-stream (http.client.IncompleteRead), which
    # failed 3 consecutive scans 14:37-14:47 CST. Ask for gzip (~1.1 MB
    # per page, 10x smaller) and retry truncated reads.
    headers = {"User-Agent": "Mozilla/5.0 polymarket-monitor",
               "Accept-Encoding": "gzip"}
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except (http.client.IncompleteRead, urllib.error.URLError,
                OSError, ValueError) as exc:
            last_exc = exc
            log(f"WARNING: fetch attempt {attempt}/{retries} failed: {exc}")
            if attempt < retries:
                time.sleep(2 * attempt)
    raise last_exc


def fetch_events():
    events = []
    for page in range(FETCH_PAGES):
        # locale=zh: Gamma returns Polymarket's official Chinese event
        # titles, market questions and outcomes. Slugs/ids are unaffected,
        # so dedup state stays valid across the language switch.
        url = (f"{GAMMA}/events?limit=50&offset={page * 50}"
               f"&active=true&closed=false&order=volume24hr&ascending=false&locale=zh")
        events.extend(http_get_json(url))
    return events


def parse_prices(m):
    try:
        op = json.loads(m.get("outcomePrices") or "[]")
        cur = float(op[0]) if op else None
    except (ValueError, TypeError):
        cur = None
    try:
        outs = json.loads(m.get("outcomes") or "[]")
    except (ValueError, TypeError):
        outs = []
    return cur, (outs[0] if outs else "Yes")


def event_tags(e):
    return [(t.get("slug") or "").lower() for t in (e.get("tags") or [])]


def flatten(events):
    rows = []
    for e in events:
        tags = event_tags(e)
        for m in e.get("markets") or []:
            if m.get("closed"):
                continue
            cur, out0 = parse_prices(m)
            rows.append({
                "event": e.get("title"), "eslug": e.get("slug"), "tags": tags,
                "q": m.get("question"), "slug": m.get("slug"), "cur": cur, "out0": out0,
                "h1": m.get("oneHourPriceChange"), "d1": m.get("oneDayPriceChange"),
                "v24": float(m.get("volume24hr") or 0),
                "ev24": float(e.get("volume24hr") or 0),
                "end": m.get("endDate"),
            })
    return rows


def _tagset(tags):
    return {(t or "").lower() for t in (tags or [])}


def is_excluded(tags):
    return bool(EXCLUDE_TAG_SLUGS.intersection(_tagset(tags)))


def is_entertainment(tags):
    return bool(ENTERTAINMENT_TAG_SLUGS.intersection(_tagset(tags)))


def is_sports(tags):
    return bool(SPORTS_TAG_SLUGS.intersection(_tagset(tags)))


_MONTH_TOKENS = {"january", "february", "march", "april", "may", "june",
                 "july", "august", "september", "october", "november",
                 "december", "jan", "feb", "mar", "apr", "jun", "jul",
                 "aug", "sep", "sept", "oct", "nov", "dec"}


def family_key(eslug):
    """Near-duplicate family of an event slug: date/number/id tokens
    stripped, so series variants (ceasefire-through-Dec-15 vs -Dec-18,
    fed-rate-cut-by-629 vs -by-630) share one key while genuinely
    different subjects (different name/topic tokens) stay apart."""
    toks = []
    for tok in (eslug or "").lower().split("-"):
        if not tok or tok in _MONTH_TOKENS:
            continue
        if tok.isdigit() or re.fullmatch(r"\d{4,}", tok):
            continue
        if re.fullmatch(r"(19|20)\d\d", tok):
            continue
        toks.append(tok)
    return "-".join(toks) or (eslug or "")


def collapse_rows(rows):
    """Keep the strongest row per event, then per family. Input must
    already be sorted strongest-first (find_movers / find_spikes do)."""
    out, seen_events, seen_families = [], set(), set()
    for r in rows:
        fam = family_key(r.get("eslug"))
        if r.get("eslug") in seen_events or fam in seen_families:
            continue
        seen_events.add(r.get("eslug"))
        seen_families.add(fam)
        out.append(r)
    return out


def ends_within_24h(end_str):
    if not end_str:
        return False
    try:
        edt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
    except ValueError:
        return False
    # Only "about to expire" counts: an end date already in the past means the
    # market is still open pending resolution (e.g. Sweden PM after election
    # day) and its moves are still news, not settlement mechanics.
    delta = (edt - datetime.now(timezone.utc)).total_seconds()
    return 0 <= delta < 24 * 3600


def find_movers(rows):
    out = []
    for r in rows:
        if is_excluded(r["tags"]) or r["cur"] is None:
            continue
        if not (0.05 <= r["cur"] <= 0.95) or r["v24"] < MOVER_MIN_V24:
            continue
        if ends_within_24h(r["end"]):
            continue
        if (r["d1"] is not None and abs(r["d1"]) >= MOVER_D1) or \
           (r["h1"] is not None and abs(r["h1"]) >= MOVER_H1):
            out.append(r)
    out.sort(key=lambda x: max(abs(x["d1"] or 0), abs(x["h1"] or 0)), reverse=True)
    return out


def find_spikes(rows, mover_slugs):
    out = [r for r in rows
           if not is_excluded(r["tags"]) and r["cur"] is not None
           and 0.05 <= r["cur"] <= 0.95 and r["v24"] >= SPIKE_MIN_V24
           and r["slug"] not in mover_slugs and not ends_within_24h(r["end"])]
    out.sort(key=lambda x: x["v24"], reverse=True)
    return out[:3]


def find_new_events(events, known_ids):
    out = []
    for e in events:
        if is_excluded(event_tags(e)):  # sports/entertainment cut here too
            continue
        if str(e.get("id")) not in known_ids:
            out.append(e)
    return out


def hot_top(events, n=10):
    out = []
    for e in events:
        tags = event_tags(e)
        if is_sports(tags):  # all sports excluded from the digest
            continue
        if is_entertainment(tags):  # entertainment cut from the digest too
            continue
        out.append(e)
        if len(out) >= n:
            break
    return out


def settling(events):
    now = datetime.now(timezone.utc)
    out = []
    for e in events:
        tags = event_tags(e)
        if is_entertainment(tags):  # entertainment cut from settling too
            continue
        if is_sports(tags):  # sports cut from settling too
            continue
        end = e.get("endDate")
        if not end:
            continue
        try:
            edt = datetime.fromisoformat(end.replace("Z", "+00:00"))
        except ValueError:
            continue
        delta_h = (edt - now).total_seconds() / 3600
        if -12 <= delta_h <= 36 and float(e.get("volume24hr") or 0) >= SETTLE_MIN_EVENT_V24:
            lead = None
            for m in e.get("markets") or []:
                cur, out0 = parse_prices(m)
                if cur is not None and (cur >= 0.95 or cur <= 0.05):
                    lead = (m.get("question"), out0, cur)
                    break
            out.append((float(e.get("volume24hr") or 0), e, delta_h, lead))
    out.sort(key=lambda x: x[0], reverse=True)
    return out[:5]


def fmt_money(v):
    return f"${v:,.0f}"


def fmt_pt(x):
    return f"{(x or 0) * 100:+.1f}"


def event_url(slug):
    return f"https://polymarket.com/zh/event/{slug}"


# --- Chinese translation of market texts (user rule 2026-12-14: every
# TG push project API-translates to Chinese before pushing). Gamma
# locale=zh already returns official Chinese for most titles/questions
# (verified 2026-12-14: 59/60 titles, 50/60 questions), so only the
# residual English strings go to AMD Token Factory, batched into one
# call per message and cached in state (zh_cache) so a title that
# recurs across scans is never re-translated. Fail-open: AMD down ->
# original text pushed, never blocks.
OUTCOME_ZH = {"Yes": "是", "No": "否", "Up": "涨", "Down": "跌",
              "Over": "高于", "Under": "低于", "Draw": "平局",
              "Tie": "平局", "Home": "主队", "Away": "客队"}
ZH_CACHE_MAX = 600


def _is_zh(t):
    cjk = len(re.findall(r"[一-鿿]", t or ""))
    return cjk >= 2 and cjk / max(len(t or ""), 1) >= 0.3


def translate_market_texts(texts, env, state):
    """{original: chinese} for every string in `texts`. Already-
    Chinese strings (Gamma locale=zh), single-word proper names and
    known outcomes never reach the API."""
    out = {}
    cache = state.setdefault("zh_cache", {}) if state is not None else {}
    todo = []
    for t in texts:
        if not t or t in out:
            continue
        if t in OUTCOME_ZH:
            out[t] = OUTCOME_ZH[t]
        elif _is_zh(t) or len(re.findall(r"[A-Za-z]{2,}", t)) < 2:
            out[t] = t
        elif t in cache:
            out[t] = cache[t]
        else:
            out[t] = t  # fail-open default, replaced on success
            todo.append(t)
    if todo:
        zh = translate_amd_batch(todo, env, style="market")
        if zh is None:
            log(f"WARNING: market-title translation unavailable, "
                f"pushing {len(todo)} English original(s)")
        else:
            for orig, tr in zip(todo, zh):
                if tr and tr != orig:
                    out[orig] = tr
                    cache[orig] = tr
            while len(cache) > ZH_CACHE_MAX:
                cache.pop(next(iter(cache)))
    return out


def build_alert_message(movers, spikes, new_events, env=None, state=None):
    movers = movers[:MAX_MOVERS_PER_MSG]
    spikes = list(spikes)[:MAX_SPIKES_PER_MSG]
    new_events = new_events[:MAX_NEW_PER_MSG]
    texts = []
    for r in movers + spikes:
        texts += [r["q"], r["out0"]]
    for e in new_events:
        texts.append(e.get("title"))
    zh = translate_market_texts(texts, env, state)
    lines = [f"🚨 Polymarket 突发异动 · {now_cst().strftime('%m月%d日 %H:%M')}"]
    if movers:
        lines.append("\n【概率异动】")
        for r in movers:
            lines.append(
                f"• {zh.get(r['q'], r['q'])}\n  {zh.get(r['out0'], r['out0'])} {r['cur'] * 100:.1f}% | 1h {fmt_pt(r['h1'])}点 | "
                f"1d {fmt_pt(r['d1'])}点 | 24h量 {fmt_money(r['v24'])}\n  {event_url(r['eslug'])}")
    if spikes:
        lines.append("\n【成交量异动 · 价未大动】")
        for r in spikes:
            lines.append(
                f"• {zh.get(r['q'], r['q'])}\n  {r['cur'] * 100:.1f}% | 1d {fmt_pt(r['d1'])}点 | "
                f"24h量 {fmt_money(r['v24'])}\n  {event_url(r['eslug'])}")
    if new_events:
        lines.append("\n【新开市场】")
        for e in new_events:
            lines.append(f"• {zh.get(e.get('title'), e.get('title'))}\n  {event_url(e.get('slug'))}")
    return "\n".join(lines)


def build_digest(events, env=None, state=None):
    hot_rows = []
    for e in hot_top(events):
        lead_q = lead_out = None
        lead_cur = None
        ms = e.get("markets") or []
        if ms:
            # Lead with the frontrunner (highest probability), not the most
            # traded sub-market, which is often a junk longshot.
            scored = [(parse_prices(m)[0], m) for m in ms]
            scored = [(c, m) for c, m in scored if c is not None]
            best = max(scored, key=lambda x: x[0])[1] if scored else ms[0]
            cur, out0 = parse_prices(best)
            if cur is not None:
                lead_q, lead_out, lead_cur = best.get("question"), out0, cur
        hot_rows.append((e, lead_q, lead_out, lead_cur))
    st = settling(events)
    texts = []
    for e, lead_q, lead_out, _c in hot_rows:
        texts += [e.get("title"), lead_q, lead_out]
    for _v, e, _d, lead in st:
        texts.append(e.get("title"))
        if lead:
            texts += [lead[0], lead[1]]
    zh = translate_market_texts(texts, env, state)
    lines = [f"☀️ Polymarket 每日热门 · {now_cst().strftime('%m月%d日')}"]
    lines.append("\n【热门 Top 10 · 按24h成交量，已去体育/娱乐】")
    for i, (e, lead_q, lead_out, lead_cur) in enumerate(hot_rows, 1):
        lead_txt = ""
        if lead_cur is not None:
            lead_txt = (f" | {zh.get(lead_q, lead_q)} → "
                        f"{zh.get(lead_out, lead_out)} {lead_cur * 100:.1f}%")
        lines.append(f"{i}. {zh.get(e.get('title'), e.get('title'))} — 24h量 {fmt_money(float(e.get('volume24hr') or 0))}{lead_txt}")
        lines.append(f"   {event_url(e.get('slug'))}")
    if st:
        lines.append("\n【今日定局 · 当天到期大盘】")
        for v, e, delta_h, lead in st:
            when = "已到期" if delta_h < 0 else f"约{delta_h:.0f}h后到期"
            lead_txt = (f" | {zh.get(lead[0], lead[0])} → {zh.get(lead[1], lead[1])} {lead[2] * 100:.0f}%"
                        if lead else "")
            lines.append(f"• {zh.get(e.get('title'), e.get('title'))} — 24h量 {fmt_money(v)}，{when}{lead_txt}")
    return "\n".join(lines)


def load_state():
    if os.path.exists(STATE_PATH):
        try:
            return json.load(open(STATE_PATH, encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"alerted": {}, "known_event_ids": [], "last_digest_date": "", "seeded": False}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def send_telegram(env, text, dry_run=False):
    if dry_run:
        log("DRY-RUN message:\n" + text)
        return True
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log("ERROR: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing in .env")
        return False
    body = json.dumps({"chat_id": chat_id,
                       "text": tg_html(text[:3600]),
                       "parse_mode": "HTML",
                       "disable_web_page_preview": True}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            status = r.status
            try:
                resp = json.load(r)
            except Exception:
                # Local patch (2026-11-17, not in upstream repo): Telegram
                # accepted the request and sent response headers, but the
                # body could not be read (RemoteDisconnected via the egress
                # proxy when running under systemd). In observed cases the
                # message WAS delivered; treating this as a failure made
                # run_once abort before save_state(), so the same message
                # was re-sent every poll cycle. Assume delivered instead.
                log(f"WARNING: telegram response body unreadable "
                    f"(status {status}); assuming delivered to avoid duplicates")
                return True
        ok = bool(resp.get("ok"))
        log(f"telegram send ok={ok} message_id={(resp.get('result') or {}).get('message_id')}")
        return ok
    except http.client.RemoteDisconnected:
        # Local patch (2026-11-17, not in upstream repo): urlopen's
        # getresponse() re-raises this raw (it is not a URLError). Observed
        # under systemd via the egress proxy: the POST reaches Telegram and
        # the message is delivered, but the response is lost. Returning
        # False / propagating aborted run_once before save_state(), which
        # re-sent the same message every poll cycle. Assume delivered.
        log("WARNING: telegram response lost (RemoteDisconnected); "
            "assuming delivered to avoid duplicates")
        return True
    except urllib.error.HTTPError as exc:
        log(f"WARNING: telegram HTML send HTTP {exc.code}; "
            f"retrying plain")
        try:
            plain = json.dumps({"chat_id": chat_id,
                                "text": text[:4000],
                                "disable_web_page_preview": True}
                               ).encode("utf-8")
            req2 = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=plain,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req2, timeout=20) as r2:
                resp2 = json.load(r2)
            ok2 = bool(resp2.get("ok"))
            log(f"telegram plain retry ok={ok2}")
            return ok2
        except Exception as exc2:
            log(f"ERROR: telegram plain retry failed: {exc2}")
            return False
    except (urllib.error.URLError, ValueError, OSError,
            http.client.HTTPException) as exc:
        log(f"ERROR: telegram send failed: {exc}")
        return False


def due_for_alert(state, key, cooldown_h):
    """Plain cooldown expiry (used for new-market announcements, which
    have no movement to break through with)."""
    rec = (state.get("alerted") or {}).get(key)
    if not rec:
        return True
    return (time.time() - rec.get("ts", 0)) / 3600 >= cooldown_h


def movement(r):
    """A mover's movement magnitude in probability points: the larger
    of its |1d| and |1h| changes — the same quantity find_movers
    ranks by."""
    return max(abs(r.get("d1") or 0), abs(r.get("h1") or 0))


def layer_pass(state, key, cooldown_h, r, kind, same_market=False):
    """One dedup layer: passes when the window expired, or on a
    REALERT_FACTOR breakthrough vs the movement/volume recorded at
    the last push (user, 2026-12-15: 变动是上次的 1.5 倍时可以推).
    Legacy records without a recorded movement cannot prove a
    breakthrough, so they block until the window expires."""
    rec = (state.get("alerted") or {}).get(key)
    if not rec:
        return True
    if (time.time() - rec.get("ts", 0)) / 3600 >= cooldown_h:
        return True
    if kind == "spike":
        last_v = rec.get("v24", rec.get("metric"))
        return last_v is not None and \
            r["v24"] + 1e-9 >= REALERT_FACTOR * last_v
    last_move = rec.get("move")
    if last_move is None or \
            movement(r) + 1e-9 < REALERT_FACTOR * last_move:
        return False
    if same_market:
        last_price = rec.get("price")
        if last_price is not None and \
                abs(r["cur"] - last_price) < REALERT_MIN_DISPLACEMENT:
            return False  # metric grew on baseline shift, price barely moved
    return True


def row_is_fresh(state, r, kind, market_cooldown_h):
    """A mover/spike row pushes only if its market, its event and its
    near-duplicate family each pass (expired or 1.5x breakthrough).
    The event/family records carry both move and v24, so a spike push
    also gates the same event's later mover alerts (and vice versa)."""
    prefix = "m:" if kind == "mover" else "s:"
    return (layer_pass(state, prefix + r["slug"], market_cooldown_h, r,
                       kind, same_market=True)
            and layer_pass(state, "e:" + (r.get("eslug") or ""),
                           EVENT_COOLDOWN_H, r, kind)
            and layer_pass(state, "f:" + family_key(r.get("eslug")),
                           FAMILY_COOLDOWN_H, r, kind))


def seed_event_cooldowns(state, rows):
    """Migration: pre-2026-12-15 state only has per-market m:/s: keys.
    Derive e:/f: cooldowns from them via the current rows so the first
    scan after deploy does not re-push events pushed minutes earlier."""
    alerted = state.setdefault("alerted", {})
    for r in rows:
        ts = 0
        v24 = None
        for prefix in ("m:", "s:"):
            rec = alerted.get(prefix + r["slug"])
            if rec:
                ts = max(ts, rec.get("ts", 0))
                if prefix == "s:":
                    v24 = rec.get("v24", rec.get("metric"))
                if rec.get("move") is None:
                    # Backfill the 1.5x baseline from the current row:
                    # legacy records predate movement tracking, and the
                    # movement minutes after the last push is a close,
                    # slightly conservative proxy for its baseline.
                    rec["move"] = movement(r)
                    rec.setdefault("v24", r["v24"])
        if not ts:
            continue
        for key in ("e:" + (r.get("eslug") or ""),
                    "f:" + family_key(r.get("eslug"))):
            rec = alerted.get(key)
            if rec is None or rec.get("ts", 0) < ts:
                alerted[key] = {"ts": ts, "move": movement(r),
                                "v24": v24 or r["v24"], "price": r["cur"]}
            elif rec.get("move") is None:
                rec["move"] = movement(r)
                rec.setdefault("v24", v24 or r["v24"])
                rec.setdefault("price", r["cur"])


def prune_alerted(state, max_age_days=7):
    cutoff = time.time() - max_age_days * 86400
    alerted = state.get("alerted") or {}
    state["alerted"] = {k: v for k, v in alerted.items()
                        if v.get("ts", 0) >= cutoff}


def run_once(env, state, dry_run=False):
    events = fetch_events()
    rows = flatten(events)
    seed_event_cooldowns(state, rows)
    movers = find_movers(rows)
    mover_slugs = {r["slug"] for r in movers}
    spikes = find_spikes(rows, mover_slugs)
    # One row per event+family per scan: sibling sub-markets of the
    # same event (BTC dip 30k/35k/40k, AI-bubble variants, ...) must
    # not each become their own push now or on the next scan.
    movers = collapse_rows(movers)
    mover_eslugs = {r["eslug"] for r in movers}
    spikes = [r for r in collapse_rows(spikes)
              if r["eslug"] not in mover_eslugs]

    fresh_movers = [r for r in movers
                    if row_is_fresh(state, r, "mover", ALERT_COOLDOWN_H)]
    fresh_spikes = [r for r in spikes
                    if row_is_fresh(state, r, "spike", SPIKE_COOLDOWN_H)]
    suppressed = ([r["slug"] for r in movers if r not in fresh_movers]
                  + [r["slug"] for r in spikes if r not in fresh_spikes])
    if suppressed:
        log(f"dedup suppressed {len(suppressed)}: {', '.join(suppressed[:6])}")
    # Per-message caps pick the strongest rows; rows past the cap stay
    # unmuted and are re-evaluated next scan (they are distinct events,
    # not repeats of what was shown).
    fresh_movers = fresh_movers[:MAX_MOVERS_PER_MSG]
    fresh_spikes = fresh_spikes[:MAX_SPIKES_PER_MSG]

    known = set(state.get("known_event_ids") or [])
    new_events = []
    if state.get("seeded"):
        pushed_eslugs = ({r["eslug"] for r in fresh_movers}
                         | {r["eslug"] for r in fresh_spikes})
        seen_families = set()
        for e in find_new_events(events, known):
            fam = family_key(e.get("slug"))
            if e.get("slug") in pushed_eslugs or fam in seen_families:
                continue  # already in this message / same family twice
            if not (due_for_alert(state, "e:" + (e.get("slug") or ""),
                                  EVENT_COOLDOWN_H)
                    and due_for_alert(state, "f:" + fam,
                                      FAMILY_COOLDOWN_H)):
                continue  # same event/family pushed recently
            seen_families.add(fam)
            new_events.append(e)
    for e in events:
        known.add(str(e.get("id")))
    state["known_event_ids"] = sorted(known)[-3000:]
    state["seeded"] = True

    if fresh_movers or fresh_spikes or new_events:
        msg = build_alert_message(fresh_movers, fresh_spikes, new_events,
                                  env, state)
        if not dry_run:
            # AMD impact analysis, fail-open: a failed analysis leaves
            # the alert itself untouched and still pushed.
            analysis = analyze_market_impact(msg, env)
            if analysis:
                msg += "\n\n【市场影响分析】\n" + analysis
        if send_telegram(env, msg, dry_run=dry_run):
            ts = time.time()
            state.setdefault("alerted", {})
            for r in fresh_movers[:MAX_MOVERS_PER_MSG]:
                state["alerted"]["m:" + r["slug"]] = {
                    "price": r["cur"], "metric": r["cur"],
                    "move": movement(r), "v24": r["v24"], "ts": ts}
            for r in fresh_spikes[:MAX_SPIKES_PER_MSG]:
                state["alerted"]["s:" + r["slug"]] = {
                    "price": r["cur"], "metric": r["v24"],
                    "move": movement(r), "v24": r["v24"], "ts": ts}
            pushed = (fresh_movers[:MAX_MOVERS_PER_MSG]
                      + fresh_spikes[:MAX_SPIKES_PER_MSG])
            for r in pushed:
                # Event/family bars for the next 1.5x breakthrough:
                # this push's movement and volume become the baseline.
                rec = {"ts": ts, "move": movement(r), "v24": r["v24"],
                       "price": r["cur"]}
                state["alerted"]["e:" + (r.get("eslug") or "")] = rec
                state["alerted"]["f:" + family_key(r.get("eslug"))] = rec
            for e in new_events[:MAX_NEW_PER_MSG]:
                state["alerted"]["e:" + (e.get("slug") or "")] = {"ts": ts}
                state["alerted"]["f:" + family_key(e.get("slug"))] = {"ts": ts}
    else:
        log(f"scan ok: {len(events)} events, {len(movers)} movers, {len(spikes)} spikes - nothing new to push")
    prune_alerted(state)

    # Daily digest at/after 08:00 CST, once per day (catch-up on restart).
    today = now_cst().strftime("%Y-%m-%d")
    if now_cst().hour >= 8 and state.get("last_digest_date") != today:
        msg = build_digest(events, env, state)
        if not dry_run:
            analysis = analyze_market_impact(msg, env)
            if analysis:
                msg += "\n\n【市场影响分析】\n" + analysis
        if send_telegram(env, msg, dry_run=dry_run):
            state["last_digest_date"] = today
            log("daily digest sent")
    save_state(state)


def main():
    dry_run = "--dry-run" in sys.argv
    once = "--once" in sys.argv
    env = load_env(BASE)
    state = load_state()
    if once:
        run_once(env, state, dry_run=dry_run)
        return
    log(f"polymarket-monitor starting (poll {POLL_SECONDS}s, dry_run={dry_run})")
    while True:
        try:
            run_once(env, state, dry_run=dry_run)
        except Exception as exc:  # keep the loop alive; systemd restarts on hard exit anyway
            log(f"ERROR: scan failed: {exc}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
