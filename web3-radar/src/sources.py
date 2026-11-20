"""DeFiLlama fetching + radar filter/scoring. Stdlib only.

http_get carries the house patch pattern (gzip + 3 retries) used by
polymarket-monitor / global-deal-hunter: the egress proxy
intermittently truncates large uncompressed responses. The
/api.llama.fi/protocols payload is ~9 MB JSON, so gzip matters.
"""
import gzip
import http.client
import json
import math
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

from . import config as C

UA = {"User-Agent": "Mozilla/5.0 web3-radar",
      "Accept-Encoding": "gzip"}
INLINE_WAIT_MAX = 20


class RateLimitedError(Exception):
    def __init__(self, retry_after=None):
        super().__init__(f"rate limited (retry_after={retry_after})")
        self.retry_after = retry_after


def parse_retry_after(value, now=None):
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        dt = parsedate_to_datetime(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int(dt.timestamp() - (now or time.time())))
    except Exception:
        return None


def http_get(url, headers=None, timeout=60, retries=3):
    headers = dict(headers or UA)
    headers.setdefault("Accept-Encoding", "gzip")
    last_exc = None
    waited = False
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503):
                ra = parse_retry_after(
                    exc.headers.get("Retry-After") if exc.headers
                    else None)
                if ra is not None and ra <= INLINE_WAIT_MAX \
                        and not waited:
                    waited = True
                    time.sleep(ra)
                    continue
                raise RateLimitedError(ra)
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * attempt)
        except (http.client.IncompleteRead, urllib.error.URLError,
                OSError, ValueError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2 * attempt)
    # Curl fallback: the egress proxy intermittently truncates the
    # ~9 MB /protocols body for urllib (IncompleteRead at random
    # offsets, seen repeatedly 2026-11-19 evening) while curl
    # through the same proxy delivers it intact. Fleet pattern,
    # cf. global-deal-hunter. Rate-limit errors never reach here.
    try:
        import subprocess
        cmd = ["curl", "-s", "--compressed", "--max-time", str(timeout)]
        for k, v in headers.items():
            if k.lower() != "accept-encoding":
                cmd += ["-H", f"{k}: {v}"]
        cmd.append(url)
        out = subprocess.run(cmd, capture_output=True,
                             timeout=timeout + 10)
        if out.returncode == 0 and out.stdout:
            return out.stdout
    except Exception as exc:  # noqa: BLE001
        last_exc = exc
    raise last_exc


def potential_score(p):
    """Transparent score, max ~100 - see config.py for the formula."""
    tvl = p.get("tvl") or 0
    s = 0.0
    if tvl > 0:
        s += min(40.0, max(0.0, (math.log10(tvl) - 6) * 10))
    g = p.get("change_7d")
    if g:
        s += min(max(float(g), 0.0), 50.0) / 50.0 * 25.0
    if p.get("audits") not in (None, "", "0", 0):
        s += 15.0
    if (p.get("description") or "").strip():
        s += 7.0
    if (p.get("twitter") or "").strip():
        s += 7.0
    if (p.get("url") or "").strip():
        s += 6.0
    return round(s, 1)


def is_candidate(p):
    """Radar filter - see config.py. Returns True/False."""
    if p.get("symbol") != "-":
        return False
    if (p.get("tvl") or 0) < C.MIN_TVL:
        return False
    if p.get("category") in C.EXCLUDED_CATEGORIES:
        return False
    name = (p.get("name") or "").strip()
    if name in C.EXCLUDED_NAMES:
        return False
    if any(s in name for s in C.EXCLUDED_NAME_SUBSTRINGS):
        return False
    if "staked" in name.lower():
        return False  # staking wrapper of an issued asset
    return True


def parse_protocols(raw):
    """Raw /protocols JSON bytes -> filtered, scored project dicts."""
    data = json.loads(raw)
    out = []
    for p in data:
        if not is_candidate(p):
            continue
        out.append({
            "id": str(p.get("id") or p.get("slug") or p.get("name")),
            "slug": p.get("slug") or "",
            "name": p.get("name") or "",
            "category": p.get("category") or "",
            "chain": p.get("chain") or "",
            "chains": p.get("chains") or [],
            "tvl": float(p.get("tvl") or 0),
            "change_1d": p.get("change_1d"),
            "change_7d": p.get("change_7d"),
            "listed_at": p.get("listedAt"),
            "url": p.get("url") or "",
            "twitter": p.get("twitter") or "",
            "description": (p.get("description") or "")[:300],
            "score": potential_score(p),
        })
    out.sort(key=lambda r: -r["score"])
    return out


def fetch_radar(url=None):
    raw = http_get(url or C.API_URL,
                   headers={"User-Agent": UA["User-Agent"],
                            "Accept": "application/json",
                            "Accept-Encoding": "gzip"})
    return parse_protocols(raw)
