"""Experiment grid. Each cell is independent; a Cloud Run job splits the cells
across its tasks (CLOUD_RUN_TASK_INDEX / CLOUD_RUN_TASK_COUNT) and every task
writes its own part files, merged afterwards with `merge`.

    python -m cachelab.sweep --grid zipf,adversary --out results/raw/run1
    python -m cachelab.sweep merge --src gs://BUCKET/sweeps/latest --dst results/
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import sys
import time
from dataclasses import dataclass, field

import numpy as np

from . import che, policies, simulate, store, workloads
from .adversary import adversarial_sequence

ONLINE = ["lru", "lfu", "wtinylfu", "redis-lru", "redis-lfu"]
ALL = [*ONLINE, "opt"]

SUMMARY_FIELDS = [
    "experiment", "kind", "alpha", "seed", "n", "length", "capacity", "frac", "k", "h", "m", "source",
    "policy", "requests", "hits", "misses", "hit_ratio", "warm_hit_ratio", "byte_hit_ratio", "seconds",
]
SERIES_FIELDS = ["experiment", "alpha", "seed", "frac", "capacity", "policy", "bucket", "start", "size", "hits"]


@dataclass
class Cell:
    experiment: str
    params: dict = field(default_factory=dict)

    def label(self) -> str:
        return self.experiment + " " + " ".join(f"{k}={v}" for k, v in self.params.items())


@dataclass
class Scale:
    n: int = 100_000
    length: int = 1_000_000
    seeds: tuple = (0, 1, 2)


QUICK = Scale(n=10_000, length=100_000, seeds=(0,))


def _summary(experiment, res: simulate.Result, seconds: float, **params) -> dict:
    return {
        "experiment": experiment, **params, "policy": res.policy, "capacity": res.capacity,
        "requests": res.requests, "hits": res.hits, "misses": res.misses,
        "hit_ratio": round(res.hit_ratio, 6), "warm_hit_ratio": round(res.warm_hit_ratio, 6),
        "byte_hit_ratio": round(res.byte_hit_ratio, 6) if res.bytes_requested else "",
        "seconds": round(seconds, 3),
    }


def _timed(name, capacity, keys, **kw):
    t = time.perf_counter()
    res = simulate.run(name, capacity, keys, **kw)
    return res, time.perf_counter() - t


# ------------------------------------------------------------------ grids
FRACS = [0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.2]
ALPHAS = [0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2]


def grid(names: list[str], scale: Scale) -> list[Cell]:
    cells: list[Cell] = []
    if "zipf" in names:
        cells += [Cell("zipf", {"alpha": a, "seed": s, "frac": f}) for a in ALPHAS for s in scale.seeds for f in FRACS]
    if "scan" in names:
        cells += [Cell("scan", {"alpha": 0.9, "seed": 0, "frac": f}) for f in (0.01, 0.05)]
    if "shift" in names:
        cells += [Cell("shift", {"alpha": 0.9, "seed": 0, "frac": f}) for f in (0.01, 0.05)]
    if "coldstart" in names:
        cells += [Cell("coldstart", {"alpha": a, "seed": 0, "frac": f}) for a in (0.8, 1.0) for f in (0.01, 0.05)]
    if "adversary" in names:
        cells += [Cell("adversary", {"kind": "cyclic", "k": k}) for k in (2, 4, 8, 16, 32, 64, 128, 256)]
        cells += [Cell("adversary", {"kind": "adaptive", "k": k}) for k in (2, 4, 8, 16, 32, 64)]
        cells += [Cell("adversary", {"kind": "lfu_trap", "k": k, "m": m}) for k in (4, 16, 64) for m in (10, 100, 1000, 10_000)]
        cells += [Cell("adversary", {"kind": "augmentation", "k": 64})]
    if "trace" in names:
        cells += [Cell("trace", {"frac": f}) for f in (0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1)]
    return cells


# ------------------------------------------------------------------ cells
def run_cell(cell: Cell, scale: Scale) -> tuple[list[dict], list[dict]]:
    p = cell.params
    e = cell.experiment
    rows: list[dict] = []
    series: list[dict] = []

    if e == "zipf":
        n, length = scale.n, scale.length
        keys = workloads.zipf(n, p["alpha"], length, seed=p["seed"])
        cap = max(1, int(n * p["frac"]))
        warm = length // 5
        common = dict(alpha=p["alpha"], seed=p["seed"], n=n, length=length, frac=p["frac"])
        for name in ALL:
            res, sec = _timed(name, cap, keys, warmup=warm)
            rows.append(_summary(e, res, sec, **common))
        probs = workloads.zipf_probs(n, p["alpha"])
        for name, h in (("che", che.che_hit_ratio(probs, cap)), ("static-top", che.static_top_hit_ratio(probs, cap))):
            rows.append({"experiment": e, **common, "policy": name, "capacity": cap, "warm_hit_ratio": round(h, 6)})

    elif e in ("scan", "shift", "coldstart"):
        n = scale.n
        cap = max(1, int(n * p["frac"]))
        if e == "scan":
            base = workloads.zipf(n, p["alpha"], scale.length, seed=p["seed"])
            # A full pass over a table as large as the whole key space, half
            # of all traffic while it runs, starting at 40% of the run.
            scan = np.arange(n, 2 * n, dtype=np.int64)
            keys, _ = workloads.with_scan(base, int(scale.length * 0.4), scan, 0.5, seed=p["seed"])
            bucket = max(1, len(keys) // 240)
        elif e == "shift":
            length = 2 * scale.length
            keys = workloads.popularity_shift(n, p["alpha"], length, shift_at=length // 2, seed=p["seed"])
            bucket = max(1, length // 400)
        else:
            length = max(scale.length // 4, 20 * cap)
            keys = workloads.zipf(n, p["alpha"], length, seed=p["seed"])
            bucket = max(1, length // 300)
        common = dict(alpha=p["alpha"], seed=p["seed"], n=n, length=len(keys), frac=p["frac"])
        for name in ALL:
            res, sec = _timed(name, cap, keys, bucket=bucket)
            rows.append(_summary(e, res, sec, **common))
            for b, hits in enumerate(res.series):
                size = min(bucket, len(keys) - b * bucket)
                series.append({"experiment": e, "alpha": p["alpha"], "seed": p["seed"], "frac": p["frac"], "capacity": cap,
                               "policy": name, "bucket": b, "start": b * bucket, "size": size, "hits": hits})

    elif e == "adversary":
        kind, k = p["kind"], p["k"]
        if kind == "cyclic":
            keys = workloads.cyclic(k + 1, 2000 * k)
            for name in ALL:
                res, sec = _timed(name, k, keys)
                rows.append(_summary(e, res, sec, kind=kind, k=k, length=len(keys)))
        elif kind == "adaptive":
            for name in ONLINE:
                keys = adversarial_sequence(name, k, 500 * k)
                for target in (name, "opt"):
                    res, sec = _timed(target, k, keys)
                    row = _summary(e, res, sec, kind=kind, k=k, length=len(keys))
                    row["source"] = name  # the policy this sequence was built against
                    rows.append(row)
        elif kind == "lfu_trap":
            keys = workloads.lfu_trap(k, p["m"])
            for name in ALL:
                res, sec = _timed(name, k, keys)
                rows.append(_summary(e, res, sec, kind=kind, k=k, m=p["m"], length=len(keys)))
        elif kind == "augmentation":
            seqs = {
                "cyclic": workloads.cyclic(k + 1, 2000 * k),
                "zipf": workloads.zipf(10 * k, 0.9, 200_000, seed=0),
                "random": np.random.default_rng(0).integers(0, 2 * k, 200_000),
            }
            for seq_name, keys in seqs.items():
                res, sec = _timed("lru", k, keys)
                rows.append(_summary(e, res, sec, kind=f"augmentation-{seq_name}", k=k, h=k, length=len(keys)))
                for h in (1, 8, 16, 24, 32, 40, 48, 56, 60, 64):
                    res, sec = _timed("opt", h, keys)
                    rows.append(_summary(e, res, sec, kind=f"augmentation-{seq_name}", k=k, h=h, length=len(keys)))

    elif e == "trace":
        from .trace import load

        keys, sizes = load(os.environ.get("TRACE_URI", "gs://cache-sre-paper-results/traces/wiki-text-01.npz"))
        n = int(np.unique(keys).size)
        cap = max(1, int(n * p["frac"]))
        warm = len(keys) // 5
        for name in ALL:
            res, sec = _timed(name, cap, keys, sizes=sizes, warmup=warm)
            rows.append(_summary(e, res, sec, n=n, length=len(keys), frac=p["frac"]))

    else:
        raise ValueError(f"unknown experiment {e}")
    return rows, series


# ------------------------------------------------------------------ io
def _csv(rows: list[dict], fields: list[str]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="raise")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def sweep(names: list[str], out: str, shard: int, shards: int, scale: Scale) -> None:
    cells = [c for i, c in enumerate(grid(names, scale)) if i % shards == shard]
    print(f"shard {shard}/{shards}: {len(cells)} cells", flush=True)
    rows: list[dict] = []
    series: list[dict] = []
    for i, cell in enumerate(cells):
        t = time.perf_counter()
        r, s = run_cell(cell, scale)
        rows += r
        series += s
        print(f"[{i + 1}/{len(cells)}] {cell.label()} {time.perf_counter() - t:.1f}s", flush=True)
    store.write_text(f"{out}/summary-{shard:03d}.csv", _csv(rows, SUMMARY_FIELDS))
    if series:
        store.write_text(f"{out}/series-{shard:03d}.csv", _csv(series, SERIES_FIELDS))


def merge(src: str, dst: str) -> None:
    for kind in ("summary", "series"):
        parts = sorted(p for p in store.list_files(src) if p.rsplit("/", 1)[-1].startswith(kind + "-"))
        if not parts:
            continue
        lines: list[str] = []
        for i, part in enumerate(parts):
            body = store.read_text(part).splitlines()
            lines += body if i == 0 else body[1:]
        store.write_text(f"{dst}/{kind}.csv", "\n".join(lines) + "\n")
        print(f"{kind}: {len(parts)} parts, {len(lines) - 1} rows -> {dst}/{kind}.csv")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "merge":
        ap = argparse.ArgumentParser(prog="cachelab.sweep merge")
        ap.add_argument("--src", required=True)
        ap.add_argument("--dst", required=True)
        a = ap.parse_args(argv[1:])
        merge(a.src, a.dst)
        return

    ap = argparse.ArgumentParser(prog="cachelab.sweep")
    ap.add_argument("--grid", default="all", help="comma list of zipf,scan,shift,coldstart,adversary,trace or 'all'")
    ap.add_argument("--out", required=True, help="local directory or gs://bucket/prefix")
    ap.add_argument("--shard", type=int, default=int(os.environ.get("CLOUD_RUN_TASK_INDEX", 0)))
    ap.add_argument("--shards", type=int, default=int(os.environ.get("CLOUD_RUN_TASK_COUNT", 1)))
    ap.add_argument("--quick", action="store_true", help="10x smaller workloads for smoke tests")
    a = ap.parse_args(argv)
    names = ["zipf", "scan", "shift", "coldstart", "adversary"] if a.grid == "all" else a.grid.split(",")
    sweep(names, a.out.rstrip("/"), a.shard, a.shards, QUICK if a.quick else Scale())


if __name__ == "__main__":
    main()
