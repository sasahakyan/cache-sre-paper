"""How sure are the Memorystore differences between allkeys-lru and allkeys-lfu?

Two independent checks for the Zipf testbed runs in results/runs.tsv:

1. batch means inside each real run: the steady-state window (second half of
   the run) is cut into 60 s batches; both Redis instances served the same
   request stream at the same time, so the per-batch difference
   h_lfu - h_lru is a paired sample.  95 % t-interval over the batches; when
   the lag-1 autocorrelation rho of the differences is positive the interval
   is widened by sqrt((1 + rho) / (1 - rho)) (effective number of batches),
   and for rho >= 0.9 it is left out: the difference is then still drifting
   (the run had not reached steady state) and only check 2 applies;
2. run-to-run spread: the simulator, which reproduces these runs within
   0.5 pp, replays the same configuration on 10 other random request streams
   (seeds 1..10) with the capacity Redis held; the standard deviation of
   h and of the difference over the seeds is what a repeated cloud run would
   see.

    python -m cachelab.stats results/runs.tsv paper/data   # tb-ci.dat and tb-ci-table.tex
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats as st

from . import simulate, store, workloads

BATCH_S = 60
SEEDS = range(1, 11)


def batch_ci(sec: pd.DataFrame, t0: int, t1: int) -> dict:
    out = {}
    per = {}
    for pol in ("lru", "lfu"):
        s = sec[(sec.policy == pol) & (sec.t >= t0) & (sec.t < t1)].copy()
        s["b"] = (s.t - t0) // BATCH_S
        g = s.groupby("b")[["hits", "requests"]].sum()
        per[pol] = (g.hits / g.requests).to_numpy()
    d = per["lfu"] - per["lru"]
    k = len(d)
    tq = st.t.ppf(0.975, k - 1)
    for name, x in (("lru", per["lru"]), ("lfu", per["lfu"]), ("diff", d)):
        out[f"{name}_mean"] = float(x.mean())
        out[f"{name}_ci"] = float(tq * x.std(ddof=1) / np.sqrt(k))
    rho = float(np.corrcoef(d[:-1], d[1:])[0, 1])
    out["diff_lag1"] = rho
    out["diff_ci_adj"] = (float("nan") if rho >= 0.9
                          else out["diff_ci"] * (np.sqrt((1 + rho) / (1 - rho)) if rho > 0 else 1.0))
    out["diff_first"], out["diff_last"] = float(d[:2].mean()), float(d[-2:].mean())
    out["batches"] = k
    out["diff_p"] = float(st.ttest_1samp(d, 0).pvalue)
    return out


def seed_spread(spec: dict, cap: int, decay: int) -> dict:
    t0 = spec["duration_s"] // 2
    warm = spec["rps"] * t0
    hl, hf = [], []
    for seed in SEEDS:
        keys = workloads.zipf(spec["n"], spec["alpha"], spec["rps"] * spec["duration_s"], seed=seed)
        hl.append(simulate.run("redis-lru", cap, keys, warmup=warm).warm_hit_ratio)
        hf.append(simulate.run("redis-lfu", cap, keys, warmup=warm, decay_minutes=decay,
                               requests_per_minute=spec["rps"] * 60).warm_hit_ratio)
    hl, hf = np.array(hl), np.array(hf)
    d = hf - hl
    return {"seed_lru_sd": float(hl.std(ddof=1)), "seed_lfu_sd": float(hf.std(ddof=1)),
            "seed_diff_mean": float(d.mean()), "seed_diff_sd": float(d.std(ddof=1)),
            "seed_diff_min": float(d.min()), "seed_diff_max": float(d.max())}


def main(runs_tsv: str, out: str, bucket: str = "gs://cache-sre-paper-results") -> None:
    runs = pd.read_csv(runs_tsv, sep="\t", names=["name", "mem", "id", "state", "spec"])
    summary = pd.read_csv(Path(out) / "tb-summary.dat", sep=r"\s+")
    rows = []
    for _, r in runs[runs.state == "done"].iterrows():
        spec = json.loads(r.spec)
        if spec["scenario"] != "zipf":
            continue
        decay = 10 if "decay10" in r["name"] else 1
        sec = pd.read_csv(io.StringIO(store.read_text(f"{bucket}/runs/{r.id}/seconds.csv")))
        row = {"name": r["name"], "mem": r.mem, "decay": decay,
               **batch_ci(sec, spec["duration_s"] // 2, spec["duration_s"])}
        cap = int(summary[(summary.name == r["name"]) & (summary.mem == r.mem)].sim_capacity.iloc[0])
        row.update(seed_spread(spec, cap, decay))
        rows.append(row)
        print(f"{r['name']} {r.mem} GB: diff {100 * row['diff_mean']:+.2f} ± {100 * row['diff_ci_adj']:.2f} pp "
              f"(batches, p={row['diff_p']:.1e}, lag1={row['diff_lag1']:+.2f}); "
              f"seeds: diff {100 * row['seed_diff_mean']:+.2f}, sd {100 * row['seed_diff_sd']:.2f} pp, "
              f"h sd {100 * row['seed_lru_sd']:.2f}/{100 * row['seed_lfu_sd']:.2f} pp", flush=True)
    df = pd.DataFrame(rows).sort_values(["name", "mem"])
    df.to_csv(Path(out) / "tb-ci.dat", sep=" ", index=False, float_format="%.6g")
    table(df, Path(out) / "tb-ci-table.tex")


def _c(x: float, digits: int) -> str:
    return f"{x:.{digits}f}".replace(".", "{,}")  # used inside math mode


def table(df: pd.DataFrame, path: Path) -> None:
    """The LaTeX table of section 9.5 (Armenian)."""
    lines = [
        r"\begin{table}[htbp]", r"\centering",
        r"\caption{\texttt{allkeys-lfu}-ի և \texttt{allkeys-lru}-ի տարբերության հուսալիությունը։ "
        r"\(h\)-ը և \(\Delta=h_{\text{lfu}}-h_{\text{lru}}\)-ն՝ 60 վ խմբերի միջինով, 95\% վստահության "
        r"միջակայքով (ավտոկոռելյացիայով ճշգրտված). վերջին երկու սյուները՝ նույն կարգավորման "
        r"մոդելավորումը 10 այլ պատահական հոսքի վրա}",
        r"\label{tab:tb-ci}", r"\small", r"\setlength{\tabcolsep}{4pt}",
        r"\begin{tabular}{ccccccc}", r"\toprule",
        r"ԳԲ & decay & \(h_{\text{lru}}\) & \(h_{\text{lfu}}\) & \(\Delta\), կետ & "
        r"\(\Delta\), 10 հոսք & \(\sigma_\Delta\), կետ\\", r"\midrule",
    ]
    df = df.sort_values(["decay", "mem"])
    for _, r in df.iterrows():
        ci = "" if np.isnan(r.diff_ci_adj) else rf" \pm {_c(100 * r.diff_ci_adj, 2)}"
        star = "" if ci else r"\(^{*}\)"
        lines.append(
            rf"\({_c(r.mem, 1)}\) & {int(r.decay)} & \({_c(r.lru_mean, 3)} \pm {_c(r.lru_ci, 3)}\) & "
            rf"\({_c(r.lfu_mean, 3)} \pm {_c(r.lfu_ci, 3)}\) & \({_c(100 * r.diff_mean, 2)}{ci}\){star} & "
            rf"\({_c(100 * r.seed_diff_min, 2)}\ldots{_c(100 * r.seed_diff_max, 2)}\) & "
            rf"{_c(100 * r.seed_diff_sd, 2)}\\")
    lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
    path.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
