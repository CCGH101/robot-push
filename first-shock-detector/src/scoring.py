"""Deterministic scoring engine - a rule-ized implementation of the
frozen v2 rubric. Pure functions only (no I/O), so tests/selfcheck.py
can replay historical fixtures through exactly the code that runs live.

effective = (D1 + D2 + D3 + D4 + D5 + V2bonus) * D6_multiplier
push >= 15 | watch 12-14.9 | archive < 12   (rubric section 1 / V5)
"""
import re

from . import config as C


def score_scheduled(kind, actual, consensus, previous=None, prev2=None,
                    trend_flip=False, vix=None):
    """Score a scheduled data release once its actual value is known.

    D2=3 (official source), D5=3 (published fact) per rubric.
    D1 from |actual-consensus| / sigma (config), D3 by information
    increment: a release that reverses the prevailing trend/narrative
    scores 3 (rubric: 'overturns consensus built over >=2 releases');
    a clearly informative surprise scores 2; an in-line, trend-
    confirming release scores 1 (it is the 12th print of the same
    story - low increment even though the series is monthly).
    trend_flip may be passed explicitly (caller computed it from the
    stored series history) - otherwise it is derived here from
    actual/previous/prev2 direction changes.
    Returns dict with dims, effective, band.
    """
    cfg = C.SCHEDULED_EVENTS[kind]
    surprise = actual - consensus
    # round before banding: 0.6-0.5 must give z=1.0, not 0.9999...
    z = round(abs(surprise) / cfg["sigma"], 4) if cfg["sigma"] else 0.0
    d1 = C.d1_from_z(z)
    if not trend_flip and previous is not None and prev2 is not None:
        d_now = actual - previous
        d_prev = previous - prev2
        trend_flip = (d_now > 0) != (d_prev > 0) and d_now != 0 and d_prev != 0
    if trend_flip:
        d3 = 3
    elif z >= 0.5:
        d3 = 2
    else:
        d3 = 1
    dims = {"d1": d1, "d2": 3, "d3": d3, "d4": cfg["d4"], "d5": 3, "v2": 0}
    mult = C.vix_multiplier(vix)
    eff = round(sum(dims.values()) * mult, 1)
    return {"kind": kind, "surprise": surprise, "z": round(z, 2),
            "dims": dims, "mult": mult, "effective": eff,
            "band": C.band(eff)}


def score_earnings(symbol, eps_actual, eps_forecast, surprise_pct=None,
                   guidance_dev_pct=None, vix=None):
    """Score a watchlist earnings release.

    D1 is driven by GUIDANCE deviation first (rubric/case evidence:
    NVDA 2023-05 moved on a +53% guidance raise, not on the EPS beat),
    then by EPS surprise %. D4 = 1 for a heavyweight single name;
    raised to 2 only when the surprise is extreme enough (D1=3) to
    reprice a whole narrative chain (AI capex chain for ai_chain
    symbols). D3: routine trend-confirming print = 1; meaningful
    surprise = 2; narrative-first-confirmation (guidance shock) = 3.
    An ordinary beat MUST stay < 12 (full-run archetype R6).
    """
    if surprise_pct is None and eps_forecast:
        surprise_pct = (eps_actual - eps_forecast) / abs(eps_forecast) * 100.0
    surprise_pct = surprise_pct or 0.0
    ai = C.EARNINGS_WATCHLIST.get(symbol, {}).get("ai_chain", False)
    g = guidance_dev_pct
    if g is not None and abs(g) >= 20:
        d1 = 3
    elif (g is not None and abs(g) >= 10) or abs(surprise_pct) >= 30:
        d1 = 2
    elif abs(surprise_pct) >= 3:
        d1 = 1
    else:
        d1 = 0
    if g is not None and abs(g) >= 20:
        d3 = 3
    elif d1 >= 1:
        d3 = 2 if abs(surprise_pct) >= 10 or (g is not None and abs(g) >= 10) else 1
    else:
        d3 = 1
    d4 = 2 if (d1 == 3 and ai) else 1
    dims = {"d1": d1, "d2": 3, "d3": d3, "d4": d4, "d5": 3, "v2": 0}
    mult = C.vix_multiplier(vix)
    eff = round(sum(dims.values()) * mult, 1)
    return {"symbol": symbol, "surprise_pct": round(surprise_pct, 2),
            "dims": dims, "mult": mult, "effective": eff,
            "band": C.band(eff)}


def match_template(title):
    """Return the first template whose regex groups ALL match, else None."""
    text = title.lower()
    for tpl in C.TEMPLATES:
        if all(re.search(g, text) for g in tpl["groups"]):
            return tpl
    return None


def is_rumor_framed(title, source_id):
    """A market-moving claim framed as social/unverified transmission.
    Rubric: social-first items are capped (D2<=1) and unverified claims
    get D5=0. This deployment connects no social source, so in live use
    this triggers only when a connected headline itself attributes the
    claim to social posts / unconfirmed reports."""
    text = title.lower()
    if source_id == "social":
        hinted = True
    else:
        hinted = any(re.search(h, text) for h in C.RUMOR_SOURCE_HINTS)
    if not hinted:
        return False
    return any(re.search(p, text) for p in C.RUMOR_CLAIM_PATTERNS)


def d3_cap_for_occurrence(occ):
    for limit, cap in C.D3_OCCURRENCE_CAP:
        if occ <= limit:
            return cap
    return 0


def score_headline(title, source_id, prior_90d_same_template=0, vix=None,
                   template=None):
    """Score a non-scheduled headline (RSS / EDGAR / official feeds).

    D2 from source tier (config.SOURCE_D2; social capped at 1 by the
    rubric). D3 starts at the template baseline and is decayed by the
    local archive's 90-day same-template occurrence count (rubric D3:
    1st=3, 2-3rd=2, 4-6th=1, >6=0). Rumor-framed items are hard-capped
    at config.UNVERIFIED_RUMOR_CAP regardless of multiplier.
    Returns None when no template matches (stored, unscored).
    """
    tpl = template or match_template(title)
    if tpl is None:
        return None
    d2 = C.SOURCE_D2.get(source_id, 1)
    occ = prior_90d_same_template + 1
    d3 = min(tpl["d3"], d3_cap_for_occurrence(occ))
    dims = {"d1": tpl["d1"], "d2": d2, "d3": d3, "d4": tpl["d4"],
            "d5": tpl["d5"], "v2": 0}
    mult = C.vix_multiplier(vix)
    eff = round(sum(dims.values()) * mult, 1)
    rumor = is_rumor_framed(title, source_id)
    if rumor:
        dims = {"d1": dims["d1"], "d2": min(d2, 1), "d3": dims["d3"],
                "d4": dims["d4"], "d5": 0, "v2": 0}
        eff = round(min(sum(dims.values()) * mult, C.UNVERIFIED_RUMOR_CAP), 1)
    return {"template": tpl["id"], "label": tpl["label"], "dims": dims,
            "mult": mult, "effective": eff, "band": C.band(eff),
            "rumor_capped": rumor}


def score_fomc_statement(diff_ratio, vix=None):
    """Fed statement scored via V1 guidance logic, proxied by the
    textual diff vs the previous statement (live system has no CME
    fed-funds futures feed to measure the implied-path shift directly;
    this proxy is documented in DEPLOY_REPORT).

    diff_ratio >= 0.18: statement materially rewritten -> treated as a
    guidance reset: D1=3, D5=2 (prepared-text path commitment, rubric
    V1). Otherwise an in-line statement: D1=1, D5=2.
    D2=3 (Fed document), D3=2, D4=3 (discount rate for the whole market).
    """
    if diff_ratio >= 0.18:
        d1, note = 3, "声明文本大幅改写(V1指引重置代理)"
    else:
        d1, note = 1, "声明与上期大体一致"
    dims = {"d1": d1, "d2": 3, "d3": 2, "d4": 3, "d5": 2, "v2": 0}
    mult = C.vix_multiplier(vix)
    eff = round(sum(dims.values()) * mult, 1)
    return {"dims": dims, "mult": mult, "effective": eff,
            "band": C.band(eff), "note": note,
            "diff_ratio": round(diff_ratio, 3)}
