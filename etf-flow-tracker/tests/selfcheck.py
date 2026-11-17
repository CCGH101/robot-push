#!/usr/bin/env python3
"""Self-check for signal math on fixture data (no network, no DB)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.flow_daily import signed_streak, cum, btc_score, tier_of

fails = []


def check(name, got, want):
    ok = got == want
    print(f"{'OK ' if ok else 'FAIL'} {name}: got {got!r} want {want!r}")
    if not ok:
        fails.append(name)


check("streak inflow", signed_streak([5, -3, 10, 20, 30]), 3)
check("streak outflow", signed_streak([5, -3, -10, -20]), -3)
check("streak zero-last", signed_streak([5, -3, 0]), 0)
check("streak empty", signed_streak([]), 0)
check("cum7", cum([1] * 10, 7), 7)
check("cum30 short", cum([2] * 10, 30), 20)
check("tier +60", tier_of(60), "🟢🟢 强跟多")
check("tier +25", tier_of(25), "🟢 跟多观察")
check("tier 0", tier_of(0), "⚪ 中性")
check("tier -25", tier_of(-25), "🟠 减仓避险")
check("tier -60", tier_of(-60), "🔴 强避险")

# Fixture A: calm positive regime -> cum terms only: +15 +10 = +25
flows = [100.0] * 30
score, tier, parts = btc_score(flows, {"IBIT": 50.0})
check("score calm-long (streak>=5 also fires +20 => 45)", score, 45)

# Fixture B: current live-like: cum7/cum30 negative, streak broken (+1),
# no extremes -> -25 boundary 减仓避险
flows = ([200.0] * 20 + [-300.0] * 7 + [-185.4, 7.9])
# last30 sum: 20*200 -7*300 -185.4 +7.9 = 1722.5 >0 -> not the live case;
# build explicit live-like series instead:
flows = [-100.0] * 23 + [-411.9, -201.0, -95.0, -299.8, -284.1, -185.4, 7.9]
score, tier, parts = btc_score(flows, {"IBIT": 76.5})
check("score live-like Nov-2026", score, -25)
check("tier live-like Nov-2026", tier, "🟠 减仓避险")

# Fixture C: extreme outflow p95 in last 3 + IBIT-led + all-negative regime
flows = [50.0] * 27 + [-100.0, -800.0, -200.0]
score, tier, parts = btc_score(flows, {"IBIT": -150.0})
# cum30 = 27*50-1100=250>0 (+15); cum7 = 50*4-1100=-900<0 (-10);
# extreme p95 -40; streak -3 (no dual); IBIT-led: -150 <= 0.5*-200=-100 yes -15
check("score extreme+led", score, 15 - 10 - 40 - 15)

# Fixture D: rotation day neutralizer
flows = [50.0] * 29 + [-200.0]
score, tier, parts = btc_score(flows, {"IBIT": 30.0})
# cum30 = 29*50-200=1250>0 +15; cum7 = 50*6-200=100>0 +10; rotation +10
check("score rotation", score, 35)

print("\nSELFCHECK", "FAILED" if fails else "PASSED")
sys.exit(1 if fails else 0)
