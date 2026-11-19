#!/usr/bin/env python3
"""Self-check: (1) synthetic classify / value / dedupe / push-decision
cases against a throwaway DB (dry-run, nothing is sent); (2) feed
parser on a canned RSS document; (3) optional live feed fetch counts
with --live. Run: python3 tests/selfcheck.py [--live]"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
from src import hunter as H
from src import config as C
from src import sources

FAIL = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    if not cond:
        FAIL.append(name)


def fresh_conn():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    H.DB_PATH = path
    return H.db_connect()


FEED = ("test", "TestFeed", "US", "https://example.com/rss", 1, "OTHER")


def classify_of(title, desc=""):
    return H.classify(title + " " + desc, "OTHER")


# ---- classification ----
check("classify AI", classify_of("ChatGPT Plus free for students") == "AI")
check("classify AI 2", classify_of("Claude Pro 50% off annual plan") == "AI")
check("classify CRYPTO", classify_of("Binance airdrop: claim testnet tokens") == "CRYPTO")
check("classify CARD", classify_of("Wise virtual card with 2% cashback card") == "CARD")
check("classify BANK", classify_of("Chase bank account bonus $300 for new checking account") == "BANK")
check("classify VPS", classify_of("Hetzner VPS deal, dedicated server sale") == "VPS")
check("classify SOFT", classify_of("NordVPN lifetime deal on StackSocial") == "SOFT")
check("classify OTHER", classify_of("LEGO Star Wars set on sale") == "OTHER")

# ---- value / pct / free parsing ----
check("value $", H.parse_value("Was $1,200 now $899") == 1200)
check("value EUR", abs(H.parse_value("Nur 50€ heute") - 54) < 0.01)
check("value EUR suffix max", abs(H.parse_value("50€ statt 100€") - 108) < 0.01)
check("value GBP", abs(H.parse_value("Only £10 today") - 12.7) < 0.01)
check("value none", H.parse_value("no money mentioned") == 0)
check("value cap", H.parse_value("Was $5,000 now $4,999") == 2000)
check("value EUR decimal",
      abs(H.parse_value("nur 149,95€") - 161.95) < 0.5)
check("value EUR thousands capped",
      H.parse_value("Mac für 2.212,06€") == 2000)
check("value community price ignored",
      H.parse_value("Gaming Laptop $1,499", savings_only=True) == 0)
check("value community bonus kept",
      H.parse_value("Get $300 bonus today", savings_only=True) == 300)
check("blocked giveaway", H.is_blocked("RackNerd Fall Giveaway Event"))
check("blocked checker", H.is_blocked("Airdrop Checker: How to Check"))
check("blocked none",
      not H.is_blocked("Truist Bank $500 Checking Bonus"))
check("score free no floor", H.score_deal(0, 0, True, 1) < 20)
check("pct off", H.parse_pct("Get 40% off today") == 40)
check("pct save", H.parse_pct("Save up to 70% this week") == 70)
check("free en", H.is_free("Get it FREE today"))
check("free zh", H.is_free("限时免费领取"))
check("free none", not H.is_free("Only $5, great price"))

# ---- high-value decisions (Plan A bar, 2026-11-19) ----
check("hv bank bonus", H.is_high_value("BANK", 350, 0, False, 20))
check("hv card under bar",
      not H.is_high_value("CARD", 200, 0, False, 60))
check("hv free alone no", not H.is_high_value("AI", 0, 0, True, 35))
check("hv free with value", H.is_high_value("AI", 120, 0, True, 30))
check("hv vps by score", H.is_high_value("VPS", 0, 0, False, 55))
check("hv vps score under",
      not H.is_high_value("VPS", 0, 0, False, 54))
check("hv free OTHER no", not H.is_high_value("OTHER", 0, 0, True, 35))
check("hv small no", not H.is_high_value("VPS", 5, 10, False, 4))
check("hv OTHER blocked at any value",
      not H.is_high_value("OTHER", 150, 0, False, 60))

# ---- classification guards / new keywords ----
check("classify kraken cooler not crypto",
      classify_of("NZXT Kraken Core 360 RGB AIO CPU Cooler") == "OTHER")
check("classify kraken exchange crypto",
      classify_of("Kraken exchange lists a new token") == "CRYPTO")
check("classify u-card spaced", classify_of("开通和入金 U 卡的教程") == "CARD")
check("classify amex", classify_of("Amex Gold welcome bonus offer") == "CARD")
check("classify checking bonus",
      classify_of("Chase checking bonus $300 with direct deposit") == "BANK")

# ---- value comes from the title only ----
connV = fresh_conn()
itV = {"title": "Plain Garden Hose", "link": "https://example.com/v1",
       "guid": "v1", "pub_ts": time.time(),
       "desc": "Compare at $99,999 in our catalogue", "cats": [],
       "expiry_ts": None}
rowV = H.insert_item(connV, FEED, itV, seeded=False)
check("value ignores desc amounts", rowV and rowV["value_usd"] == 0,
      f"value={rowV and rowV['value_usd']}")

# ---- digest category quotas ----
connQ = fresh_conn()
for i in range(8):
    H.insert_item(connQ, FEED,
                  {"title": f"Retail Thing {i}",
                   "link": f"https://example.com/q{i}", "guid": f"q{i}",
                   "pub_ts": time.time(), "desc": "", "cats": [],
                   "expiry_ts": None}, seeded=False)
for i in range(3):
    H.insert_item(connQ, FEED,
                  {"title": f"Hetzner VPS deal {i}",
                   "link": f"https://example.com/qv{i}", "guid": f"qv{i}",
                   "pub_ts": time.time(), "desc": "", "cats": [],
                   "expiry_ts": None}, seeded=False)
connQ.execute("UPDATE items SET score=90 WHERE category='OTHER'")
connQ.execute("UPDATE items SET score=50 WHERE category='VPS'")
connQ.commit()
picked = H.select_digest_rows(connQ)
n_other = sum(1 for r in picked if r["category"] == "OTHER")
n_focus = sum(1 for r in picked if r["category"] in C.FOCUS_CATEGORIES)
check("digest quota caps OTHER", n_other == C.DIGEST_OTHER_MAX,
      f"other={n_other}")
# all rows share one feed_id, so the per-feed cap binds here
check("digest per-feed cap", n_focus == C.DIGEST_PER_FEED_MAX,
      f"focus={n_focus}")
connQ.execute("UPDATE items SET score=10 WHERE category='VPS'")
connQ.commit()
check("digest floor drops low focus",
      H.select_digest_rows(connQ) == [])

# ---- rescore migration ----
connR = fresh_conn()
rowR = H.insert_item(connR, FEED,
                     {"title": "Thule Bike Rack Deluxe",
                      "link": "https://example.com/r1", "guid": "r1",
                      "pub_ts": time.time(), "desc": "", "cats": [],
                      "expiry_ts": None}, seeded=False)
connR.execute("UPDATE items SET value_usd=95932, score=50 WHERE id=?",
              (rowR["id"],))
connR.commit()
H.rescore_all(connR)
vR, sR = connR.execute("SELECT value_usd, score FROM items WHERE id=?",
                       (rowR["id"],)).fetchone()
check("rescore kills bogus value", vR == 0 and sR < 50,
      f"value={vR} score={sR}")

# ---- nodeseek title filter ----
check("ns filter keep", H.title_allowed("nodeseek", "某云厂商免费送服务器"))
check("ns filter drop", not H.title_allowed("nodeseek", "今天天气不错聊聊"))
check("ns filter other feed open", H.title_allowed("ozbargain", "anything"))

# ---- parser on canned RSS ----
RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Test VPS Deal $99</title><link>https://example.com/1</link>
<guid>g1</guid><pubDate>Wed, 19 Nov 2026 00:00:00 +0000</pubDate>
<description><![CDATA[<p>A great <b>deal</b></p>]]></description>
<category>VPS</category></item>
<item><title>Second</title><link>https://example.com/2</link>
<guid>g2</guid><description>plain</description></item>
</channel></rss>"""
import xml.etree.ElementTree as ET


def parse_canned():
    root = ET.fromstring(RSS)
    out = []
    for el in root.iter():
        if sources._local(el.tag) not in ("item", "entry"):
            continue
        out.append({
            "title": sources._child_text(el, ("title",)),
            "desc": sources.strip_html(sources._child_text(
                el, ("description", "summary", "encoded"))),
            "cats": sources._all_child_texts(el, "category")})
    return out


items = parse_canned()
check("parse count", len(items) == 2, f"n={len(items)}")
check("parse desc stripped", items[0]["desc"] == "A great deal",
      items[0]["desc"])
check("parse cats", items[0]["cats"] == ["VPS"])

# ---- dedupe + seed behaviour on throwaway DB ----
conn = fresh_conn()
it = {"title": "Hetzner VPS 50% off", "link": "https://example.com/1",
      "guid": "g1", "pub_ts": time.time(), "desc": "", "cats": [],
      "expiry_ts": None}
row1 = H.insert_item(conn, FEED, it, seeded=False)
row2 = H.insert_item(conn, FEED, it, seeded=False)
check("insert new", row1 is not None and row1["category"] == "VPS")
check("insert dupe blocked", row2 is None)
n = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
check("db rows", n == 1, f"n={n}")

# ---- message formatting smoke test ----
if row1:
    row1["tier"] = 1
    msg = H.format_instant([row1])
    check("format instant", "高价值提醒" in msg and "example.com" in msg)
    dmsg = H.format_digest([row1], "2026-11-19")
    check("format digest", "全球羊毛日报" in dmsg)

# ---- negative signals ----
check("neg zh buy", H.has_negative("求购一个 ChatGPT 账号"))
check("neg zh used", H.has_negative("二手 iPhone 出售"))
check("neg en wtb", H.has_negative("WTB: RTX 4090"))
check("neg none", not H.has_negative("ChatGPT Plus free for students"))

# ---- link hygiene ----
check("norm strips utm",
      H.normalize_link("https://Example.com/deal/?utm_source=x&id=3#frag")
      == "https://example.com/deal?id=3")
check("norm strips ref",
      H.normalize_link("https://shop.example.com/p?ref=aff&color=red")
      == "https://shop.example.com/p?color=red")
check("norm rejects creds",
      H.normalize_link("https://user:pass@example.com/x") is None)
check("norm rejects ftp",
      H.normalize_link("ftp://example.com/x") is None)
check("domain ok", H.domain_allowed("dealnews",
      "https://dealnews.com/c39/deal"))
check("domain cross blocked", not H.domain_allowed("dealnews",
      "https://evil.example.com/node/123"))
check("domain unchecked feed", H.domain_allowed("unknown_feed",
      "https://anything.example.com/x"))

# ---- epic parser on canned JSON ----
import json as _json


def _epic_el(gid, title, slug, orig, pct):
    return {"id": gid, "title": title, "description": "A game.",
            "catalogNs": {"mappings": [{"pageSlug": slug}]},
            "price": {"totalPrice": {"originalPrice": orig}},
            "promotions": {"promotionalOffers": [
                {"promotionalOffers": [
                    {"startDate": "2020-01-01T00:00:00.000Z",
                     "endDate": "2999-01-01T00:00:00.000Z",
                     "discountSetting": {"discountPercentage": pct}}]}]}}


EPIC_JSON = _json.dumps({"data": {"Catalog": {"searchStore": {
    "elements": [_epic_el("g1", "Free Game One", "free-game-one",
                          2999, 0),
                 _epic_el("g2", "Paid Game", "paid-game", 1999, 50)],
}}}}).encode()
_orig_http_get = sources.http_get
sources.http_get = lambda url, headers=None: EPIC_JSON
try:
    epic_items = sources.fetch_epic("https://example.com/epic.json")
finally:
    sources.http_get = _orig_http_get
check("epic keeps only free-now", len(epic_items) == 1
      and epic_items[0]["title"] == "Free Game One",
      f"n={len(epic_items)}")
check("epic link + expiry", epic_items
      and epic_items[0]["link"].endswith("/free-game-one")
      and epic_items[0]["expiry_ts"] is not None)
check("epic desc carries price", epic_items
      and "$29.99" in epic_items[0]["desc"])

# ---- per-feed seeding via run_round (monkeypatched fetch) ----
conn2 = fresh_conn()
_REAL_FEEDS, _REAL_JSON = C.FEEDS, C.JSON_SOURCES
_REAL_WEB = C.WEB_SOURCES
C.FEEDS = [("tfeed", "TFeed", "US", "https://example.com/rss", 2,
            "OTHER")]
C.JSON_SOURCES = []
_canned = {"items": [
    {"title": "求购测试帖", "link": "https://example.com/neg",
     "guid": "n1", "pub_ts": time.time(), "desc": "", "cats": [],
     "expiry_ts": None},
    {"title": "Hetzner VPS 50% off", "link": "https://example.com/1",
     "guid": "x1", "pub_ts": time.time(), "desc": "", "cats": [],
     "expiry_ts": None}]}
H._fetch_one = lambda task: (task[1], list(_canned["items"]), None,
                             False, None)
r1 = H.run_round(conn2, {}, dry_run=True)
n_seeded = conn2.execute(
    "SELECT COUNT(*) FROM items WHERE seeded=1").fetchone()[0]
check("round1 seeds new feed silently", r1["new"] == 0 and n_seeded == 1,
      f"new={r1['new']} seeded={n_seeded} (neg title filtered)")
_canned["items"] = _canned["items"] + [
    {"title": "Brand New Deal $150", "link": "https://example.com/2",
     "guid": "x2", "pub_ts": time.time(), "desc": "", "cats": [],
     "expiry_ts": None}]
r2 = H.run_round(conn2, {}, dry_run=True)
check("round2 sees genuinely new", r2["new"] == 1, f"new={r2['new']}")
check("health ok after good rounds",
      H.health_get(conn2).get("tfeed", {}).get("fails") == 0)
C.FEEDS, C.JSON_SOURCES = _REAL_FEEDS, _REAL_JSON

# ---- rate-limit backoff ----
import email.message
import urllib.error as _ue
check("retry-after seconds", sources.parse_retry_after("600") == 600)
_ra = sources.parse_retry_after(
    "Wed, 19 Nov 2026 01:00:00 GMT", now=1795018800)  # +8h40m = 31200s
check("retry-after date", _ra is not None and 31100 < _ra <= 31200,
      f"ra={_ra}")
check("retry-after garbage", sources.parse_retry_after("soon") is None)


def _http_err(code, ra=None):
    hdrs = email.message.Message()
    if ra is not None:
        hdrs["Retry-After"] = ra
    return _ue.HTTPError("https://example.com/x", code, "err", hdrs,
                         None)


_orig_urlopen = sources.urllib.request.urlopen
sources.urllib.request.urlopen = lambda req, timeout=0: (_ for _ in
    ()).throw(_http_err(429, "3600"))
try:
    try:
        sources.http_get("https://example.com/x")
        _rl = None
    except sources.RateLimitedError as exc:
        _rl = exc.retry_after
finally:
    sources.urllib.request.urlopen = _orig_urlopen
check("http_get 429 raises RateLimited", _rl == 3600, f"ra={_rl}")

# 3 failed rounds -> source pauses; 4th round must not even fetch
conn3 = fresh_conn()
C.FEEDS = [("badfeed", "BadFeed", "US", "https://example.com/rss", 1,
            "OTHER")]
C.JSON_SOURCES = []
C.WEB_SOURCES = []
_calls = {"n": 0}


def _fail_fetch(task):
    _calls["n"] += 1
    return task[1], [], "boom", False, None


H._fetch_one = _fail_fetch
for _ in range(3):
    H.run_round(conn3, {}, dry_run=True)
_h3 = H.health_get(conn3).get("badfeed", {})
check("3 fails counted", _h3.get("fails") == 3, f"h={_h3}")
check("paused after 3 fails", _h3.get("paused_until", 0) > time.time())
H.run_round(conn3, {}, dry_run=True)
check("paused feed not fetched", _calls["n"] == 3, f"calls={_calls['n']}")
C.FEEDS, C.JSON_SOURCES = _REAL_FEEDS, _REAL_JSON
C.WEB_SOURCES = _REAL_WEB

# ---- translation (local model path) ----
from src import translate as T

check("tr needs EN", T.needs_translation("Apple Watch SE 3 - $100 off", "dealnews"))
check("tr skips CN title", not T.needs_translation("微软宣布关闭 To Do 应用", "appinn"))
check("tr skips CN feed", not T.needs_translation("Some English title here", "v2ex"))
check("tr skips epic names", not T.needs_translation("The Outer Worlds 2", "epic"))
check("tr skips short", not T.needs_translation("Hi", "dealnews"))
check("tr lang de feed cut", T.source_lang("mydealz") == "en")
check("tr lang default en", T.source_lang("dealnews") == "en")
check("tr prep $", T.prep_money("Was $100 now $50") == "Was 100 dollars now 50 dollars")
check("tr prep eur comma", T.prep_money("nur 3,99 €") == "nur 3.99 euros")
check("tr prep gbp", T.prep_money("Only £10 today") == "Only 10 pounds today")
check("tr prep brackets", T.prep_money("[Amazon] deal") == "Amazon deal")
check("tr clean garbage", T.clean_output("苹果手表 互联网档案馆的存檔,存档日期2013-03-02.") == "苹果手表")
check("tr clean garbage prefix", T.clean_output("(原始内容存档于2017-05-21). 某杜松子酒") == "")
check("tr clean qq token", T.clean_output("杜松子酒 QQ 限量版") == "杜松子酒 限量版")
check("tr clean spm mark", "▁" not in T.clean_output("Android▁& iOS 免费"))
check("tr valid ok", T.valid_zh("Apple Watch deal", "苹果手表优惠"))
check("tr valid rejects echo", not T.valid_zh("Apple Watch deal", "Apple Watch deal"))
check("tr valid rejects no-cjk", not T.valid_zh("Apple Watch deal", "Apple Watch deal in store"))
check("tr valid rejects garbage", not T.valid_zh("x" * 10, "苹果手表 互联网档案馆"))

# ensure_translations: batch once, then cache (DB + row) serves
connT = fresh_conn()
itT = {"title": "Hetzner VPS 50% off deal", "link": "https://example.com/tr1",
       "guid": "t1", "pub_ts": time.time(), "desc": "", "cats": [],
       "expiry_ts": None}
rowT = H.insert_item(connT, FEED, itT, seeded=False)
_callsT = {"n": 0}


def _fake_batch(items, **kw):
    _callsT["n"] += 1
    return {it["key"]: "Hetzner VPS 五折优惠" for it in items}


_orig_batch = T.translate_batch
T.translate_batch = _fake_batch
try:
    H.ensure_translations(connT, [rowT])
    check("ensure fills zh", rowT.get("title_zh") == "Hetzner VPS 五折优惠")
    dbzh = connT.execute("SELECT title_zh FROM items WHERE id=?",
                         (rowT["id"],)).fetchone()[0]
    check("ensure caches to db", dbzh == "Hetzner VPS 五折优惠")
    H.ensure_translations(connT, [rowT])
    check("ensure second run cached", _callsT["n"] == 1,
          f"calls={_callsT['n']}")
finally:
    T.translate_batch = _orig_batch

# bilingual formats
if rowT:
    rowT["tier"] = 1
    msgT = H.format_instant([rowT])
    check("format instant bilingual",
          "Hetzner VPS 五折优惠" in msgT and "原题：Hetzner VPS 50% off deal" in msgT)
    dmsgT = H.format_digest([rowT], "2026-11-19")
    check("format digest bilingual",
          "Hetzner VPS 五折优惠" in dmsgT and "原：Hetzner VPS 50% off deal" in dmsgT)

# digest length budget: 20 long bilingual items must stay <= cap,
# dropping 原 lines (lowest first) instead of overflowing
_long_rows = []
for i in range(20):
    _long_rows.append({
        "id": f"x{i}", "feed_id": "dealnews", "source": "DealNews",
        "region": "US", "title": ("Super Amazing Limited Time Deal Number "
                                  f"{i} With A Very Long English Title "
                                  "For Testing Purposes Only Today"),
        "title_zh": f"超级限时优惠第{i}号这是一个相当长的中文标题用来测试日报长度预算控制",
        "link": f"https://example.com/some/rather/long/deal/path/{i}",
        "category": "OTHER", "value_usd": 120, "pct": 50, "free": 0,
        "score": 100 - i, "expiry_ts": None, "tier": 1})
_dlong = H.format_digest(_long_rows, "2026-11-19")
check("digest within budget", len(_dlong) <= H.DIGEST_MAX_CHARS,
      f"len={len(_dlong)}")
check("digest keeps some orig lines", "原：" in _dlong)

# real local translator, only when set up on this machine
# ---- web listing parsers (canned markup, verified live 2026-11-19)
_AIO_HTML = """
<article class="grid-33 project type-project status-publish categories-ai">
<div class="card-status-row"><div class="status-indicator ongoing">
<span class="status-dot"></span>Ongoing</div></div>
<a href=https://airdrops.io/tzero/><h3 translate="no">Tzero</h3></a>
<ul class='front-drop-list'><li class='est-value'>Actions:
<span>Use testnet, complete missions</span></li></ul>
<a class="card-link-overlay" href="https://airdrops.io/tzero/"></a>
</article>
<article class="grid-33 project type-project status-publish">
<div class="status-indicator ended"><span></span>Ended</div>
<a href=https://airdrops.io/dead/><h3>DeadProj</h3></a>
</article>"""
_aio = sources.parse_airdrops_io(_AIO_HTML)
check("aio parse count", len(_aio) == 1, f"n={len(_aio)}")
check("aio parse fields", bool(_aio) and _aio[0]["title"] == "Tzero"
      and _aio[0]["link"] == "https://airdrops.io/tzero/"
      and "testnet" in _aio[0]["desc"]
      and H.classify(_aio[0]["title"] + " " + _aio[0]["desc"],
                     "CRYPTO") == "CRYPTO"
      and H.is_free(_aio[0]["title"] + " " + _aio[0]["desc"]))

_AA_HTML = """
<div class="row card card-item card-anchor active-label"
     data-href="https://airdropalert.com/airdrops/kraken-black-friday-bonus/">
<h4 class="title"> Kraken </h4>
<div class="card-airdrop-footer"><div class="value">
<div class="amount"> Earn $BTC </div>
<div class="amount"> Cloud Mining </div></div></div></div>
<div class="row card card-item" data-href="https://airdropalert.com/airdrops/kraken-black-friday-bonus/">
<h4 class="title"> Kraken dupe </h4></div>"""
_aa = sources.parse_airdropalert_list(_AA_HTML)
check("aa parse dedupe", len(_aa) == 1, f"n={len(_aa)}")
check("aa parse fields", bool(_aa) and _aa[0]["title"] == "Kraken"
      and "Earn $BTC" in _aa[0]["desc"]
      and H.is_free(_aa[0]["title"] + " " + _aa[0]["desc"]))

# ---- OpenRouter free-model parser (canned payload)
_or = sources.parse_openrouter_free({"data": [
    {"id": "acme/big:free", "name": "Acme: Big (free)",
     "created": 2000000000, "context_length": 128000,
     "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "acme/paid", "name": "Acme: Paid",
     "created": 2000000001, "context_length": 32000,
     "pricing": {"prompt": "0.000001", "completion": "0"}},
    {"id": "acme/half", "name": "Acme: Half Free",
     "created": 2000000002, "context_length": 32000,
     "pricing": {"prompt": "0", "completion": "0.5"}},
]})
check("openrouter parse", len(_or) == 1
      and _or[0]["title"] == "Acme: Big (free)"
      and _or[0]["link"] == "https://openrouter.ai/acme/big:free"
      and _or[0]["pub_ts"] is None
      and H.classify(_or[0]["title"] + " " + _or[0]["desc"],
                     "AI") == "AI"
      and H.is_free(_or[0]["title"] + " " + _or[0]["desc"]),
      f"n={len(_or)}")

_py, _cli, _models = T.translator_paths()
if os.path.isfile(_py) and os.path.isfile(_cli) and os.path.isdir(_models):
    _res = T.translate_batch(
        [{"key": "live1", "text": "Apple Watch SE 3 - $100 off at Walmart",
          "lang": "en"}], log=lambda *a: None)
    check("live local translate", "live1" in _res
          and T.cjk_count(_res.get("live1", "")) >= 2,
          f"zh={_res.get('live1')}")
else:
    print("SKIP  live local translate  (translator not set up)")

if "--live" in sys.argv:
    for feed in C.FEEDS:
        try:
            got = sources.fetch_feed(feed[3])
            check(f"live {feed[0]}", len(got) > 0, f"items={len(got)}")
        except Exception as exc:
            check(f"live {feed[0]}", False, f"{type(exc).__name__}: {exc}")
    for feed in C.JSON_SOURCES:
        try:
            got = sources.fetch_json_source(feed[0], feed[3])
            check(f"live {feed[0]}", True, f"items={len(got)}")
        except Exception as exc:
            check(f"live {feed[0]}", False, f"{type(exc).__name__}: {exc}")
    for feed in C.WEB_SOURCES:
        try:
            got = sources.fetch_web_source(feed[0], feed[3])
            check(f"live {feed[0]}", len(got) > 0,
                  f"listings={len(got)}")
        except Exception as exc:
            check(f"live {feed[0]}", False, f"{type(exc).__name__}: {exc}")

print()
if FAIL:
    print(f"SELFCHECK FAILED: {len(FAIL)} case(s): {FAIL}")
    sys.exit(1)
print("SELFCHECK OK")
