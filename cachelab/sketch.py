"""TinyLFU frequency estimation: a count-min sketch of 4-bit counters behind a
"doorkeeper" Bloom filter, halved every W = 10 * capacity additions so old
popularity fades (the "reset" operation of the TinyLFU paper)."""

from __future__ import annotations

from typing import Hashable

_M64 = (1 << 64) - 1
# Odd 64-bit multipliers for multiply-shift hashing, one per row / bit.
_MULT = (
    0x9E3779B97F4A7C15,
    0xC2B2AE3D27D4EB4F,
    0x165667B19E3779F9,
    0xD6E8FEB86659FD93,
    0xFF51AFD7ED558CCD,
    0xC4CEB9FE1A85EC53,
    0x94D049BB133111EB,
)


def _pow2_at_least(n: int) -> int:
    p = 1
    while p < n:
        p <<= 1
    return p


class FrequencySketch:
    DEPTH = 4
    MAX = 15  # 4-bit counters

    def __init__(self, capacity: int, sample_factor: int = 10):
        self.width = _pow2_at_least(max(16, capacity))
        self.bits = self.width.bit_length() - 1
        self.rows = [bytearray(self.width) for _ in range(self.DEPTH)]
        self.door_size = _pow2_at_least(max(64, capacity * 8))
        self.door_bits = self.door_size.bit_length() - 1
        self.door = bytearray(self.door_size)
        self.sample_size = sample_factor * capacity
        self.additions = 0
        self.resets = 0

    def _index(self, h: int, i: int, bits: int) -> int:
        return ((h * _MULT[i]) & _M64) >> (64 - bits)

    def _door_slots(self, h: int):
        return [self._index(h, self.DEPTH + j, self.door_bits) for j in range(3)]

    def _contains_door(self, h: int) -> bool:
        return all(self.door[s] for s in self._door_slots(h))

    def increment(self, key: Hashable) -> None:
        h = hash(key) & _M64
        slots = self._door_slots(h)
        if not all(self.door[s] for s in slots):
            for s in slots:
                self.door[s] = 1
        else:
            for i, row in enumerate(self.rows):
                j = self._index(h, i, self.bits)
                if row[j] < self.MAX:
                    row[j] += 1
        self.additions += 1
        if self.additions >= self.sample_size:
            self._reset()

    def estimate(self, key: Hashable) -> int:
        h = hash(key) & _M64
        est = min(row[self._index(h, i, self.bits)] for i, row in enumerate(self.rows))
        return est + (1 if self._contains_door(h) else 0)

    def _reset(self) -> None:
        self.rows = [bytearray(c >> 1 for c in row) for row in self.rows]
        self.door = bytearray(self.door_size)
        self.additions //= 2
        self.resets += 1
