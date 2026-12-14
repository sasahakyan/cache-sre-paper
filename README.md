# Cache eviction: competitive analysis in an SRE setting

YSU course project, topic 34: online algorithms and competitive analysis. It
compares the LRU and LFU caching strategies against the offline optimum. The
proposal is in [chache.md](chache.md) and the report is in [paper/](paper/).

| Part | Where |
| --- | --- |
| Policies (LRU, LFU, Belady OPT, W-TinyLFU, Redis-style LRU/LFU) | [cachelab/policies.py](cachelab/policies.py), [cachelab/sketch.py](cachelab/sketch.py) |
| Workloads (Zipf/IRM, scan, popularity shift, adversarial) | [cachelab/workloads.py](cachelab/workloads.py), [cachelab/adversary.py](cachelab/adversary.py) |
| Che's approximation, IRM optimum | [cachelab/che.py](cachelab/che.py) |
| Experiment grid (local or Cloud Run Job) | [cachelab/sweep.py](cachelab/sweep.py) |
| Wikimedia CDN trace conversion | [cachelab/trace.py](cachelab/trace.py) |
| Load generator for the Memorystore testbed | [cachelab/loadgen/](cachelab/loadgen/) |
| Tables for the LaTeX report | [cachelab/report.py](cachelab/report.py) |
| GCP infrastructure (Terraform) | [infra/bootstrap/](infra/bootstrap/), [infra/main/](infra/main/) |
| Grafana image and dashboard | [grafana/](grafana/) |

## Local

```sh
uv sync --extra loadgen --extra analysis
uv run pytest                                   # 23 tests, including OPT vs exhaustive search
uv run python -m cachelab.sweep --grid zipf,adversary --quick --out results/raw/quick
uv run python -m cachelab.sweep merge --src results/raw/quick --dst results/quick
```

## GCP

Everything is provisioned with Terraform. On this workstation there are no
application default credentials, so every command takes a gcloud token:

```sh
export GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)
```

1. **Bootstrap** ([infra/bootstrap](infra/bootstrap)): creates the project
   `cache-sre-paper` in the organization, links billing, sets a $30/month budget
   and creates the state bucket. The first apply uses local state; the state is
   then migrated into the bucket (`terraform init -migrate-state`).
2. **Main** ([infra/main](infra/main)): creates the VPC with private service
   access, two Memorystore instances (`allkeys-lru` and `allkeys-lfu`), Cloud
   SQL Postgres, Artifact Registry, secrets, Cloud Run services (load generator
   with the Managed Prometheus sidecar, and Grafana) and the simulation job.
   ```sh
   terraform apply -var testbed=true -var image_tag=v1
   ```
   `testbed=false` destroys the billable part (about $0.3/hour) and keeps
   everything else.
3. **Images**: `scripts/build.sh v2` builds both images on Cloud Build. Then
   apply again with the new `image_tag`.
4. **Simulation sweep**:
   ```sh
   gcloud run jobs execute cachelab-sim --region europe-west1 \
     --args=--grid,all,--out,gs://cache-sre-paper-results/sweeps/<date>
   ```
5. **Testbed experiments**: `scripts/experiments.sh capacity|scan|shift|tuned`.
   It changes `maxmemory-gb` and `lfu-decay-time` through Terraform and records
   run ids in `results/runs.tsv`. Per-second results land in
   `gs://cache-sre-paper-results/runs/<id>/`.
6. **Report tables**:
   ```sh
   uv run python -m cachelab.report sweep results/sweep paper/data
   uv run python -m cachelab.report run gs://cache-sre-paper-results/runs/<id> paper/data/tb-<name>
   uv run python -m cachelab.report testbed results/runs.tsv paper/data     # every run in runs.tsv
   uv run python -m cachelab.report scenarios results/runs.tsv paper/data   # scan/shift runs only
   ```
   `testbed` replays each run's exact request stream in the simulator with the
   number of keys Redis actually held, so measured and simulated hit ratios
   sit side by side in `tb-summary.dat` and `tb-scenarios.dat`.
7. **Confidence intervals** for the LRU/LFU differences on Memorystore (paired
   60 s batch means within each run, and the simulator on 10 other request
   streams for run-to-run spread):
   ```sh
   uv run python -m cachelab.stats results/runs.tsv paper/data
   ```

Grafana runs on Cloud Run as `cachelab-grafana`. The admin password is in the
Secret Manager secret `cachelab-grafana-admin`.

## Paper

[paper/main.tex](paper/main.tex) is compiled with XeLaTeX (GHEA Grapalat, polyglossia Armenian).
Figures are pgfplots reading `paper/data/*.dat`.
