"""Turn sweep and testbed results into the small whitespace-separated tables
that the LaTeX report plots with pgfplots (paper/data/*.dat).

    python -m cachelab.report sweep results/sweep paper/data
    python -m cachelab.report trace results/trace paper/data
    python -m cachelab.report run gs://BUCKET/runs/<id> paper/data/<name>
    python -m cachelab.report testbed results/runs.tsv paper/data
    python -m cachelab.report scenarios results/runs.tsv paper/data   # scan/shift runs only
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from . import store

POLICIES = ["lru", "lfu", "wtinylfu", "redis-lru", "redis-lfu", "opt"]


def _write(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    df = df.rename(columns=lambda c: str(c).replace("-", ""))
    df.to_csv(path, sep=" ", index=False, float_format="%.6g", na_rep="nan")
    print(f"{path} ({len(df)} rows)")


def _wide(df: pd.DataFrame, index: str, value: str) -> pd.DataFrame:
    return df.pivot_table(index=index, columns="policy", values=value, aggfunc="mean").reset_index()


def sweep_tables(src: str, out: str) -> None:
    out_dir = Path(out)
    s = pd.read_csv(io.StringIO(store.read_text(f"{src}/summary.csv")))

    # --- IRM / Zipf: hit ratio and empirical competitive ratio vs cache size
    z = s[s.experiment == "zipf"].copy()
    opt = z[z.policy == "opt"][["alpha", "seed", "frac", "misses"]].rename(columns={"misses": "opt_misses"})
    z = z.merge(opt, on=["alpha", "seed", "frac"], how="left")
    z["ratio"] = z.misses / z.opt_misses
    for alpha in sorted(z.alpha.unique()):
        za = z[z.alpha == alpha]
        _write(_wide(za, "frac", "warm_hit_ratio"), out_dir / f"zipf-hit-a{alpha:.1f}.dat")
        _write(_wide(za[za.policy.isin(POLICIES)], "frac", "ratio"), out_dir / f"zipf-ratio-a{alpha:.1f}.dat")
    for frac in (0.01, 0.05):
        _write(_wide(z[(z.frac == frac) & z.policy.isin(POLICIES)], "alpha", "ratio"), out_dir / f"zipf-ratio-vs-alpha-f{frac}.dat")
        _write(_wide(z[z.frac == frac], "alpha", "warm_hit_ratio"), out_dir / f"zipf-hit-vs-alpha-f{frac}.dat")
    # Che's error: simulated LRU minus the approximation, in percentage points
    lru = z[z.policy == "lru"].groupby(["alpha", "frac"]).warm_hit_ratio.mean()
    chev = z[z.policy == "che"].groupby(["alpha", "frac"]).warm_hit_ratio.mean()
    err = ((lru - chev) * 100).rename("err_pp").reset_index()
    _write(err.pivot(index="frac", columns="alpha", values="err_pp").add_prefix("a").reset_index(), out_dir / "che-error.dat")
    worst = err.loc[err.err_pp.abs().idxmax()]
    print(f"Che worst error: {worst.err_pp:+.3f} pp at alpha={worst.alpha}, frac={worst.frac}")

    # --- adversarial sequences
    a = s[s.experiment == "adversary"].copy()
    cyc = a[a.kind == "cyclic"]
    copt = cyc[cyc.policy == "opt"][["k", "misses"]].rename(columns={"misses": "opt_misses"})
    cyc = cyc.merge(copt, on="k")
    cyc["ratio"] = cyc.misses / cyc.opt_misses
    _write(_wide(cyc, "k", "ratio"), out_dir / "adv-cyclic.dat")

    ad = a[a.kind == "adaptive"]
    rows = []
    for (k, src_pol), g in ad.groupby(["k", "source"]):
        online = g[g.policy == src_pol].misses.iloc[0]
        offline = g[g.policy == "opt"].misses.iloc[0]
        rows.append({"k": k, "policy": src_pol, "ratio": online / offline})
    _write(pd.DataFrame(rows).pivot(index="k", columns="policy", values="ratio").reset_index(), out_dir / "adv-adaptive.dat")

    trap = a[a.kind == "lfu_trap"]
    topt = trap[trap.policy == "opt"][["k", "m", "misses"]].rename(columns={"misses": "opt_misses"})
    trap = trap.merge(topt, on=["k", "m"])
    trap["ratio"] = trap.misses / trap.opt_misses
    for k in sorted(trap.k.unique()):
        _write(_wide(trap[trap.k == k], "m", "ratio"), out_dir / f"adv-lfutrap-k{int(k)}.dat")

    aug = a[a.kind.astype(str).str.startswith("augmentation")]
    rows = []
    for kind, g in aug.groupby("kind"):
        k = int(g.k.iloc[0])
        lru_m = g[g.policy == "lru"].misses.iloc[0]
        for _, r in g[g.policy == "opt"].iterrows():
            h = int(r.h)
            rows.append({"h": h, "seq": kind.split("-", 1)[1], "ratio": lru_m / r.misses, "bound": k / (k - h + 1)})
    aug_df = pd.DataFrame(rows)
    wide = aug_df.pivot(index="h", columns="seq", values="ratio").reset_index()
    wide["bound"] = [64 / (64 - h + 1) for h in wide.h]
    _write(wide, out_dir / "adv-augmentation.dat")

    # --- time series (scan, shift, cold start)
    try:
        ser = pd.read_csv(io.StringIO(store.read_text(f"{src}/series.csv")))
    except Exception:  # noqa: BLE001
        return
    ser["hr"] = ser.hits / ser["size"]
    for (exp, alpha, frac), g in ser.groupby(["experiment", "alpha", "frac"]):
        wide = g.pivot_table(index="start", columns="policy", values="hr").reset_index()
        wide["start"] = wide.start / 1000.0  # thousands of requests
        _write(wide, out_dir / f"ts-{exp}-a{alpha:.1f}-f{frac}.dat")


def trace_tables(src: str, out: str) -> None:
    """Real-trace sweep -> hit ratio, byte hit ratio and empirical competitive
    ratio vs cache size."""
    s = pd.read_csv(io.StringIO(store.read_text(f"{src}/summary.csv")))
    opt = s[s.policy == "opt"].set_index("frac").misses
    s["ratio"] = s.misses / s.frac.map(opt)
    for col, name in (("warm_hit_ratio", "hit"), ("byte_hit_ratio", "bytehit"), ("ratio", "ratio")):
        _write(_wide(s, "frac", col), Path(out) / f"trace-{name}.dat")


def run_tables(src: str, out: str, smooth: int = 10, scan: np.ndarray | None = None,
               sim: dict[str, np.ndarray] | None = None, rps: int = 0) -> None:
    """Per-second testbed results -> hit ratio, DB reads/s and p99 per policy,
    smoothed over `smooth` seconds.

    scan: scan requests in every second; adds nhr_<policy>, the hit ratio of
          normal traffic alone (scan keys are read once, so they always miss).
    sim:  simulated hits per second on the same stream (`rps` requests a
          second); adds sim_<policy>, on normal traffic as well.
    """
    sec = pd.read_csv(io.StringIO(store.read_text(f"{src}/seconds.csv")))
    sec = sec[sec.requests > 0]
    frames = []
    for pol, g in sec.groupby("policy"):
        g = g.sort_values("t").set_index("t")
        roll = g[["requests", "hits", "bytes_req", "bytes_hit"]].rolling(smooth, min_periods=1).sum()
        cols = {
            "t": g.index,
            f"hr_{pol}": (roll.hits / roll.requests).values,
            f"bhr_{pol}": (roll.bytes_hit / roll.bytes_req).values,
            f"db_{pol}": ((g.requests - g.hits).rolling(smooth, min_periods=1).mean()).values,
            f"p99_{pol}": g.p99_ms.rolling(smooth, min_periods=1).median().values,
            "phase": g.phase.values,
        }
        if scan is not None:
            normal = pd.Series(g.requests.values - scan[g.index.values], index=g.index)
            cols[f"nhr_{pol}"] = (roll.hits / normal.rolling(smooth, min_periods=1).sum()).values
        frames.append(pd.DataFrame(cols))
    df = frames[0]
    for f in frames[1:]:
        df = df.merge(f.drop(columns="phase"), on="t", how="outer")
    if sim:
        normal = pd.Series(rps - (scan if scan is not None else 0), index=np.arange(len(next(iter(sim.values())))))
        den = normal.rolling(smooth, min_periods=1).sum()
        s = pd.DataFrame({"t": den.index})
        for name, hits in sim.items():
            s[f"sim_{name}"] = (pd.Series(hits).rolling(smooth, min_periods=1).sum() / den).values
        df = df.merge(s, on="t", how="left")
    _write(df.sort_values("t"), Path(out + ".dat"))


# Windows (seconds) of the scan and shift runs: before the event, while it
# lasts (scan) or its first minute (shift), and the last five minutes; plus
# the moment recovery is timed from (the end of the scan, the shift).
def _windows(spec: dict) -> tuple[list[tuple[int, int]], int]:
    end = spec["duration_s"]
    if spec["scenario"] == "scan":
        s0 = spec["scan_start_s"]
        s1 = s0 + int(np.ceil(spec["scan_keys"] / spec["scan_frac"] / spec["rps"]))
        return [(s0 // 2, s0), (s0, s1), (end - 300, end)], s1
    at = spec["shift_at_s"]
    return [(at // 2, at), (at, at + 60), (end - 300, end)], at


def _recovery(t: np.ndarray, hits: np.ndarray, req: np.ndarray, at: int, target: float, smooth: int = 30) -> float:
    """Seconds after `at` until the `smooth`-second hit ratio is back at `target`."""
    h = pd.Series(hits, index=t).rolling(smooth).sum() / pd.Series(req, index=t).rolling(smooth).sum()
    after = h[h.index >= at + smooth]
    ok = after[after >= target]
    return float(ok.index[0] - at) if len(ok) else float("nan")


def scenario_tables(r: pd.Series, spec: dict, src: str, out: str, red: pd.DataFrame) -> list[dict]:
    """Scan and shift runs: hit ratio of normal traffic, DB reads/s and p99
    in the windows of `_windows` for both Redis instances, next to the
    simulator on the identical stream with the capacity Redis held before the
    event, and how long after the event the hit ratio takes to get back to
    90% of what it was before."""
    from . import simulate
    from .loadgen.engine import Run, RunSpec

    run = Run(RunSpec(**spec), None, None)
    rps, dur = spec["rps"], spec["duration_s"]
    per_sec = (run.phase[: rps * dur] == 1).reshape(dur, rps)
    scan = per_sec.sum(axis=1)
    wins, event_end = _windows(spec)
    decay = 10 if "decay10" in r["name"] else 1
    b0, b1 = wins[0]
    pre = red[(red.t >= b0) & (red.t < b1)]
    cap = int(round((pre.lru_dbsize.mean() + pre.lfu_dbsize.mean()) / 2))

    sec = pd.read_csv(io.StringIO(store.read_text(f"{src}/seconds.csv")))
    sec = sec[(sec.requests > 0) & (sec.t < dur)]
    series = {"real-" + p: (g.t.values, g.hits.values, g.requests.values - scan[g.t.values],
                            g.requests.values - g.hits.values, g.p99_ms.values)
              for p, g in sec.groupby("policy")}
    sim = {}
    pols = [("lru", 0), ("lfu", 0), ("wtinylfu", 0), ("opt", 0), ("redis-lru", 0), ("redis-lfu", decay)]
    if decay != 10:
        pols.append(("redis-lfu-10", 10))  # what the tuned setting would have done
    for name, d in pols:
        kw = {"decay_minutes": d, "requests_per_minute": rps * 60} if d else {}
        hits = np.asarray(simulate.run(name.removesuffix("-10"), cap, run.keys, bucket=rps, **kw).series[:dur])
        sim[name.replace("-", "")] = hits
        t = np.arange(dur)
        series["sim-" + name] = (t, hits, rps - scan, rps - hits, np.full(dur, np.nan))

    rows = []
    for key, (t, hits, normal, db, p99) in series.items():
        src_, pol = key.split("-", 1)
        row = {"name": r["name"], "mem": r.mem, "decay": decay, "capacity": cap, "src": src_,
               "policy": pol.replace("-", "")}
        for i, (a, b) in enumerate(wins):
            m = (t >= a) & (t < b)
            row[f"h{i}"] = hits[m].sum() / normal[m].sum()
            row[f"db{i}"] = db[m].mean()
            row[f"p99_{i}"] = np.nanmedian(p99[m]) if np.isfinite(p99[m]).any() else np.nan
        row["t90"] = _recovery(t, hits, normal, event_end, 0.9 * row["h0"])
        rows.append(row)
        print(f"{r['name']} {key:15s} " + " ".join(f"h{i}={row[f'h{i}']:.4f}" for i in range(3))
              + f" t90={row['t90']:.0f}s db={row['db0']:.0f}/{row['db1']:.0f}/{row['db2']:.0f}")
    run_tables(src, f"{out}/tb-{r['name']}-{r.mem}", scan=scan if spec["scenario"] == "scan" else None,
               sim=sim, rps=rps)
    return rows


def testbed_tables(runs_tsv: str, out: str, bucket: str = "gs://cache-sre-paper-results",
                   zipf: bool = True) -> None:
    """Steady-state numbers of every Zipf testbed run next to the simulator
    replaying the identical key sequence with the capacity Redis actually held
    (mean dbsize over the same window), and `scenario_tables` for the scan and
    shift runs. zipf=False skips the (slow) Zipf runs."""
    import json

    from . import che, simulate, workloads

    runs = pd.read_csv(runs_tsv, sep="\t", names=["name", "mem", "id", "state", "spec"])
    rows, scen = [], []
    for _, r in runs[runs.state == "done"].iterrows():
        spec = json.loads(r.spec)
        src = f"{bucket}/runs/{r.id}"
        red = pd.read_csv(io.StringIO(store.read_text(f"{src}/redis.csv")))
        if spec["scenario"] in ("scan", "shift"):
            scen += scenario_tables(r, spec, src, out, red)
            continue
        if not zipf:
            continue
        sec = pd.read_csv(io.StringIO(store.read_text(f"{src}/seconds.csv")))
        if spec["scenario"] == "zipf":
            t0, t1 = spec["duration_s"] // 2, spec["duration_s"]
            decay = 10 if "decay10" in r["name"] else 1
            keys = workloads.zipf(spec["n"], spec["alpha"], spec["rps"] * spec["duration_s"], seed=spec["seed"] if "seed" in spec else 0)
            warm = spec["rps"] * t0
            win = red[(red.t >= t0) & (red.t < t1)]
            row = {"name": r["name"], "mem": r.mem, "decay": decay}
            for pol in ("lru", "lfu"):
                s = sec[(sec.policy == pol) & (sec.t >= t0) & (sec.t < t1)]
                row[f"h_{pol}"] = s.hits.sum() / s.requests.sum()
                row[f"bh_{pol}"] = s.bytes_hit.sum() / s.bytes_req.sum()
                row[f"db_{pol}"] = (s.requests - s.hits).mean()
                row[f"p99_{pol}"] = s.p99_ms.median()
                row[f"keys_{pol}"] = win[f"{pol}_dbsize"].mean()
            cap = int(round((row["keys_lru"] + row["keys_lfu"]) / 2))
            for name, kw in (("lru", {}), ("lfu", {}), ("wtinylfu", {}), ("opt", {}), ("redislru", {}),
                             ("redislfu", {"decay_minutes": decay, "requests_per_minute": spec["rps"] * 60})):
                pol = {"redislru": "redis-lru", "redislfu": "redis-lfu"}.get(name, name)
                row[f"sim_{name}"] = simulate.run(pol, cap, keys, warmup=warm, **kw).warm_hit_ratio
            row["sim_capacity"] = cap
            row["che_lru"] = che.che_hit_ratio(workloads.zipf_probs(spec["n"], spec["alpha"]), cap)
            rows.append(row)
            print(f"{r['name']} {r.mem} GB: real lru={row['h_lru']:.4f} lfu={row['h_lfu']:.4f} | "
                  f"sim redis-lru={row['sim_redislru']:.4f} redis-lfu={row['sim_redislfu']:.4f} "
                  f"lru={row['sim_lru']:.4f} lfu={row['sim_lfu']:.4f} tiny={row['sim_wtinylfu']:.4f} opt={row['sim_opt']:.4f} (C={cap})")
        run_tables(src, f"{out}/tb-{r['name']}-{r.mem}")
    if rows:
        df = pd.DataFrame(rows).sort_values(["name", "mem"])
        _write(df, Path(out) / "tb-summary.dat")
        _write(df[df.name == "capacity"], Path(out) / "tb-capacity.dat")
    if scen:
        _write(pd.DataFrame(scen), Path(out) / "tb-scenarios.dat")


def main() -> None:
    modes = {"sweep": sweep_tables, "trace": trace_tables, "run": run_tables, "testbed": testbed_tables,
             "scenarios": lambda runs, out: testbed_tables(runs, out, zipf=False)}
    if len(sys.argv) != 4 or sys.argv[1] not in modes:
        sys.exit(__doc__)
    modes[sys.argv[1]](sys.argv[2], sys.argv[3])


if __name__ == "__main__":
    main()
