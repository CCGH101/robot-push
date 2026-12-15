#!/usr/bin/env python3
"""Self-check: classification cases + real-feed parse + seed/dedup
on a throwaway DB (dry-run, nothing is sent).
Run: python3 tests/selfcheck.py"""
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


# 1) classification
cases = [
    ("Very important to upgrade your cryptography. Older protocols "
     "are no longer secure.", 1),
    ("Bitcoin is the future of money", 1),
    ("Funding secured. Taking Tesla private at $420", 1),
    ("Starlink helps rescue people in Kazakhstan", 2),
    ("First Neuralink Blindsight implant coming soon", 2),
    ("Welcome to the singularity", 3),
    ("Great meeting with the team today!", 3),
]
for text, want in cases:
    tier, kw = T.classify(text)
    check(f"classify tier{want}: {text[:40]}", tier == want,
          f"got tier{tier} kw={kw}")

# 2) parse the captured real feed
sample = "/tmp/musk_rss.xml"
if os.path.exists(sample):
    import xml.etree.ElementTree as ET
    root = ET.parse(sample).getroot()
    items = root.find("channel").findall("item")
    check("real feed has items", len(items) >= 3, f"items={len(items)}")
else:
    print("SKIP  real feed sample not present")

# 3) seed + dedup + push decision on a throwaway DB
fd, path = tempfile.mkstemp(suffix=".db")
os.close(fd)
os.unlink(path)
T.DB_PATH = path
conn = T.db_connect()
fake_posts = [
    {"id": "1001", "ts": 1796250000.0, "text": "Hello world",
     "link": "https://x.com/elonmusk/status/1001"},
    {"id": "1002", "ts": 1796250060.0,
     "text": "Bitcoin cryptography upgrade is urgent",
     "link": "https://x.com/elonmusk/status/1002"},
]
T.fetch_all = lambda: (list(fake_posts), "https://example.test/feed")
T.run_poll(conn, {}, dry_run=True)   # seed run: no pushes expected
n = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
check("seed inserts all", n == 2, f"n={n}")
pushed = conn.execute(
    "SELECT COUNT(*) FROM posts WHERE pushed=1").fetchone()[0]
check("seed pushes nothing", pushed == 0)
fake_posts.append(
    {"id": "1003", "ts": 1796250120.0,
     "text": "Tesla stock is undervalued, bitcoin too",
     "link": "https://x.com/elonmusk/status/1003"})
T.run_poll(conn, {}, dry_run=True)   # second run: only 1003 is new
row = conn.execute(
    "SELECT tier, pushed FROM posts WHERE id='1003'").fetchone()
check("new tier1 post pushed (dry-run)", row == (1, 1), f"row={row}")
T.run_poll(conn, {}, dry_run=True)   # third run: nothing new
n = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
check("dedup keeps 3", n == 3, f"n={n}")

print("\nRESULT:", "ALL PASS" if not FAIL else f"FAILURES: {FAIL}")
sys.exit(1 if FAIL else 0)
