"""Wikimedia CDN request traces (analytics.wikimedia.org/published/datasets/
caching/2019). The text-cluster files are TSV with one request per line:

    relative_unix  hashed_host_path_query  response_size  time_firstbyte

`convert` turns one such file into an .npz of integer object ids and
response sizes, which is what the simulator and the load generator replay.

    python -m cachelab.trace convert cache-t-01.gz gs://BUCKET/traces/wiki-text-01.npz
"""

from __future__ import annotations

import gzip
import io
import sys

import numpy as np

from . import store


def convert(src: str, dst: str) -> dict:
    ids: dict[str, int] = {}
    keys: list[int] = []
    sizes: list[int] = []
    times: list[int] = []
    opener = gzip.open if src.endswith(".gz") else open
    with opener(src, "rt") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3 or not parts[0].lstrip("-").isdigit():
                continue  # header or malformed line
            key = ids.setdefault(parts[1], len(ids))
            keys.append(key)
            sizes.append(int(parts[2]) if parts[2].isdigit() else 0)
            times.append(int(parts[0]))
    buf = io.BytesIO()
    np.savez_compressed(
        buf,
        keys=np.asarray(keys, dtype=np.int64),
        sizes=np.asarray(sizes, dtype=np.int64),
        times=np.asarray(times, dtype=np.int64),
    )
    store.write_bytes(dst, buf.getvalue())
    return {"requests": len(keys), "objects": len(ids)}


def load(uri: str) -> tuple[np.ndarray, np.ndarray]:
    with np.load(store.local_copy(uri)) as z:
        return z["keys"], z["sizes"]


def zipf_fit(keys: np.ndarray, top: int = 10_000) -> float:
    """Least-squares slope of log frequency vs log rank over the `top` most
    requested objects: the alpha of the best-fitting Zipf law."""
    counts = np.sort(np.bincount(keys))[::-1]
    counts = counts[counts > 0][:top]
    ranks = np.arange(1, len(counts) + 1)
    slope, _ = np.polyfit(np.log(ranks), np.log(counts), 1)
    return float(-slope)


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "convert":
        sys.exit(__doc__)
    print(convert(sys.argv[2], sys.argv[3]))
