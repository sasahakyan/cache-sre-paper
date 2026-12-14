"""The adversary from the lower-bound proof: with k + 1 pages in play, always
request a page the online policy does not hold. Every request is a miss for
the policy, while OPT misses at most once every k requests, so no
deterministic online policy is better than k-competitive."""

from __future__ import annotations

import numpy as np

from . import policies


def adversarial_sequence(name: str, k: int, length: int, **kw) -> np.ndarray:
    pol = policies.make(name, k, **kw)
    pages = range(k + 1)
    seq = np.empty(length, dtype=np.int64)
    for t in range(length):
        page = next(p for p in pages if p not in pol)
        pol.access(page)
        seq[t] = page
    return seq
