import itertools
import random

import numpy as np
import pytest

from cachelab import che, policies, simulate, workloads
from cachelab.adversary import adversarial_sequence


# ------------------------------------------------ brute-force references
def ref_lru(k, seq):
    cache, misses = [], 0  # cache[0] = most recent
    for x in seq:
        if x in cache:
            cache.remove(x)
        else:
            misses += 1
            if len(cache) == k:
                cache.pop()
        cache.insert(0, x)
    return misses


def ref_lfu(k, seq):
    count, last, misses = {}, {}, 0
    for t, x in enumerate(seq):
        if x in count:
            count[x] += 1
        else:
            misses += 1
            if len(count) == k:
                victim = min(count, key=lambda y: (count[y], last[y]))
                del count[victim]
            count[x] = 1
        last[x] = t
    return misses


def ref_opt(k, seq):
    cache, misses = set(), 0
    for t, x in enumerate(seq):
        if x in cache:
            continue
        misses += 1
        if len(cache) == k:
            def nxt(y):
                for j in range(t + 1, len(seq)):
                    if seq[j] == y:
                        return j
                return len(seq)
            cache.remove(max(cache, key=nxt))
        cache.add(x)
    return misses


def exhaustive_min_misses(k, seq):
    """Minimum misses over every demand-paging eviction choice."""
    states = {frozenset(): 0}
    for x in seq:
        nxt = {}
        for cache, cost in states.items():
            if x in cache:
                options = [(cache, cost)]
            elif len(cache) < k:
                options = [(cache | {x}, cost + 1)]
            else:
                options = [((cache - {y}) | {x}, cost + 1) for y in cache]
            for c, v in options:
                if v < nxt.get(c, 1 << 30):
                    nxt[c] = v
        states = nxt
    return min(states.values())


def misses(name, k, seq, **kw):
    return simulate.run(name, k, np.asarray(seq, dtype=np.int64), **kw).misses


def random_seqs(count, universe, length, seed=1):
    rng = random.Random(seed)
    for _ in range(count):
        yield [rng.randrange(universe) for _ in range(length)]


# ------------------------------------------------ correctness
@pytest.mark.parametrize("k", [1, 2, 3, 5])
def test_lru_lfu_opt_match_references(k):
    for seq in random_seqs(60, universe=8, length=80, seed=k):
        assert misses("lru", k, seq) == ref_lru(k, seq)
        assert misses("lfu", k, seq) == ref_lfu(k, seq)
        assert misses("opt", k, seq) == ref_opt(k, seq)


def test_opt_is_optimal_against_exhaustive_search():
    for k in (2, 3):
        for seq in random_seqs(40, universe=5, length=14, seed=10 + k):
            assert misses("opt", k, seq) == exhaustive_min_misses(k, seq)


@pytest.mark.parametrize("name", list(policies.ONLINE))
def test_capacity_respected_and_opt_never_worse(name):
    k = 7
    for seq in random_seqs(20, universe=30, length=600, seed=3):
        pol = policies.make(name, k)
        for x in seq:
            pol.access(x)
            assert len(pol) <= k
            assert x in pol
        assert misses("opt", k, seq) <= misses(name, k, seq)


# ------------------------------------------------ competitive analysis
@pytest.mark.parametrize("k", [2, 4, 8, 16])
def test_lru_cyclic_ratio_tends_to_k(k):
    seq = workloads.cyclic(k + 1, 1000 * k)
    m_lru, m_opt = misses("lru", k, seq), misses("opt", k, seq)
    assert m_lru == len(seq)
    # cost_LRU <= k * cost_OPT + k, and the cyclic sequence is near-tight.
    assert m_lru <= k * m_opt + k
    assert m_lru / m_opt > k * 0.95


@pytest.mark.parametrize("name", ["lru", "lfu", "wtinylfu"])
def test_adversary_forces_ratio_k(name):
    k, n = 8, 4000
    seq = adversarial_sequence(name, k, n)
    assert misses(name, k, seq) == n
    assert misses("opt", k, seq) <= n / k + k


def test_lfu_not_competitive():
    k = 6
    ratios = []
    for m in (10, 100, 1000):
        seq = workloads.lfu_trap(k, m)
        lfu, opt, lru = misses("lfu", k, seq), misses("opt", k, seq), misses("lru", k, seq)
        assert opt == k + 1
        assert lfu >= 2 * m
        assert lru <= k * opt + k
        ratios.append(lfu / opt)
    assert ratios[0] < ratios[1] < ratios[2]


def test_resource_augmentation_bound():
    k = 16
    for h in (4, 8, 12, 16):
        bound = k / (k - h + 1)
        seqs = [workloads.cyclic(k + 1, 4000), *[np.array(s) for s in random_seqs(5, 40, 3000, seed=h)]]
        for seq in seqs:
            ratio = misses("lru", k, seq) / misses("opt", h, seq)
            # additive constant of the theorem amortised over the run
            assert ratio <= bound * 1.05 + k / misses("opt", h, seq)


# ------------------------------------------------ IRM / Che
def test_che_matches_lru_under_irm():
    n, alpha, length = 20_000, 0.8, 400_000
    seq = workloads.zipf(n, alpha, length, seed=5)
    p = workloads.zipf_probs(n, alpha)
    for c in (200, 1000):
        sim = simulate.run("lru", c, seq, warmup=100_000).warm_hit_ratio
        assert abs(sim - che.che_hit_ratio(p, c)) < 0.01


def test_lfu_and_wtinylfu_beat_lru_under_irm():
    n, alpha = 20_000, 0.9
    seq = workloads.zipf(n, alpha, 300_000, seed=7)
    c = 400
    lru = simulate.run("lru", c, seq, warmup=50_000).warm_hit_ratio
    lfu = simulate.run("lfu", c, seq, warmup=50_000).warm_hit_ratio
    tiny = simulate.run("wtinylfu", c, seq, warmup=50_000).warm_hit_ratio
    top = che.static_top_hit_ratio(workloads.zipf_probs(n, alpha), c)
    assert lru < tiny <= top + 0.01
    assert lru < lfu <= top + 0.01


def test_redis_sampled_lru_is_close_to_lru():
    seq = workloads.zipf(20_000, 0.9, 200_000, seed=9)
    exact = simulate.run("lru", 500, seq, warmup=50_000).warm_hit_ratio
    approx = simulate.run("redis-lru", 500, seq, warmup=50_000).warm_hit_ratio
    assert abs(exact - approx) < 0.03


def test_scan_and_shift_shapes():
    base = workloads.zipf(1000, 0.9, 10_000, seed=1)
    scan = np.arange(5000, 5500)
    out, flags = workloads.with_scan(base, 2000, scan, 0.5, seed=1)
    assert len(out) == 10_500 and flags.sum() == 500
    assert np.array_equal(out[flags], scan)
    assert np.array_equal(out[~flags], base)

    shifted = workloads.popularity_shift(1000, 1.0, 20_000, 10_000, seed=1)
    before, after = np.bincount(shifted[:10_000], minlength=1000), np.bincount(shifted[10_000:], minlength=1000)
    assert before.argmax() != after.argmax()
