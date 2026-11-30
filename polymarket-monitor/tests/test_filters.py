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


def test_due_for_alert_cooldown():
    import time
    state = {"alerted": {"m:q": {"price": 0.5, "metric": 0.5, "ts": time.time()}}}
    # movers: inside the window only an upward break of >= 5pt re-alerts
    assert monitor.due_for_alert(state, "m:q", 0.52, 6, 0.05) is False  # small rise
    assert monitor.due_for_alert(state, "m:q", 0.60, 6, 0.05) is True   # broke up >= 5pt
    assert monitor.due_for_alert(state, "m:q", 0.40, 6, 0.05) is False  # fell 10pt: no re-alert
    assert monitor.due_for_alert(state, "m:other", 0.5, 6, 0.05) is True


def test_due_for_alert_spike_volume():
    import time
    state = {"alerted": {"s:q": {"price": 0.5, "metric": 150000.0, "ts": time.time()}}}
    # spikes: inside the window only a higher 24h volume re-alerts
    assert monitor.due_for_alert(state, "s:q", 140000.0, 12) is False
    assert monitor.due_for_alert(state, "s:q", 150000.0, 12) is False  # equal is not a break
    assert monitor.due_for_alert(state, "s:q", 160000.0, 12) is True
