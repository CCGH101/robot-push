#!/usr/bin/env python3
"""Self-check for tracking math on fixture data (no network, no DB).

v3 (2026-11-18): follow-score tests removed with the feature itself
(user cancelled all follow functionality — tracking only)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.flow_daily import signed_streak, cum, flow_percentile, pearson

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

check("percentile max", flow_percentile([float(x) for x in range(-50, 50)]), 100.0)
check("percentile min", flow_percentile([float(x) for x in range(50, -50, -1)]), 1.0)
check("percentile short history", flow_percentile([1.0] * 10), None)

check("pearson identical", pearson([1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                                   [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]), 1.0)
check("pearson inverse", pearson([1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                                 [10, 9, 8, 7, 6, 5, 4, 3, 2, 1]), -1.0)
check("pearson short", pearson([1, 2], [1, 2]), None)
check("pearson constant", pearson([1] * 12, list(range(12))), None)

print("\nSELFCHECK", "FAILED" if fails else "PASSED")
sys.exit(1 if fails else 0)
