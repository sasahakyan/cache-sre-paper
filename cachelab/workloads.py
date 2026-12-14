"""Request sequences. Synthetic ones model the SRE situations of the paper;
the adversarial ones realise the bounds of the competitive analysis.

All generators return numpy int64 arrays of object ids and are deterministic
in their seed.
"""

from __future__ import annotations

import numpy as np


def zipf_probs(n: int, alpha: float) -> np.ndarray:
    """p_i proportional to 1 / i^alpha for ranks i = 1..n."""
    w = np.arange(1, n + 1, dtype=np.float64) ** -alpha
    return w / w.sum()


def _ranks(n: int, alpha: float, length: int, rng: np.random.Generator) -> np.ndarray:
    cdf = np.cumsum(zipf_probs(n, alpha))
    cdf[-1] = 1.0
    return np.searchsorted(cdf, rng.random(length), side="right")


def zipf(n: int, alpha: float, length: int, seed: int = 0) -> np.ndarray:
    """Independent reference model: every request is drawn i.i.d. from a Zipf
    popularity law. Ranks are mapped to ids through a random permutation, so
    popular objects are not clustered at small ids."""
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n)
    return perm[_ranks(n, alpha, length, rng)]


def popularity_shift(n: int, alpha: float, length: int, shift_at: int, seed: int = 0, shift: int | None = None) -> np.ndarray:
    """Zipf traffic whose popularity ranking rotates by `shift` ranks at
    request `shift_at`: the previously hot objects drop to the middle of the
    ranking and a new hot set appears (breaking news, a new release)."""
    rng = np.random.default_rng(seed)
    perm = rng.permutation(n)
    shift = n // 2 if shift is None else shift
    ranks = _ranks(n, alpha, length, rng)
    ranks[shift_at:] = (ranks[shift_at:] + shift) % n
    return perm[ranks]


def with_scan(base: np.ndarray, start: int, scan: np.ndarray, frac: float, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Interleave a one-pass sequential `scan` into `base` from `start` on, so
    that a fraction `frac` of requests in the scan window belong to the scan
    (a nightly backup or analytics query reading a whole table while normal
    traffic continues). Returns (requests, is_scan mask)."""
    rng = np.random.default_rng(seed)
    s = len(scan)
    window = int(round(s / frac))
    from_base = window - s
    if start + from_base > len(base):
        raise ValueError("base sequence too short for this scan")
    mask = np.zeros(window, dtype=bool)
    mask[rng.choice(window, s, replace=False)] = True

    out = np.empty(len(base) + s, dtype=np.int64)
    flags = np.zeros(len(out), dtype=bool)
    out[:start] = base[:start]
    win = np.empty(window, dtype=np.int64)
    win[mask] = scan
    win[~mask] = base[start : start + from_base]
    out[start : start + window] = win
    flags[start : start + window] = mask
    out[start + window :] = base[start + from_base :]
    return out, flags


def cyclic(pages: int, length: int) -> np.ndarray:
    """1, 2, ..., pages, 1, 2, ... With pages = k + 1 this makes LRU (and FIFO)
    miss on every request while OPT misses once per k requests."""
    return np.arange(length, dtype=np.int64) % pages


def lfu_trap(k: int, m: int) -> np.ndarray:
    """Counterexample showing LFU is not competitive: make k-1 pages very
    frequent (m requests each), then alternate two new pages m times. LFU
    keeps the stale frequent pages and the two new ones keep evicting each
    other: 2m misses, while OPT gives up one stale page and misses k+1 times."""
    warm = np.tile(np.arange(k - 1, dtype=np.int64), m)
    alt = np.tile(np.array([k - 1, k], dtype=np.int64), m)
    return np.concatenate([warm, alt])
