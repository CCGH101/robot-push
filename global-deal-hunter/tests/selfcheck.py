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
check("pct off", H.parse_pct("Get 40% off today") == 40)
check("pct save", H.parse_pct("Save up to 70% this week") == 70)
check("free en", H.is_free("Get it FREE today"))
check("free zh", H.is_free("限时免费领取"))
check("free none", not H.is_free("Only $5, great price"))

# ---- high-value decisions ----
check("hv by value", H.is_high_value("OTHER", 150, 0, False, 20))
check("hv free AI", H.is_high_value("AI", 0, 0, True, 35))
check("hv free OTHER no", not H.is_high_value("OTHER", 0, 0, True, 35))
check("hv small no", not H.is_high_value("OTHER", 5, 10, False, 4))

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

if "--live" in sys.argv:
    for feed in C.FEEDS:
        try:
            got = sources.fetch_feed(feed[3])
            check(f"live {feed[0]}", len(got) > 0, f"items={len(got)}")
        except Exception as exc:
            check(f"live {feed[0]}", False, f"{type(exc).__name__}: {exc}")

print()
if FAIL:
    print(f"SELFCHECK FAILED: {len(FAIL)} case(s): {FAIL}")
    sys.exit(1)
print("SELFCHECK OK")
