"""Analytic hit ratios under the independent reference model (IRM).

Che's approximation for LRU (Che, Tung, Wang 2002): an object stays in an LRU
cache of C objects for a nearly deterministic "characteristic time" T_C after
its last request, so object i hits with probability 1 - exp(-p_i T_C), where
T_C solves sum_i (1 - exp(-p_i T_C)) = C.

Under IRM the best a policy without knowledge of the future can do is to keep
the C most popular objects (perfect LFU / the A0 policy), so its hit ratio is
the sum of the C largest p_i.
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import brentq


def characteristic_time(p: np.ndarray, capacity: int) -> float:
    if capacity >= len(p):
        return float("inf")

    def occupancy(t: float) -> float:
        return float(np.sum(-np.expm1(-p * t))) - capacity

    hi = 1.0
    while occupancy(hi) < 0:
        hi *= 2
    return brentq(occupancy, 0.0, hi, xtol=1e-9, rtol=1e-12)


def che_hit_ratio(p: np.ndarray, capacity: int) -> float:
    t = characteristic_time(p, capacity)
    if np.isinf(t):
        return 1.0
    return float(np.sum(p * -np.expm1(-p * t)))


def che_object_hit_ratios(p: np.ndarray, capacity: int) -> np.ndarray:
    t = characteristic_time(p, capacity)
    return np.ones_like(p) if np.isinf(t) else -np.expm1(-p * t)


def static_top_hit_ratio(p: np.ndarray, capacity: int) -> float:
    """Hit ratio of keeping the `capacity` most popular objects (IRM optimum
    among online policies; what LFU converges to)."""
    return float(np.sort(p)[::-1][:capacity].sum())
