"""Eviction policies under the paging model: a cache of `capacity` unit-size
objects, demand paging (a missed object is always brought in), and cost =
number of misses.

Every policy exposes `access(key) -> bool` (True on a hit), `keys()` and
`len()`. Belady's OPT additionally needs the whole request sequence up front.
"""

from __future__ import annotations

import heapq
import random
from array import array
from collections import OrderedDict
from typing import Hashable, Iterable, Sequence

from .sketch import FrequencySketch


class Policy:
    name = "policy"

    def __init__(self, capacity: int):
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.capacity = capacity

    def access(self, key: Hashable) -> bool:
        raise NotImplementedError

    def keys(self) -> Iterable[Hashable]:
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError

    def __contains__(self, key: Hashable) -> bool:
        return key in set(self.keys())


# ---------------------------------------------------------------- LRU
class _Node:
    __slots__ = ("key", "prev", "next")

    def __init__(self, key):
        self.key = key
        self.prev = self.next = self


class LRU(Policy):
    """Hash map + doubly linked list; every operation is O(1).

    The list runs from the most recently used object (head.next) to the least
    recently used one (head.prev), with a sentinel `head` closing the ring.
    """

    name = "lru"

    def __init__(self, capacity: int):
        super().__init__(capacity)
        self.map: dict[Hashable, _Node] = {}
        self.head = _Node(None)

    def _unlink(self, n: _Node) -> None:
        n.prev.next = n.next
        n.next.prev = n.prev

    def _push_front(self, n: _Node) -> None:
        first = self.head.next
        n.prev, n.next = self.head, first
        first.prev = n
        self.head.next = n

    def access(self, key):
        n = self.map.get(key)
        if n is not None:
            self._unlink(n)
            self._push_front(n)
            return True
        if len(self.map) >= self.capacity:
            victim = self.head.prev
            self._unlink(victim)
            del self.map[victim.key]
        n = _Node(key)
        self.map[key] = n
        self._push_front(n)
        return False

    def keys(self):
        return self.map.keys()

    def __len__(self):
        return len(self.map)

    def __contains__(self, key):
        return key in self.map


# ---------------------------------------------------------------- LFU
class LFU(Policy):
    """In-cache LFU in O(1): objects are grouped into one list per access count
    and the lowest non-empty count is tracked. Ties go to the least recently
    used object of that count. Counts are forgotten on eviction.

    Each per-count list is an OrderedDict, which is itself a hash map over a
    doubly linked list, so moving an object between counts is O(1).
    """

    name = "lfu"

    def __init__(self, capacity: int):
        super().__init__(capacity)
        self.count: dict[Hashable, int] = {}
        self.groups: dict[int, OrderedDict] = {}
        self.min_count = 0

    def _bump(self, key, c: int) -> None:
        group = self.groups[c]
        del group[key]
        if not group:
            del self.groups[c]
            if self.min_count == c:
                self.min_count = c + 1
        self.count[key] = c + 1
        self.groups.setdefault(c + 1, OrderedDict())[key] = None

    def access(self, key):
        c = self.count.get(key)
        if c is not None:
            self._bump(key, c)
            return True
        if len(self.count) >= self.capacity:
            group = self.groups[self.min_count]
            victim, _ = group.popitem(last=False)
            if not group:
                del self.groups[self.min_count]
            del self.count[victim]
        self.count[key] = 1
        self.groups.setdefault(1, OrderedDict())[key] = None
        self.min_count = 1
        return False

    def keys(self):
        return self.count.keys()

    def __len__(self):
        return len(self.count)

    def __contains__(self, key):
        return key in self.count


# ---------------------------------------------------------------- OPT
def next_use(trace: Sequence[Hashable]) -> array:
    """next_use[i] = index of the next request for trace[i], or len(trace) if
    there is none. One backwards pass, O(n); 8 bytes per request."""
    n = len(trace)
    nxt = array("q", bytes(8 * n))
    last: dict[Hashable, int] = {}
    for i in range(n - 1, -1, -1):
        k = trace[i]
        nxt[i] = last.get(k, n)
        last[k] = i
    return nxt


class Belady(Policy):
    """Belady's offline optimum: evict the object whose next request lies
    furthest in the future. A max-heap keyed by next use with lazy deletion
    gives O(log n) per request.

    `access` must be called with the trace given to the constructor, in order.
    """

    name = "opt"

    def __init__(self, capacity: int, trace: Sequence[Hashable]):
        super().__init__(capacity)
        self.trace = trace
        self.nxt = next_use(trace)
        self.t = 0
        self.cache: dict[Hashable, int] = {}  # key -> its current next use
        self.heap: list[tuple[int, Hashable]] = []

    def access(self, key):
        t = self.t
        if self.trace[t] != key:
            raise ValueError(f"OPT got {key!r} at step {t}, trace says {self.trace[t]!r}")
        self.t = t + 1
        nu = self.nxt[t]
        if key in self.cache:
            self.cache[key] = nu
            heapq.heappush(self.heap, (-nu, key))
            if len(self.heap) > 4 * self.capacity + 1024:
                # Drop stale entries so memory stays O(capacity).
                self.heap = [(-v, k) for k, v in self.cache.items()]
                heapq.heapify(self.heap)
            return True
        if len(self.cache) >= self.capacity:
            while True:
                neg, k = heapq.heappop(self.heap)
                if self.cache.get(k) == -neg:
                    del self.cache[k]
                    break
        self.cache[key] = nu
        heapq.heappush(self.heap, (-nu, key))
        return False

    def keys(self):
        return self.cache.keys()

    def __len__(self):
        return len(self.cache)

    def __contains__(self, key):
        return key in self.cache


# ---------------------------------------------------------------- W-TinyLFU
class WTinyLFU(Policy):
    """Window TinyLFU (Einziger, Friedman, Manes 2017), as in Caffeine.

    A small LRU window (1%) admits every new object. Objects leaving the
    window compete with the main cache's next victim, and the one with the
    higher estimated frequency (count-min sketch + doorkeeper, periodically
    halved) stays. The main cache is a segmented LRU: 20% probation, 80%
    protected.
    """

    name = "wtinylfu"

    def __init__(self, capacity: int, window_frac: float = 0.01, protected_frac: float = 0.8):
        super().__init__(capacity)
        self.window_cap = max(1, round(capacity * window_frac)) if capacity > 1 else 1
        self.main_cap = capacity - self.window_cap
        self.protected_cap = int(self.main_cap * protected_frac)
        self.window: OrderedDict = OrderedDict()  # last = most recent
        self.probation: OrderedDict = OrderedDict()
        self.protected: OrderedDict = OrderedDict()
        self.sketch = FrequencySketch(capacity)

    def access(self, key):
        self.sketch.increment(key)
        if key in self.window:
            self.window.move_to_end(key)
            return True
        if key in self.protected:
            self.protected.move_to_end(key)
            return True
        if key in self.probation:
            del self.probation[key]
            self.protected[key] = None
            if len(self.protected) > self.protected_cap:
                demoted, _ = self.protected.popitem(last=False)
                self.probation[demoted] = None
            return True

        self.window[key] = None
        if len(self.window) > self.window_cap:
            candidate, _ = self.window.popitem(last=False)
            self._admit(candidate)
        return False

    def _admit(self, candidate) -> None:
        if self.main_cap == 0:
            return
        if len(self.probation) + len(self.protected) < self.main_cap:
            self.probation[candidate] = None
            return
        victims = self.probation if self.probation else self.protected
        victim = next(iter(victims))
        if self.sketch.estimate(candidate) > self.sketch.estimate(victim):
            del victims[victim]
            self.probation[candidate] = None

    def keys(self):
        return [*self.window, *self.probation, *self.protected]

    def __len__(self):
        return len(self.window) + len(self.probation) + len(self.protected)

    def __contains__(self, key):
        return key in self.window or key in self.probation or key in self.protected


# ---------------------------------------------------------------- Redis
class _Sampled(Policy):
    """Redis-style approximate eviction (evict.c): each eviction samples
    `samples` random keys into a 16-entry pool ordered by an "idle" score and
    evicts the highest-scoring pool entry that still exists. Pool entries are
    not re-scored, exactly as in Redis."""

    POOL = 16

    def __init__(self, capacity: int, samples: int = 5, seed: int = 0):
        super().__init__(capacity)
        self.samples = samples
        self.rng = random.Random(seed)
        self.slots: list[Hashable] = []  # dense key array for O(1) sampling
        self.pos: dict[Hashable, int] = {}
        self.pool: list[tuple[float, Hashable]] = []  # ascending score
        self.now = 0

    def _score(self, key) -> float:
        raise NotImplementedError

    def _touch(self, key, new: bool) -> None:
        raise NotImplementedError

    def _forget(self, key) -> None:
        pass

    def _remove(self, key) -> None:
        i = self.pos.pop(key)
        last = self.slots.pop()
        if i < len(self.slots):
            self.slots[i] = last
            self.pos[last] = i
        self._forget(key)

    def _populate(self) -> None:
        n = len(self.slots)
        for _ in range(min(self.samples, n)):
            key = self.slots[self.rng.randrange(n)]
            score = self._score(key)
            if any(k == key for _, k in self.pool):
                continue
            if len(self.pool) >= self.POOL:
                if score <= self.pool[0][0]:
                    continue
                self.pool.pop(0)
            lo = 0
            while lo < len(self.pool) and self.pool[lo][0] < score:
                lo += 1
            self.pool.insert(lo, (score, key))

    def _evict(self) -> None:
        while True:
            self._populate()
            while self.pool:
                _, key = self.pool.pop()
                if key in self.pos:
                    self._remove(key)
                    return

    def access(self, key):
        self.now += 1
        if key in self.pos:
            self._touch(key, new=False)
            return True
        if len(self.slots) >= self.capacity:
            self._evict()
        self.pos[key] = len(self.slots)
        self.slots.append(key)
        self._touch(key, new=True)
        return False

    def keys(self):
        return self.pos.keys()

    def __len__(self):
        return len(self.slots)

    def __contains__(self, key):
        return key in self.pos


class RedisLRU(_Sampled):
    """`allkeys-lru`: score = idle time since the last access."""

    name = "redis-lru"

    def __init__(self, capacity: int, samples: int = 5, seed: int = 0):
        super().__init__(capacity, samples, seed)
        self.last: dict[Hashable, int] = {}

    def _score(self, key):
        return self.now - self.last[key]

    def _touch(self, key, new):
        self.last[key] = self.now

    def _forget(self, key):
        del self.last[key]


class RedisLFU(_Sampled):
    """`allkeys-lfu`: an 8-bit logarithmic (Morris) counter per key, starting
    at 5, incremented with probability 1/((c-5)*log_factor+1) and decremented
    once per `decay_minutes` of inactivity. Score = 255 - decayed counter.

    Time is the request index; `requests_per_minute` maps it to minutes.
    """

    name = "redis-lfu"
    INIT = 5

    def __init__(
        self,
        capacity: int,
        samples: int = 5,
        seed: int = 0,
        log_factor: int = 10,
        decay_minutes: int = 1,
        requests_per_minute: int = 60_000,
    ):
        super().__init__(capacity, samples, seed)
        self.log_factor = log_factor
        self.decay_minutes = decay_minutes
        self.rpm = requests_per_minute
        self.counter: dict[Hashable, int] = {}
        self.stamp: dict[Hashable, int] = {}  # minute of last update

    def _minutes(self) -> int:
        return self.now // self.rpm

    def _decayed(self, key) -> int:
        c = self.counter[key]
        if self.decay_minutes:
            periods = (self._minutes() - self.stamp[key]) // self.decay_minutes
            c = max(0, c - periods)
        return c

    def _score(self, key):
        return 255 - self._decayed(key)

    def _touch(self, key, new):
        if new:
            c = self.INIT
        else:
            c = self._decayed(key)
            if c < 255:
                base = max(0, c - self.INIT)
                if self.rng.random() < 1.0 / (base * self.log_factor + 1):
                    c += 1
        self.counter[key] = c
        self.stamp[key] = self._minutes()

    def _forget(self, key):
        del self.counter[key]
        del self.stamp[key]


# ---------------------------------------------------------------- registry
ONLINE = {p.name: p for p in (LRU, LFU, WTinyLFU, RedisLRU, RedisLFU)}
ALL = [*ONLINE, Belady.name]


def make(name: str, capacity: int, trace: Sequence[Hashable] | None = None, **kw) -> Policy:
    if name == Belady.name:
        if trace is None:
            raise ValueError("OPT needs the request sequence")
        return Belady(capacity, trace)
    return ONLINE[name](capacity, **kw)
