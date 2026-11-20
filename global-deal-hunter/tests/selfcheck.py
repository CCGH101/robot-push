#!/usr/bin/env python3
"""Selfcheck for the wool monitor. Run: python3 tests/selfcheck.py
Exits non-zero on failure."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import config as C
from src import monitor as M

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# --- scope: exactly two categories (SOFT cut 2026-11-20) ---
check("categories are exactly CRYPTO/VPS",
      set(C.CATEGORIES) == {"CRYPTO", "VPS"})
check("feed defaults are a category or None (STRICT)",
      all(f[5] in C.CATEGORIES or f[5] is None
          for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES))
ids = [f[0] for f in C.FEEDS + C.JSON_SOURCES + C.WEB_SOURCES]
check("feed ids unique", len(ids) == len(set(ids)))
check("source count is 20 after SOFT cut", len(ids) == 20)
check("has STRICT feeds", any(f[5] is None for f in C.FEEDS))
check("all feed urls https", all(f[3].startswith("https://")
                                 for f in C.FEEDS + C.JSON_SOURCES
                                 + C.WEB_SOURCES))

# --- classification ---
check("airdrop -> CRYPTO",
      M.classify("New testnet airdrop: claim free tokens", "VPS") == "CRYPTO")
check("vps -> VPS",
      M.classify("RackNerd VPS deal: $2/month, 50% off", "CRYPTO") == "VPS")
check("software title falls back to feed default (no SOFT)",
      M.classify("NordVPN lifetime deal with license key", "VPS") == "VPS")
check("kraken cooler is not crypto",
      M.classify("NZXT Kraken AIO cooler 30% off", "VPS") == "VPS")

# --- STRICT gating is title-only ---
check("strict: vps in title -> VPS",
      M.classify_title("Cheap VPS in Frankfurt, $3/mo") == "VPS")
check("strict: keyword only in a hypothetical desc does not count",
      M.classify_title("Lenovo laptop sale $700") is None)
check("strict: retail title -> None",
      M.classify_title("Shark vacuum cleaner $169 shipped") is None)
check("strict: epic free game title -> None (SOFT cut)",
      M.classify_title("[PC, Epic] Free - Bread and Fred @ Epic Games") is None)
check("strict: app deals title -> None (SOFT cut)",
      M.classify_title("Today's Android app deals and freebies") is None)

# --- value / pct parsing (incl. the EUR regression) ---
check("EUR decimal comma capped, not $22,902",
      M.parse_value("Laptop Deal 2.212,06€") == C.VALUE_CAP_USD)
check("plain USD", M.parse_value("Save $250 on hosting") == 250)
check("pct", M.parse_pct("Get 50% off today") == 50)

# --- filters: only not-a-deal content is blocked ---
check("checker blocked", M.is_blocked("Cosmos Airdrop Checker tool"))
check("review blocked", M.is_blocked("Review: some VPN service"))
check("教程 blocked", M.is_blocked("空投领取教程"))
check("giveaway NOT blocked (it is wool)",
      not M.is_blocked("Free VPS giveaway from a host"))
check("how-to-claim NOT blocked (it carries a live deal)",
      not M.is_blocked("How to claim the XYZ airdrop"))
check("normal deal not blocked",
      not M.is_blocked("RackNerd VPS 50% off annual plan"))

# --- translation is a HARD gate: no Chinese, no push ---
check("no SKIP_TRANSLATE_FEEDS remains",
      not hasattr(C, "SKIP_TRANSLATE_FEEDS"))
check("name-like title gets composed Chinese brief",
      M._name_brief({"title": "Flop Labs", "category": "CRYPTO"})
      == "Flop Labs 空投项目")
check("descriptive title gets no composed brief",
      M._name_brief({"title": "RackNerd Black Friday VPS deal with "
                              "50 percent off annual plans",
                     "category": "VPS"}) is None)
check("english row without zh is NOT pushable",
      not M._has_chinese({"title": "Cheap VPS in Frankfurt $3/mo",
                          "title_zh": None}))
check("row with zh is pushable",
      M._has_chinese({"title": "Cheap VPS in Frankfurt $3/mo",
                      "title_zh": "法兰克福便宜 VPS 每月 3 美元"}))
check("chinese title row is pushable without zh",
      M._has_chinese({"title": "甲骨文免费云服务器活动",
                      "title_zh": None}))

# --- completeness rule: no score gating anywhere ---
check("no DIGEST/MIN_SCORE config remains",
      not hasattr(C, "DIGEST_MIN_SCORE") and not hasattr(C, "DIGEST_TOP_N"))
check("chunking splits long batches",
      len(M.chunk_rows(
          [{"id": str(i), "feed_id": "x", "source": "S", "region": "R",
            "title": "Deal " + "x" * 200 + str(i), "link": "https://a.b/c",
            "category": "VPS", "value_usd": 0, "pct": 0, "free": 0,
            "score": 1, "expiry_ts": None, "title_zh": None}
           for i in range(60)])) >= 2)
check("chunking groups keep every row",
      sum(len(m[1]) for m in M.chunk_rows(
          [{"id": str(i), "feed_id": "x", "source": "S", "region": "R",
            "title": "Deal " + str(i), "link": "https://a.b/c",
            "category": "CRYPTO", "value_usd": 0, "pct": 0, "free": 1,
            "score": 1, "expiry_ts": None, "title_zh": None}
           for i in range(7)])) == 7)

# --- push format: Chinese brief + Chinese intro + link ---
_row = {"id": "1", "feed_id": "x", "source": "SomeSource",
        "region": "US", "title": "RackNerd VPS 50% off annual plan",
        "link": "https://lowendbox.com/x", "category": "VPS",
        "value_usd": 100, "pct": 50, "free": 0, "score": 9,
        "expiry_ts": None, "title_zh": "RackNerd VPS 年付五折",
        "desc": "Some English description",
        "intro_zh": "年付五折，2 核 4G 配置，洛杉矶机房"}
check("push line is brief + intro + link",
      M._line(_row) == "RackNerd VPS 年付五折\n"
                       "简介：年付五折，2 核 4G 配置，洛杉矶机房\n"
                       "https://lowendbox.com/x")
check("push line has no tags/source/original title",
      all(s not in M._line(_row) for s in
          ["SomeSource", "原题", "~$", "VPS云服务"]))
check("brief truncates at 60 chars",
      len(M._brief({**_row, "title_zh": "羊" * 80})) == 61)
check("intro truncates at 90 chars",
      len(M._intro({**_row, "intro_zh": "羊" * 100})) == 91)
check("chinese desc serves as intro directly",
      M._intro({**_row, "intro_zh": None,
                "desc": "这是一段中文介绍"}) == "这是一段中文介绍")
check("english desc without translation -> generic Chinese intro",
      M._intro({**_row, "intro_zh": None,
                "desc": "Some English description"})
      == M._generic_intro(_row))
check("no desc at all -> generic Chinese intro",
      M._CJK_RE.search(M._intro({**_row, "intro_zh": None,
                                 "desc": ""})) is not None)
check("desc repeating the title is not used as intro",
      M._intro({**_row, "intro_zh": None,
                "desc": "RackNerd VPS 50% off annual plan"})
      == M._generic_intro(_row))
_air = {**_row, "category": "CRYPTO", "title": "Arcus",
        "title_zh": "Arcus 空投项目", "intro_zh": None,
        "desc": "Crypto airdrop (ongoing) on Airdrops.io: "
                "Sign Up, Trade & Collect Points"}
check("airdrop actions compose a Chinese intro offline",
      "收集积分" in M._intro(_air)
      and M._CJK_RE.search(M._intro(_air)) is not None
      and M._intro(_air) != M._generic_intro(_air))

# --- link hygiene ---
check("tracking params stripped",
      M.normalize_link("https://lowendbox.com/x/?utm_source=a&id=1")
      == "https://lowendbox.com/x?id=1")
check("domain check",
      M.domain_allowed("lowendbox", "https://lowendbox.com/a")
      and not M.domain_allowed("lowendbox", "https://evil.com/a"))

print("\n%d checks failed" % len(fails) if fails else "\nALL OK")
sys.exit(1 if fails else 0)
