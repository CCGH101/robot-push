#!/usr/bin/env python3
"""Self-check: classification cases + seed/dedup on a throwaway DB
(dry-run, nothing is sent). Run: python3 tests/selfcheck.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
from src import tracker as T

FAIL = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    if not cond:
        FAIL.append(name)


cases = [
    ("Bitcoin and BNB are the future", 1),
    ("$ASTER is interesting, listing soon?", 1),
    ("Binance will delist this token next week", 1),
    ("The SEC lawsuit settlement is final", 1),
    ("Binance is the largest exchange, Web3 adoption grows", 2),
    ("Giggle Academy update: new lessons", 2),
    ("Great meeting with the team today!", 3),
    ("Good morning everyone", 3),
]
for text, want in cases:
    tier, kw = T.classify(text)
    check(f"classify tier{want}: {text[:40]}", tier == want,
          f"got tier{tier} kw={kw}")

fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.unlink(path)
T.DB_PATH = path
conn = T.db_connect()
fake_posts = [
    {"id": "1001", "ts": 1796250000.0, "text": "Hello world",
     "link": "https://x.com/cz_binance/status/1001"},
    {"id": "1002", "ts": 1796250060.0,
     "text": "Bitcoin listing on Binance is urgent",
     "link": "https://x.com/cz_binance/status/1002"},
]
T.fetch_all = lambda: (list(fake_posts), "https://example.test/feed")
T.run_poll(conn, {}, dry_run=True)
n = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
check("seed inserts all", n == 2, f"n={n}")
pushed = conn.execute(
    "SELECT COUNT(*) FROM posts WHERE pushed=1").fetchone()[0]
check("seed pushes nothing", pushed == 0)
fake_posts.append(
    {"id": "1003", "ts": 1796250120.0,
     "text": "Watch $BNB and bitcoin today",
     "link": "https://x.com/cz_binance/status/1003"})
T.run_poll(conn, {}, dry_run=True)
row = conn.execute(
    "SELECT tier, pushed FROM posts WHERE id='1003'").fetchone()
check("new tier1 post pushed (dry-run)", row == (1, 1), f"row={row}")
T.run_poll(conn, {}, dry_run=True)
n = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
check("dedup keeps 3", n == 3, f"n={n}")

print("\nRESULT:", "ALL PASS" if not FAIL else f"FAILURES: {FAIL}")
sys.exit(1 if FAIL else 0)
