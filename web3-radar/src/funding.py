"""Funding evaluation for web3-radar (added 2026-11-19).

Why this exists: TVL/growth alone cannot tell a backed project from
an anonymous fork. Each candidate now also gets a FUNDING verdict -
how much it raised, from whom, in which round, at what valuation -
sourced from RootData, the Web3 asset database that tracks project
fundraising rounds and investor lists.

SOURCE CHOICE (verified live 2026-11-19):
- DeFiLlama /raises would have been the natural same-source pick,
  but it moved behind the Pro API (HTTP 402, $300/mo) - unusable.
- CryptoRank funding rounds start at its $475/mo Pro plan.
- RootData's skill API (https://api.rootdata.com/open/skill/*)
  auto-issues an anonymous key with NO registration
  (POST /open/skill/init {} -> {"api_key": "rdsk_..."}), allows
  ~200 req/min, and returns exactly what is needed:
    ser_inv   name search -> project id (exact-match enforced here)
    get_item  total_funding + full investor list
    get_fac   per-project rounds (round name, amount, valuation,
              date, investors with lead_investor flags) - sparse for
              older projects, treated as a bonus, never required.
- The auto key is cached in the radar DB's meta table so it is
  issued once, not per round. An explicit ROOTDATA_SKILL_KEY in
  .env wins when present. Keys are never logged.

COST DISCIPLINE: a full lookup is 2-3 calls and funding barely
changes week to week, so results are cached per project for
FUNDING_TTL_DAYS and each poll round enriches at most
ENRICH_PER_ROUND projects (new projects first, then the
highest-potential uncached ones). The whole 430-candidate board is
covered after ~a day of rounds; after that a round only refreshes
due entries and newcomers.

FUNDING SCORE (transparent, 0-100) - see funding_score():
  - scale    0-50: log10(total_raised): $1M=12.5, $10M=25,
             $100M=37.5, $1B=50 (any disclosed amount floors at 5)
  - backers  0-40: tier-1 institutions dominate (1家=24, 2家=32,
             3+家=40; a tier-1 LEAD adds +5 inside the cap),
             tier-2 only: 1家=12, 2+家=16; any other named
             investors: up to 10 by count
  - rounds   0-10: disclosed rounds 3+=10, 2=8, 1=6; a disclosed
             total with no round detail still earns 4
  Grade: S>=75, A>=60, B>=40, C>=20, D>0, none = 未披露.
COMBINED SCORE used for ranking/push order:
  funding known  -> 0.7 * potential + 0.3 * funding_score
  funding unknown (not in RootData / nothing disclosed)
                 -> potential score unchanged (unknown is neutral,
                    it is NOT scored as zero funding)
"""
import gzip
import http.client
import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.request

from . import config as C
from .common import log, meta_get, meta_set

RD_BASE = "https://api.rootdata.com/open/skill"
ENRICH_PER_ROUND = 25          # max projects enriched per poll round
ENRICH_DEADLINE_S = 240        # hard wall-clock budget per round
FUNDING_TTL_DAYS = 7           # cache lifetime for one project's data
RD_TIMEOUT = 15

# ---------------------------------------------------------------- tiers
# Normalised (lowercase, punctuation stripped) investor names.
# Tier 1: institutions whose lead alone materially de-risks a
# pre-token project. Tier 2: well-known crypto funds / strategic
# backers. Matching is by normalised equality or containment of the
# canonical short name (e.g. "a16z crypto" contains "a16z").
TIER1_INVESTORS = {
    "a16z", "andreessen horowitz", "paradigm", "sequoia capital",
    "sequoia", "binance labs", "yzi labs", "coinbase ventures",
    "pantera capital", "pantera", "polychain capital", "polychain",
    "dragonfly", "lightspeed venture partners", "lightspeed",
    "multicoin capital", "multicoin", "haun ventures",
    "founders fund", "bain capital crypto", "general catalyst",
    "ribbit capital", "intercontinental exchange", "apollo",
    "apollo global management", "tiger global", "softbank",
    "temasek", "gicm", "standard chartered", "goldman sachs",
    "jpmorgan", "morgan stanley", "blackrock", "fidelity",
    "circle ventures", "galaxy digital", "galaxy",
    "jump crypto", "wintermute", "coinfund", "variant",
    "1kx", "hack vc", "electric capital",
}
TIER2_INVESTORS = {
    "hashkey capital", "hashkey", "animoca brands", "animoca",
    "framework ventures", "arrington capital", "parafi capital",
    "robot ventures", "lemniscap", "portal ventures", "faction",
    "blockchain capital", "cyber fund", "fprime capital",
    "f-prime capital", "laser digital", "okx ventures",
    "bybit", "kucoin ventures", "gate labs", "huobi ventures",
    "htx ventures", "bitget", "foresight ventures",
    "sevenx ventures", "maven 11", "placeholder", "delphi digital",
    "delphi ventures", "spartan group", "nascent", "primitive ventures",
    "p2p capital", "symbolic capital", "dao5", "primitive",
    "rockawayx", "mh ventures", "waterdrip capital",
    "ld capital", "ngc ventures", "web3com ventures",
    "amber group", "gsr", "dwf labs", "iosg ventures",
}


def _norm(name):
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _compact(name):
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def investor_tier(name):
    """0 = unknown/other, 1 = tier-1, 2 = tier-2."""
    n = _norm(name)
    if not n:
        return 0
    for t in TIER1_INVESTORS:
        if n == t or n.startswith(t + " ") or (" " + t + " ") in (" " + n + " "):
            return 1
    for t in TIER2_INVESTORS:
        if n == t or n.startswith(t + " ") or (" " + t + " ") in (" " + n + " "):
            return 2
    return 0


# ---------------------------------------------------------------- score
def funding_score(total_raised, investors, lead_investors=None,
                  rounds=0):
    """(score 0-100, grade). total_raised None/0 + no investors
    means 'no disclosed funding' and returns (None, None): unknown
    is neutral, never a zero."""
    investors = investors or []
    lead_investors = lead_investors or []
    if not total_raised and not investors:
        return None, None
    # Thin-data guard (live case 2026-11-19: stHYPE had no amount
    # and a single non-fund 'investor'): an amount-less record with
    # no tier-1/tier-2 backer and no tier lead is not evidence of
    # funding - treat it as unknown, not as a near-zero score.
    if not total_raised:
        named = list(investors) + list(lead_investors)
        if not any(investor_tier(i) in (1, 2) for i in named):
            return None, None
    s = 0.0
    if total_raised:
        s += max(5.0, min(50.0, (math.log10(total_raised) - 5) * 12.5))
    tiers = [investor_tier(i) for i in investors]
    t1 = sum(1 for t in tiers if t == 1)
    t2 = sum(1 for t in tiers if t == 2)
    if t1 >= 3:
        backers = 40.0
    elif t1 == 2:
        backers = 32.0
    elif t1 == 1:
        backers = 24.0
    elif t2 >= 2:
        backers = 16.0
    elif t2 == 1:
        backers = 12.0
    elif investors:
        backers = min(10.0, 3.0 + len(investors))
    else:
        backers = 0.0
    if any(investor_tier(i) == 1 for i in lead_investors) and t1:
        backers = min(40.0, backers + 5.0)
    s += backers
    if rounds >= 3:
        s += 10.0
    elif rounds == 2:
        s += 8.0
    elif rounds == 1:
        s += 6.0
    elif total_raised:
        s += 4.0
    s = round(min(100.0, s), 1)
    grade = ("S" if s >= 75 else "A" if s >= 60 else "B" if s >= 40
             else "C" if s >= 20 else "D")
    return s, grade


def combined_score(potential, f_score):
    if f_score is None:
        return potential
    return round(0.7 * potential + 0.3 * f_score, 1)


def fmt_usd(v):
    if not v:
        return "-"
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    if v >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:,.0f}"


# ------------------------------------------------------- RootData client
class RootData:
    """Minimal skill-API client. Key from .env ROOTDATA_SKILL_KEY,
    else the radar DB meta cache, else auto-init (once). All
    failures return None - funding must never break a poll round."""

    def __init__(self, conn=None, env=None):
        self.conn = conn
        self.key = (env or {}).get("ROOTDATA_SKILL_KEY") or None
        if not self.key and conn is not None:
            self.key = meta_get(conn, "rootdata_skill_key")
        self._init_tried = False

    # -- transport: urllib first, curl fallback (the egress proxy
    # intermittently truncates / stalls urllib POSTs to some CDNs;
    # the fleet's proven pattern, cf. global-deal-hunter).
    def _post_raw(self, url, body, key=None):
        headers = {"Content-Type": "application/json",
                   "User-Agent": "Mozilla/5.0 web3-radar"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = json.dumps(body).encode()
        last = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, data=data,
                                             headers=headers,
                                             method="POST")
                with urllib.request.urlopen(req, timeout=RD_TIMEOUT) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw.decode("utf-8", "ignore"))
            except Exception as exc:  # noqa: BLE001 - best effort source
                last = exc
                time.sleep(1 + attempt)
        try:  # curl fallback
            cmd = ["curl", "-s", "--max-time", str(RD_TIMEOUT + 5),
                   "-X", "POST", "-H", "Content-Type: application/json"]
            if key:
                cmd += ["-H", f"Authorization: Bearer {key}"]
            cmd += ["-d", data.decode(), url]
            out = subprocess.run(cmd, capture_output=True, timeout=RD_TIMEOUT + 10)
            if out.returncode == 0 and out.stdout:
                return json.loads(out.stdout.decode("utf-8", "ignore"))
        except Exception as exc:  # noqa: BLE001
            last = exc
        log(f"rootdata POST failed {url.rsplit('/', 1)[-1]}: "
            f"{type(last).__name__}: {str(last)[:120]}")
        return None

    def _ensure_key(self):
        if self.key or self._init_tried:
            return bool(self.key)
        self._init_tried = True
        resp = self._post_raw(f"{RD_BASE}/init", {})
        key = (resp or {}).get("api_key") or \
            ((resp or {}).get("data") or {}).get("api_key")
        if key:
            self.key = key
            if self.conn is not None:
                meta_set(self.conn, "rootdata_skill_key", key)
            log("rootdata skill key auto-initialised and cached")
            return True
        return False

    def post(self, endpoint, body):
        if not self._ensure_key():
            return None
        resp = self._post_raw(f"{RD_BASE}/{endpoint}", body, self.key)
        if resp is not None and resp.get("result") != 200:
            # Stale/invalid cached key: re-init once and retry.
            if self.conn is not None:
                meta_set(self.conn, "rootdata_skill_key", "")
            self.key = None
            self._init_tried = False
            if self._ensure_key():
                resp = self._post_raw(f"{RD_BASE}/{endpoint}", body,
                                      self.key)
        if resp is None or resp.get("result") != 200:
            return None
        return resp.get("data")

    # -- domain calls ------------------------------------------------
    _SUFFIXES = ("protocol", "finance", "network", "labs", "io",
                 "fi", "app", "xyz")

    def match_project(self, name):
        """RootData project entry for `name`, or None. A match must
        be exact after normalisation (or differ only by a generic
        suffix / spacing) - a fuzzy first hit would attribute one
        project's funding to another, which is worse than none."""
        data = self.post("ser_inv", {"query": name})
        if not data:
            return None
        projs = [d for d in data if d.get("type") == 1]
        target_c = _compact(name)
        for d in projs:
            if _compact(d.get("name")) == target_c:
                return d
        for d in projs:
            cand = _compact(d.get("name"))
            for suf in self._SUFFIXES:
                if cand == target_c + suf or target_c == cand + suf:
                    return d
        return None

    def lookup(self, name):
        """Full funding dict for a project name, or None when
        RootData has no exact project. Keys: rd_id, matched_name,
        total_raised, investors, lead_investors, rounds,
        latest_round, latest_date, latest_amount, valuation."""
        m = self.match_project(name)
        if not m:
            return None
        rd_id = m.get("id")
        out = {"rd_id": rd_id, "matched_name": m.get("name"),
               "total_raised": None, "investors": [],
               "lead_investors": [], "rounds": 0,
               "latest_round": None, "latest_date": None,
               "latest_amount": None, "valuation": None}
        det = self.post("get_item", {"project_id": rd_id,
                                     "include_team": False,
                                     "include_investors": True})
        if det:
            tf = det.get("total_funding")
            out["total_raised"] = float(tf) if tf else None
            seen, invs = set(), []
            for i in det.get("investors") or []:
                nm = (i.get("name") or "").strip()
                if nm and _compact(nm) not in seen:
                    seen.add(_compact(nm))
                    invs.append(nm)
            out["investors"] = invs
        fac = self.post("get_fac", {"page": 1, "page_size": 20,
                                    "project_id": rd_id})
        items = (fac or {}).get("items") or []
        if items:
            out["rounds"] = int((fac or {}).get("total") or len(items))
            items_sorted = sorted(
                items, key=lambda it: it.get("published_time") or "",
                reverse=True)
            latest = items_sorted[0]
            out["latest_round"] = latest.get("rounds")
            out["latest_date"] = latest.get("published_time")
            out["latest_amount"] = latest.get("amount")
            vals = [it.get("valuation") for it in items
                    if it.get("valuation")]
            out["valuation"] = max(vals) if vals else None
            fac_total = sum(it.get("amount") or 0 for it in items)
            if not out["total_raised"] and fac_total:
                out["total_raised"] = float(fac_total)
            leads, seen_l = [], set()
            for it in items:
                for iv in it.get("invests") or []:
                    if iv.get("lead_investor"):
                        nm = (iv.get("name") or "").strip()
                        if nm and _compact(nm) not in seen_l:
                            seen_l.add(_compact(nm))
                            leads.append(nm)
            out["lead_investors"] = leads
            # Round investors enrich the item list when it is empty.
            if not out["investors"]:
                seen2 = set(out["investors"])
                for it in items:
                    for iv in it.get("invests") or []:
                        nm = (iv.get("name") or "").strip()
                        if nm and _compact(nm) not in seen2:
                            seen2.add(_compact(nm))
                            out["investors"].append(nm)
        return out


# ------------------------------------------------------------ enrichment
def ensure_funding_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS funding_cache(
        project_id TEXT PRIMARY KEY, rd_id INT, matched_name TEXT,
        total_raised REAL, investors TEXT, lead_investors TEXT,
        rounds INT, latest_round TEXT, latest_date TEXT,
        latest_amount REAL, valuation REAL,
        funding_score REAL, grade TEXT, checked_ts REAL)""")
    conn.commit()


def _cache_row(conn, project_id):
    r = conn.execute(
        "SELECT total_raised, investors, lead_investors, rounds,"
        " latest_round, latest_date, latest_amount, valuation,"
        " funding_score, grade, checked_ts FROM funding_cache"
        " WHERE project_id=?", (project_id,)).fetchone()
    if not r:
        return None
    return {"total_raised": r[0],
            "investors": json.loads(r[1] or "[]"),
            "lead_investors": json.loads(r[2] or "[]"),
            "rounds": r[3], "latest_round": r[4], "latest_date": r[5],
            "latest_amount": r[6], "valuation": r[7],
            "funding_score": r[8], "grade": r[9], "checked_ts": r[10]}


def enrich_projects(conn, projects, env=None, new_ids=None,
                    limit=ENRICH_PER_ROUND, now_ts=None):
    """Attach a 'funding' dict to project dicts (from cache when
    fresh, from RootData when due). New projects are enriched
    first, then the highest-potential due ones, up to `limit`
    lookups / ENRICH_DEADLINE_S per round. Returns stats dict.
    Never raises: any failure leaves funding=None (unknown)."""
    ensure_funding_table(conn)
    now_ts = now_ts or time.time()
    ttl = FUNDING_TTL_DAYS * 86400
    new_ids = set(new_ids or [])
    stats = {"lookups": 0, "hits": 0, "known": 0}
    # 1) serve fresh cache for everyone
    due = []
    for p in projects:
        cached = _cache_row(conn, p["id"])
        if cached and now_ts - (cached["checked_ts"] or 0) <= ttl:
            p["funding"] = cached
            if cached["funding_score"] is not None:
                stats["known"] += 1
        else:
            p["funding"] = cached  # stale copy still shown this round
            due.append(p)
    if not due or limit <= 0:
        _flatten(projects)
        return stats
    due.sort(key=lambda p: (p["id"] not in new_ids, -p["score"]))
    rd = RootData(conn, env)
    deadline = time.time() + ENRICH_DEADLINE_S
    for p in due:
        if stats["lookups"] >= limit or time.time() > deadline:
            break
        stats["lookups"] += 1
        try:
            data = rd.lookup(p["name"])
        except Exception as exc:  # noqa: BLE001
            log(f"funding lookup failed {p['name']}: {exc}")
            data = None
        if data is None:
            # Not found in RootData: cache the miss so we do not
            # re-search it every round (TTL still applies).
            conn.execute(
                "INSERT OR REPLACE INTO funding_cache VALUES"
                " (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["id"], None, None, None, "[]", "[]", 0, None, None,
                 None, None, None, None, now_ts))
            conn.commit()
            p["funding"] = _cache_row(conn, p["id"])
            continue
        stats["hits"] += 1
        f_score, grade = funding_score(
            data["total_raised"], data["investors"],
            data["lead_investors"], data["rounds"])
        conn.execute(
            "INSERT OR REPLACE INTO funding_cache VALUES"
            " (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (p["id"], data["rd_id"], data["matched_name"],
             data["total_raised"], json.dumps(data["investors"]),
             json.dumps(data["lead_investors"]), data["rounds"],
             data["latest_round"], data["latest_date"],
             data["latest_amount"], data["valuation"],
             f_score, grade, now_ts))
        conn.commit()
        p["funding"] = _cache_row(conn, p["id"])
        if f_score is not None:
            stats["known"] += 1
        time.sleep(0.3)
    _flatten(projects)
    return stats


def _flatten(projects):
    for p in projects:
        f = p.get("funding") or {}
        p["combined"] = combined_score(p["score"], f.get("funding_score"))
        p["funding_score"] = f.get("funding_score")
        p["funding_grade"] = f.get("grade")
        p["total_raised"] = f.get("total_raised")
        p["funding_investors"] = f.get("investors") or []
        p["funding_leads"] = f.get("lead_investors") or []
        p["funding_rounds"] = f.get("rounds") or 0
        p["funding_latest_round"] = f.get("latest_round")
        p["funding_latest_date"] = f.get("latest_date")
        p["funding_valuation"] = f.get("valuation")
