#!/usr/bin/env python3
"""Self-check: (1) radar filter + score on synthetic protocols;
(2) parser on a canned DeFiLlama payload; (3) seed/new/digest
behaviour against a throwaway DB with a monkeypatched fetch
(dry-run, nothing sent); (4) optional live fetch with --live.
Run: python3 tests/selfcheck.py [--live]"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
from src import config as C
from src import radar as R
from src import sources as S

FAIL = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    if not cond:
        FAIL.append(name)


def fresh_conn():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    R.DB_PATH = path
    return R.db_connect()


def proto(**kw):
    p = {"id": "1", "slug": "tydro", "name": "Tydro", "symbol": "-",
         "url": "https://tydro.example", "description": "A lending protocol.",
         "chain": "Ink", "chains": ["Ink"], "category": "Lending",
         "listedAt": int(time.time()) - 10 * 86400, "audits": "2",
         "twitter": "tydro", "tvl": 300_000_000, "change_1d": 1.0,
         "change_7d": 25.0}
    p.update(kw)
    return p


# ---- filter ----
check("candidate basic", S.is_candidate(proto()))
check("issued token excluded", not S.is_candidate(proto(symbol="ABC")))
check("low tvl excluded", not S.is_candidate(proto(tvl=999_999)))
check("CEX excluded", not S.is_candidate(proto(category="CEX", name="Bybit")))
check("Bridge excluded", not S.is_candidate(proto(category="Bridge", name="WBTC")))
check("Canonical Bridge excluded",
      not S.is_candidate(proto(category="Canonical Bridge")))
check("Chain excluded", not S.is_candidate(proto(category="Chain")))
check("WBTC name excluded", not S.is_candidate(proto(name="WBTC", category="CDP")))
check("USDT0 name excluded", not S.is_candidate(proto(name="USDT0")))
check("USDD name excluded", not S.is_candidate(proto(name="USDD")))
check("staked wrapper excluded",
      not S.is_candidate(proto(name="Binance staked ETH")))
check("Staked SOL excluded",
      not S.is_candidate(proto(name="Bybit Staked SOL")))
check("normal staking pool kept",
      S.is_candidate(proto(name="StakePool One", category="Staking Pool")))

# ---- score ----
s_full = S.potential_score(proto())
check("score high tvl+audit+growth", s_full > 70, f"score={s_full}")
s_min = S.potential_score(proto(tvl=1_000_000, change_7d=-5,
                                audits="0", description="", twitter="",
                                url=""))
check("score floor is 0-ish", s_min == 0, f"score={s_min}")
s_mid = S.potential_score(proto(tvl=10_000_000, change_7d=0, audits="0"))
check("score tvl log scale", abs(s_mid - (10 + 20)) < 0.2, f"score={s_mid}")
check("score cap <=100", S.potential_score(
    proto(tvl=50_000_000_000, change_7d=500)) <= 100)

# ---- category ZH ----
check("zh Lending", C.category_zh("Lending") == "借贷")
check("zh Dexs", C.category_zh("Dexs") == "去中心化交易所")
check("zh Derivatives", C.category_zh("Derivatives") == "衍生品")
check("zh Yield", C.category_zh("Yield") == "收益")
check("zh unknown passthrough", C.category_zh("Something New") == "Something New")
_missing = [cat for cat in
            ("Lending", "Dexs", "Derivatives", "Yield", "RWA",
             "Liquid Staking", "Prediction Market", "Launchpad")
            if cat not in C.CATEGORY_ZH]
check("zh covers main cats", not _missing, f"missing={_missing}")

# ---- parser on canned payload ----
payload = json.dumps([proto(),
                      proto(id="2", slug="bybit", name="Bybit",
                            category="CEX", tvl=13_000_000_000),
                      proto(id="3", slug="old", name="OldProto",
                            listedAt=int(time.time()) - 400 * 86400)]
                     ).encode()
parsed = S.parse_protocols(payload)
check("parse filters CEX", len(parsed) == 2, f"n={len(parsed)}")
check("parse sorts by score", parsed[0]["name"] == "Tydro")
check("label new listing", R.project_label(parsed[0]) == "🆕 新收录")
_old = [p for p in parsed if p["name"] == "OldProto"][0]
check("label new to board", R.project_label(_old) == "📈 新入榜")

# ---- formatting ----
msg = R.format_instant(parsed[:1])
check("format instant", "Web3 空投雷达" in msg and "Tydro" in msg
      and "借贷" in msg and "$300.0M" in msg)
dmsg = R.format_digest(parsed, 432, ["Tydro"], "2026-11-19")
check("format digest", "日报" in dmsg and "432" in dmsg
      and "Top 2" in dmsg and len(dmsg) <= 4096, f"len={len(dmsg)}")
_long = [dict(parsed[0], name=f"Project Number {i} With Long Name",
              url="https://example.com/" + "x" * 60) for i in range(20)]
dlong = R.format_digest(_long, 999, [], "2026-11-19")
check("digest within TG limit", len(dlong) <= 4096, f"len={len(dlong)}")

# ---- seed / new / digest behaviour (monkeypatched fetch) ----
conn = fresh_conn()
_stock = {"projects": [proto(),
                       proto(id="3", slug="old", name="OldProto",
                             listedAt=int(time.time()) - 400 * 86400)]}
S.fetch_radar = lambda url=None: S.parse_protocols(
    json.dumps(_stock["projects"]).encode())
r1 = R.run_round(conn, {}, dry_run=True)
n = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
check("seed round no new", r1.get("seeded") and r1["new"] == 0,
      f"r1={r1}")
check("seed stores stock", n == 2, f"n={n}")
r2 = R.run_round(conn, {}, dry_run=True)
check("second round no new", r2["new"] == 0, f"r2={r2}")
_stock["projects"].append(proto(id="9", slug="fresh", name="FreshProto"))
r3 = R.run_round(conn, {}, dry_run=True)
check("third round sees 1 new", r3["new"] == 1 and r3["instant"] == 1,
      f"r3={r3}")
r4 = R.run_round(conn, {}, dry_run=True)
check("seen project never re-pushes", r4["new"] == 0, f"r4={r4}")
# digest: force twice, digests_sent must hold exactly one row for today
sent1 = R.maybe_digest(conn, {}, dry_run=True, force=True)
rows_d = conn.execute("SELECT COUNT(*) FROM digests_sent").fetchone()[0]
check("digest forced once", sent1 and rows_d == 1, f"rows={rows_d}")
sent2 = R.maybe_digest(conn, {}, dry_run=True, force=False)
check("digest deduped same day", sent2 is False)

if "--live" in sys.argv:
    try:
        live = S.fetch_radar.__wrapped__() if hasattr(
            S.fetch_radar, "__wrapped__") else None
    except Exception:
        live = None
    # fetch_radar was monkeypatched above; call the real HTTP path
    try:
        raw = S.http_get(C.API_URL, headers={
            "User-Agent": S.UA["User-Agent"], "Accept": "application/json",
            "Accept-Encoding": "gzip"})
        live_parsed = S.parse_protocols(raw)
        check("live fetch parse", len(live_parsed) > 100,
              f"candidates={len(live_parsed)}")
        check("live no CEX/Bridge",
              all(p["category"] not in C.EXCLUDED_CATEGORIES
                  for p in live_parsed))
        check("live no staked wrappers",
              all("staked" not in p["name"].lower()
                  for p in live_parsed))
        top = live_parsed[0]
        check("live top sane", top["tvl"] >= C.MIN_TVL
              and top["score"] > 0, f"top={top['name']} score={top['score']}")
    except Exception as exc:
        check("live fetch parse", False, f"{type(exc).__name__}: {exc}")

print()
if FAIL:
    print(f"SELFCHECK FAILED: {len(FAIL)} case(s): {FAIL}")
    sys.exit(1)
print("SELFCHECK OK")
