#!/usr/bin/env python3
"""Self-check: (1) synthetic clustering + burst-rule cases against a
throwaway DB (dry-run, nothing is sent); (2) live feed fetch counts.
Run: python3 tests/selfcheck.py [--live-only]"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
from src import detector as D
from src import config as C

FAIL = []


def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
    if not cond:
        FAIL.append(name)


def fresh_conn():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.unlink(path)
    D.DB_PATH = path
    return D.db_connect()


def feed_items(conn, cases):
    """cases: [(outlet, title, minutes_ago)] -> insert + cluster."""
    now = time.time()
    fresh = []
    for outlet, title, ago in cases:
        it = {"title": title, "link": f"https://example.com/{abs(hash(title))%99999}",
              "guid": f"guid-{outlet}-{abs(hash(title))%999999}",
              "pub_ts": now - ago * 60}
        D.insert_item(conn, outlet, "test", it, seeded=0)
        fresh.append((outlet, "test", it))
    conn.commit()
    D.assign_clusters(conn, fresh)


def alerted_count(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM clusters WHERE alerted=1").fetchone()[0]


def cluster_count(conn):
    return conn.execute("SELECT COUNT(*) FROM clusters").fetchone()[0]


QUAKE = [
    ("BBC", "Magnitude 7.2 earthquake strikes northern Japan, tsunami warning issued", 12),
    ("Al Jazeera", "Strong 7.2 quake hits Japan coast as tsunami alert issued", 6),
    ("NHK", "Earthquake of magnitude 7.2 off northern Japan prompts tsunami warning", 0),
]

# 1) same event, 3 outlets, 12-min span -> ONE cluster, MUST alert
conn = fresh_conn()
feed_items(conn, QUAKE)
check("quake: paraphrases cluster together", cluster_count(conn) == 1,
      f"clusters={cluster_count(conn)}")
for cid, in conn.execute("SELECT id FROM clusters"):
    D.evaluate_cluster(conn, {}, cid, dry_run=True)
check("quake: burst 3 outlets/12min alerts", alerted_count(conn) == 1)

# 2) same headlines but spread over 90 min -> NO alert (not sudden)
conn = fresh_conn()
slow = [(o, t, a) for (o, t, _a), a in zip(QUAKE, (90, 45, 0))]
feed_items(conn, slow)
for cid, in conn.execute("SELECT id FROM clusters"):
    D.evaluate_cluster(conn, {}, cid, dry_run=True)
check("slow drip 90min: no alert", alerted_count(conn) == 0,
      f"clusters={cluster_count(conn)}")

# 3) only 2 outlets -> NO alert
conn = fresh_conn()
feed_items(conn, QUAKE[:2])
for cid, in conn.execute("SELECT id FROM clusters"):
    D.evaluate_cluster(conn, {}, cid, dry_run=True)
check("2 outlets only: no alert", alerted_count(conn) == 0)

# 4) different events must NOT merge (Japan 7.2 vs Chile 6.1 vs Fed)
conn = fresh_conn()
feed_items(conn, [
    QUAKE[0],
    ("BBC", "Magnitude 6.1 earthquake hits southern Chile coast", 5),
    ("CNBC", "Fed holds interest rates steady, Powell signals caution on cuts", 3),
])
check("distinct events stay separate", cluster_count(conn) == 3,
      f"clusters={cluster_count(conn)}")

# 5) routine sports burst (3 outlets/10min) -> NO alert (needs 5)
conn = fresh_conn()
feed_items(conn, [
    ("BBC", "Arsenal beat Chelsea 2-1 in Premier League London derby", 10),
    ("Guardian", "Premier League: Arsenal defeat Chelsea in derby thriller", 5),
    ("Sky News", "Chelsea lose to Arsenal as Premier League title race heats up", 0),
])
for cid, in conn.execute("SELECT id FROM clusters"):
    D.evaluate_cluster(conn, {}, cid, dry_run=True)
check("routine sports 3 outlets: no alert", alerted_count(conn) == 0,
      f"clusters={cluster_count(conn)}")

# 6) 4 outlets over 50 min (non-severity) -> alert via broad rule
conn = fresh_conn()
feed_items(conn, [
    ("BBC", "Central bank governor resigns amid corruption investigation", 50),
    ("Guardian", "Governor of central bank steps down over corruption probe", 30),
    ("Al Jazeera", "Central bank chief resigns as corruption investigation widens", 15),
    ("France 24", "Central bank governor quits amid corruption investigation", 0),
])
ncl = cluster_count(conn)
for cid, in conn.execute("SELECT id FROM clusters"):
    D.evaluate_cluster(conn, {}, cid, dry_run=True)
check("broad 4 outlets/50min alerts", alerted_count(conn) == 1,
      f"clusters={ncl}")

if "--live-only" not in sys.argv and "--no-live" not in sys.argv:
    print("\n--- live feeds ---")
    from src import sources
    ok = 0
    for fid, outlet, url, _t in C.FEEDS:
        try:
            items = sources.fetch_feed(url)
            print(f"{fid:16} {len(items):4} items")
            ok += 1 if items else 0
            if not items:
                FAIL.append(f"live:{fid} empty")
        except Exception as exc:
            print(f"{fid:16} ERROR {str(exc)[:80]}")
            FAIL.append(f"live:{fid}")
    check("live feeds with items >= 20/24", ok >= 20, f"ok={ok}")

print("\nRESULT:", "ALL PASS" if not FAIL else f"FAILURES: {FAIL}")
sys.exit(1 if FAIL else 0)
