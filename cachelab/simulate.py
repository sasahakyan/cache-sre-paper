"""Run a policy over a request sequence and count hits."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import policies


@dataclass
class Result:
    policy: str
    capacity: int
    requests: int
    hits: int
    warm_requests: int = 0
    warm_hits: int = 0
    bytes_requested: int = 0
    bytes_hit: int = 0
    series: list[int] = field(default_factory=list)  # hits per bucket

    @property
    def misses(self) -> int:
        return self.requests - self.hits

    @property
    def hit_ratio(self) -> float:
        return self.hits / self.requests if self.requests else 0.0

    @property
    def warm_hit_ratio(self) -> float:
        """Hit ratio after the warm-up prefix, i.e. in steady state."""
        return self.warm_hits / self.warm_requests if self.warm_requests else 0.0

    @property
    def byte_hit_ratio(self) -> float:
        return self.bytes_hit / self.bytes_requested if self.bytes_requested else 0.0


def run(
    name: str,
    capacity: int,
    keys: np.ndarray,
    sizes: np.ndarray | None = None,
    warmup: int = 0,
    bucket: int = 0,
    **kw,
) -> Result:
    """Simulate `name` with `capacity` objects on `keys`.

    warmup: requests excluded from warm_hit_ratio (they still count in the
            total, which is what competitive analysis compares).
    bucket: if > 0, also record hits per `bucket` consecutive requests.
    sizes:  object size of every request, for the byte hit ratio.
    """
    seq = keys.tolist()
    pol = policies.make(name, capacity, trace=seq, **kw)
    access = pol.access
    n = len(seq)
    res = Result(policy=name, capacity=capacity, requests=n, hits=0)

    if sizes is None and not bucket:
        hits = warm_hits = 0
        for i, k in enumerate(seq):
            if access(k):
                hits += 1
                if i >= warmup:
                    warm_hits += 1
        res.hits, res.warm_hits = hits, warm_hits
    else:
        sz = sizes.tolist() if sizes is not None else None
        hits = warm_hits = b_hits = 0
        breq = bhit = 0
        for i, k in enumerate(seq):
            hit = access(k)
            if sz is not None:
                breq += sz[i]
                if hit:
                    bhit += sz[i]
            if hit:
                hits += 1
                b_hits += 1
                if i >= warmup:
                    warm_hits += 1
            if bucket and (i + 1) % bucket == 0:
                res.series.append(b_hits)
                b_hits = 0
        if bucket and n % bucket:
            res.series.append(b_hits)
        res.hits, res.warm_hits = hits, warm_hits
        res.bytes_requested, res.bytes_hit = breq, bhit

    res.warm_requests = max(0, n - warmup)
    return res
