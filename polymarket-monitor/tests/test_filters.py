import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src import monitor  # noqa: E402


def row(**kw):
    base = {"event": "E", "eslug": "e", "tags": ["politics"], "q": "Q?", "slug": "q",
            "cur": 0.5, "out0": "Yes", "h1": 0.0, "d1": 0.0, "v24": 50000.0,
            "ev24": 50000.0, "end": None}
    base.update(kw)
    return base


def test_mover_basic():
    assert len(monitor.find_movers([row(d1=0.2)])) == 1
    assert len(monitor.find_movers([row(h1=0.05)])) == 1


def test_mover_rejects_settled():
    assert monitor.find_movers([row(d1=0.5, cur=0.99)]) == []
    assert monitor.find_movers([row(d1=-0.5, cur=0.01)]) == []


def test_mover_rejects_noise_tags_and_low_volume():
    assert monitor.find_movers([row(d1=0.5, tags=["weather", "recurring"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["games"])]) == []
    assert monitor.find_movers([row(d1=0.5, v24=1000.0)]) == []


def test_mover_rejects_entertainment():
    # Anthony 2026-11-20: entertainment/culture never pushes.
    assert monitor.find_movers([row(d1=0.5, tags=["pop-culture"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["movies", "box-office"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["celebrities"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["gaming", "streamer"])]) == []


def test_spike_and_new_reject_entertainment():
    r = row(v24=200000.0, tags=["pop-culture", "music"])
    assert monitor.find_spikes([r], set()) == []
    ent = {"id": "1", "title": "GTA thing", "slug": "gta",
           "tags": [{"slug": "pop-culture"}, {"slug": "gaming"}]}
    ok = {"id": "2", "title": "Election", "slug": "el",
          "tags": [{"slug": "politics"}]}
    assert monitor.find_new_events([ent], set()) == []
    assert monitor.find_new_events([ok], set()) == [ok]


def test_digest_rejects_entertainment():
    from datetime import datetime, timedelta, timezone
    ent = {"title": "Movie", "slug": "m", "tags": [{"slug": "pop-culture"}]}
    ok = {"title": "Election", "slug": "el", "tags": [{"slug": "politics"}]}
    assert monitor.hot_top([ent, ok]) == [ok]
    soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    ent_s = dict(ent, endDate=soon, volume24hr=999999.0, markets=[])
    ok_s = dict(ok, endDate=soon, volume24hr=300000.0, markets=[])
    titles = [e.get("title") for _, e, _, _ in monitor.settling([ent_s, ok_s])]
    assert titles == ["Election"]


def test_spike_excludes_movers():
    r = row(v24=200000.0)
    assert monitor.find_spikes([r], set()) == [r]
    assert monitor.find_spikes([r], {"q"}) == []


def test_due_for_alert_cooldown_expiry():
    import time
    now = time.time()
    state = {"alerted": {"m:q": {"price": 0.5, "metric": 0.5, "ts": now}}}
    assert monitor.due_for_alert(state, "m:q", 12) is False
    assert monitor.due_for_alert(state, "m:other", 12) is True
    old = {"alerted": {"m:q": {"ts": now - 13 * 3600}}}
    assert monitor.due_for_alert(old, "m:q", 12) is True


def test_mover_breakthrough_needs_1p5x_movement():
    import time
    now = time.time()
    # Last push: movement 20pt at price 50%. Inside the window a
    # repeat needs movement >= 30pt (1.5x) AND >=3pt fresh displacement.
    state = {"alerted": {"m:q": {"price": 0.50, "move": 0.20, "ts": now}}}
    assert monitor.layer_pass(state, "m:q", 12, row(d1=0.29, cur=0.60),
                              "mover", same_market=True) is False  # <1.5x
    assert monitor.layer_pass(state, "m:q", 12, row(d1=0.30, cur=0.60),
                              "mover", same_market=True) is True   # 1.5x
    assert monitor.layer_pass(state, "m:q", 12, row(d1=-0.35, cur=0.40),
                              "mover", same_market=True) is True   # reversal counts
    assert monitor.layer_pass(state, "m:q", 12, row(d1=0.35, cur=0.51),
                              "mover", same_market=True) is False  # price barely moved
    # Legacy record without a recorded movement cannot break through.
    legacy = {"alerted": {"m:q": {"price": 0.50, "metric": 0.50, "ts": now}}}
    assert monitor.layer_pass(legacy, "m:q", 12, row(d1=0.50, cur=0.80),
                              "mover", same_market=True) is False
    # After the window, any qualifying mover passes again.
    old = {"alerted": {"m:q": {"price": 0.50, "move": 0.20,
                                "ts": now - 13 * 3600}}}
    assert monitor.layer_pass(old, "m:q", 12, row(d1=0.11, cur=0.55),
                              "mover", same_market=True) is True


def test_spike_breakthrough_needs_1p5x_volume():
    import time
    now = time.time()
    state = {"alerted": {"s:q": {"price": 0.5, "metric": 150000.0,
                                 "v24": 150000.0, "ts": now}}}
    assert monitor.layer_pass(state, "s:q", 24, row(v24=200000.0),
                              "spike") is False   # any-rise no longer enough
    assert monitor.layer_pass(state, "s:q", 24, row(v24=225000.0),
                              "spike") is True    # 1.5x volume


def test_mover_rejects_all_sports():
    # 2026-12-15: sports never push — futures/championships too, not
    # just single games. Tag compare is case-insensitive ("EPL").
    assert monitor.find_movers([row(d1=0.5, tags=["sports", "nba"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["sports", "soccer"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["EPL", "soccer"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["esports", "dota-2"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["tennis"])]) == []
    assert monitor.find_movers([row(d1=0.5, tags=["nfl", "super-bowl"])]) == []


def test_sports_rejected_everywhere():
    r = row(v24=200000.0, tags=["sports", "basketball"])
    assert monitor.find_spikes([r], set()) == []
    sp = {"id": "9", "title": "NBA champion", "slug": "nba-champ",
          "tags": [{"slug": "sports"}, {"slug": "nba"}]}
    ok = {"id": "2", "title": "Election", "slug": "el",
          "tags": [{"slug": "politics"}]}
    assert monitor.find_new_events([sp], set()) == []
    assert monitor.hot_top([sp, ok]) == [ok]
    from datetime import datetime, timedelta, timezone
    soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    sp_s = dict(sp, endDate=soon, volume24hr=999999.0, markets=[])
    ok_s = dict(ok, endDate=soon, volume24hr=300000.0, markets=[])
    titles = [e.get("title") for _, e, _, _ in monitor.settling([sp_s, ok_s])]
    assert titles == ["Election"]


def test_family_key_strips_dates():
    a = monitor.family_key("us-x-iran-ceasefire-through-december-15-20261130")
    b = monitor.family_key("us-x-iran-ceasefire-through-december-31-20261130")
    assert a == b
    assert monitor.family_key("fed-rate-cut-by-629") == \
        monitor.family_key("fed-rate-cut-by-630")
    assert monitor.family_key("will-trump-meet-with-putin-by-2026") != \
        monitor.family_key("will-trump-meet-with-xi-by-2026")


def test_collapse_rows_one_per_event_and_family():
    r1 = row(slug="btc-dip-30k", eslug="what-price-will-bitcoin-hit")
    r2 = row(slug="btc-dip-35k", eslug="what-price-will-bitcoin-hit")
    r3 = row(slug="cease-15", eslug="ceasefire-through-december-15")
    r4 = row(slug="cease-18", eslug="ceasefire-through-december-18")
    r5 = row(slug="fed", eslug="fed-rate-cut-by-629")
    out = monitor.collapse_rows([r1, r2, r3, r4, r5])
    assert [r["slug"] for r in out] == ["btc-dip-30k", "cease-15", "fed"]


def test_event_cooldown_blocks_sibling_market():
    import time
    now = time.time()
    state = {"alerted": {
        "e:what-price-will-bitcoin-hit": {"ts": now, "move": 0.20,
                                          "v24": 100000.0},
        "f:" + monitor.family_key("what-price-will-bitcoin-hit"):
            {"ts": now, "move": 0.20, "v24": 100000.0},
    }}
    sibling = row(slug="btc-dip-40k", eslug="what-price-will-bitcoin-hit",
                  d1=0.25, cur=0.60)
    other = row(slug="fed-cut", eslug="fed-rate-cut-by-629", d1=0.25)
    # Sibling sub-market at 25pt < 1.5x of the event's 20pt: blocked.
    assert monitor.row_is_fresh(state, sibling, "mover", 12) is False
    assert monitor.row_is_fresh(state, other, "mover", 12) is True
    # Sibling at 31pt >= 1.5x of the event's last movement: pushes.
    big = row(slug="btc-dip-40k", eslug="what-price-will-bitcoin-hit",
              d1=0.31, cur=0.60)
    assert monitor.row_is_fresh(state, big, "mover", 12) is True


def test_seed_event_cooldowns_from_legacy_state():
    import time
    ts = time.time() - 600
    state = {"alerted": {"m:btc-dip-30k": {"ts": ts, "metric": 0.3}}}
    rows = [row(slug="btc-dip-30k", eslug="what-price-will-bitcoin-hit",
                d1=0.4)]
    monitor.seed_event_cooldowns(state, rows)
    assert state["alerted"]["e:what-price-will-bitcoin-hit"]["ts"] == ts
    # Baseline backfilled from the current row (move 0.40): the same
    # movement does not break through, 1.5x of it does.
    assert state["alerted"]["e:what-price-will-bitcoin-hit"]["move"] == 0.4
    assert monitor.row_is_fresh(state, rows[0], "mover", 12) is False
    big = row(slug="btc-dip-30k", eslug="what-price-will-bitcoin-hit",
              d1=0.61, cur=0.75)
    assert monitor.row_is_fresh(state, big, "mover", 12) is True
