#!/usr/bin/env python3
"""Polymarket monitor: breaking movers + volume spikes + new markets (instant
push) and a daily 08:00 digest (hot Top 10 + settling-today), via Telegram.

Rules (set with Thomas, 2026-11-16):
- Instant push only for markets that are NOT about to settle: current price
  must be within 5%-95%. Near-settled moves are settlement mechanics, not news.
- Same-day-expiry / recurring / weather / single-game markets are excluded
  from instant push; high-volume settling events go into the daily digest's
  settling section instead.
- Entertainment / culture markets (official category tag "pop-culture"
  plus its sub-tags: celebrities, movies, tv, music, awards, gaming, ...)
  are excluded from ALL pushes — instant, new-market, daily hot Top 10
  and settling sections alike (Anthony, 2026-11-20: 娱乐类不推砍掉).
- Movers: 24h volume >= $20k and (|1d change| >= 10pt or |1h change| >= 3pt).
- Volume spikes: 24h volume >= $100k even if price has barely moved (top 3).
- New markets: genuinely new events (not recurring / hide-from-new / games /
  weather), announced once.
- Dedup: per-market window 6h (movers) / 12h (volume spikes). Inside the
  window a repeat alert fires only on an upward breakthrough past the last
  alerted level (user rule 2026-11-30, same principle as the crypto monitor's
  volume escalation rule): movers need price >= last alerted price + 5pt,
  spikes need 24h volume > last alerted volume. After the window, normal.
- Daily digest at 08:00 CST: hot events Top 10 by 24h volume (single sports
  games excluded) + settling events (ending -12h..+36h, event 24h vol >= $250k).

Data source: Gamma API (https://gamma-api.polymarket.com), no key needed.
Stdlib only. Telegram credentials come from ../.env (never committed).
"""
import gzip
import http.client
import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from .common import now_cst, log, load_env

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
EXCLUDE_TAG_SLUGS = {"games", "weather", "recurring", "hide-from-new",
                     "up-or-down"} | ENTERTAINMENT_TAG_SLUGS
MOVER_MIN_V24 = 20_000
MOVER_D1 = 0.10
MOVER_H1 = 0.03
SPIKE_MIN_V24 = 100_000
SETTLE_MIN_EVENT_V24 = 250_000
ALERT_COOLDOWN_H = 6
SPIKE_COOLDOWN_H = 12
REALERT_MIN_MOVE = 0.05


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


def flatten(events):
    rows = []
    for e in events:
        tags = [t.get("slug") for t in (e.get("tags") or [])]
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


def is_excluded(tags):
    return bool(EXCLUDE_TAG_SLUGS.intersection(tags or []))


def is_entertainment(tags):
    return bool(ENTERTAINMENT_TAG_SLUGS.intersection(tags or []))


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
        tags = [t.get("slug") for t in (e.get("tags") or [])]
        if is_excluded(tags):
            continue
        if str(e.get("id")) not in known_ids:
            out.append(e)
    return out


def hot_top(events, n=10):
    out = []
    for e in events:
        tags = [t.get("slug") for t in (e.get("tags") or [])]
        if "games" in tags:  # single sports games excluded from the digest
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
        tags = [t.get("slug") for t in (e.get("tags") or [])]
        if is_entertainment(tags):  # entertainment cut from settling too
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


def build_alert_message(movers, spikes, new_events):
    lines = [f"🚨 Polymarket 突发异动 · {now_cst().strftime('%m月%d日 %H:%M')}"]
    if movers:
        lines.append("\n【概率异动】")
        for r in movers[:6]:
            lines.append(
                f"• {r['q']}\n  {r['out0']} {r['cur'] * 100:.1f}% | 1h {fmt_pt(r['h1'])}点 | "
                f"1d {fmt_pt(r['d1'])}点 | 24h量 {fmt_money(r['v24'])}\n  {event_url(r['eslug'])}")
    if spikes:
        lines.append("\n【成交量异动 · 价未大动】")
        for r in spikes:
            lines.append(
                f"• {r['q']}\n  {r['cur'] * 100:.1f}% | 1d {fmt_pt(r['d1'])}点 | "
                f"24h量 {fmt_money(r['v24'])}\n  {event_url(r['eslug'])}")
    if new_events:
        lines.append("\n【新开市场】")
        for e in new_events[:3]:
            lines.append(f"• {e.get('title')}\n  {event_url(e.get('slug'))}")
    return "\n".join(lines)


def build_digest(events):
    lines = [f"☀️ Polymarket 每日热门 · {now_cst().strftime('%m月%d日')}"]
    lines.append("\n【热门 Top 10 · 按24h成交量，已去单场体育/娱乐】")
    for i, e in enumerate(hot_top(events), 1):
        lead_txt = ""
        ms = e.get("markets") or []
        if ms:
            # Lead with the frontrunner (highest probability), not the most
            # traded sub-market, which is often a junk longshot.
            scored = [(parse_prices(m)[0], m) for m in ms]
            scored = [(c, m) for c, m in scored if c is not None]
            best = max(scored, key=lambda x: x[0])[1] if scored else ms[0]
            cur, out0 = parse_prices(best)
            if cur is not None:
                lead_txt = f" | {best.get('question')} → {out0} {cur * 100:.1f}%"
        lines.append(f"{i}. {e.get('title')} — 24h量 {fmt_money(float(e.get('volume24hr') or 0))}{lead_txt}")
        lines.append(f"   {event_url(e.get('slug'))}")
    st = settling(events)
    if st:
        lines.append("\n【今日定局 · 当天到期大盘】")
        for v, e, delta_h, lead in st:
            when = "已到期" if delta_h < 0 else f"约{delta_h:.0f}h后到期"
            lead_txt = f" | {lead[0]} → {lead[1]} {lead[2] * 100:.0f}%" if lead else ""
            lines.append(f"• {e.get('title')} — 24h量 {fmt_money(v)}，{when}{lead_txt}")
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
    body = json.dumps({"chat_id": chat_id, "text": text[:4000],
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
    except (urllib.error.URLError, ValueError, OSError,
            http.client.HTTPException) as exc:
        log(f"ERROR: telegram send failed: {exc}")
        return False


def due_for_alert(state, slug, metric, cooldown_h, min_move=None):
    """Upward-breakthrough dedup: inside the window, a repeat alert fires only
    when the metric breaks above the last alerted level — by >= min_move for
    prices (movers), or by any amount for volumes (spikes, min_move=None)."""
    rec = (state.get("alerted") or {}).get(slug)
    if not rec:
        return True
    age_h = (time.time() - rec.get("ts", 0)) / 3600
    if age_h >= cooldown_h:
        return True
    last = rec.get("metric", rec.get("price"))
    if last is None:
        return True
    if min_move is not None:
        return metric - last >= min_move
    return metric > last


def run_once(env, state, dry_run=False):
    events = fetch_events()
    rows = flatten(events)
    movers = find_movers(rows)
    mover_slugs = {r["slug"] for r in movers}
    spikes = find_spikes(rows, mover_slugs)

    fresh_movers = []
    for r in movers:
        if due_for_alert(state, "m:" + r["slug"], r["cur"], ALERT_COOLDOWN_H,
                         REALERT_MIN_MOVE):
            fresh_movers.append(r)
    fresh_spikes = []
    for r in spikes:
        if due_for_alert(state, "s:" + r["slug"], r["v24"], SPIKE_COOLDOWN_H):
            fresh_spikes.append(r)

    known = set(state.get("known_event_ids") or [])
    new_events = []
    if state.get("seeded"):
        new_events = find_new_events(events, known)
    for e in events:
        known.add(str(e.get("id")))
    state["known_event_ids"] = sorted(known)[-3000:]
    state["seeded"] = True

    if fresh_movers or fresh_spikes or new_events:
        msg = build_alert_message(fresh_movers, fresh_spikes, new_events)
        if send_telegram(env, msg, dry_run=dry_run):
            ts = time.time()
            for r in fresh_movers:
                state["alerted"]["m:" + r["slug"]] = {
                    "price": r["cur"], "metric": r["cur"], "ts": ts}
            for r in fresh_spikes:
                state["alerted"]["s:" + r["slug"]] = {
                    "price": r["cur"], "metric": r["v24"], "ts": ts}
    else:
        log(f"scan ok: {len(events)} events, {len(movers)} movers, {len(spikes)} spikes - nothing new to push")

    # Daily digest at/after 08:00 CST, once per day (catch-up on restart).
    today = now_cst().strftime("%Y-%m-%d")
    if now_cst().hour >= 8 and state.get("last_digest_date") != today:
        msg = build_digest(events)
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
