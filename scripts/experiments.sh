#!/usr/bin/env bash
# Run the testbed experiments one after another and record the run ids.
#   scripts/experiments.sh capacity   # Zipf at maxmemory 0.6, 0.4, 0.3, 0.2 GB
#   scripts/experiments.sh scan       # sequential scan at 0.4 GB
#   scripts/experiments.sh shift      # popularity shift at 0.4 GB
#   scripts/experiments.sh tuned      # Zipf + shift at 0.4 GB with lfu-decay-time=10
# maxmemory is changed through Terraform, never by hand.
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT=cache-sre-paper
TAG="${IMAGE_TAG:-v1}"
URL="$(cd infra/main && GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform output -raw loadgen_url)"
LOG=results/runs.tsv
mkdir -p results

set_maxmemory() { # gb [lfu-decay-minutes]
  (cd infra/main && GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) \
    terraform apply -input=false -no-color -auto-approve \
      -var testbed=true -var image_tag="$TAG" -var redis_maxmemory_gb="$1" \
      ${2:+-var redis_lfu_decay_minutes="$2"} | tail -1)
}

api() { # method path [json]
  curl -sf -X "$1" -H "Authorization: Bearer $(gcloud auth print-identity-token)" \
    -H 'content-type: application/json' "$URL$2" ${3:+-d "$3"}
}

run() { # name maxmemory json
  local name=$1 mem=$2 spec=$3 id state
  id=$(api POST /runs "$spec" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
  echo "$(date +%H:%M:%S) $name ($mem GB) started $id"
  while true; do
    sleep 30
    state=$(api GET /runs/current | python3 -c 'import json,sys; print(json.load(sys.stdin)["state"])') || continue
    [[ $state == running || $state == pending ]] || break
  done
  printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$mem" "$id" "$state" "$spec" >> "$LOG"
  api GET /runs/current | python3 -c '
import json, sys
d = json.load(sys.stdin)
for p, t in d["totals"].items():
    print("  {}: h={hit_ratio} bh={byte_hit_ratio} p50={p50_ms}ms p99={p99_ms}ms errors={errors}".format(p, **t))'
}

# 750 req/s per policy for 20 min touches ~1.1 GiB of distinct objects, so
# every cache size below is full for most of the run.
ZIPF='"scenario":"zipf","n":1000000,"alpha":0.9,"rps":750,"flush":true'

case "${1:-}" in
  capacity)
    for mem in ${CAP_SIZES:-0.6 0.4 0.3 0.2}; do
      set_maxmemory "$mem"
      run "capacity" "$mem" "{$ZIPF,\"duration_s\":1200}"
    done ;;
  scan)
    set_maxmemory 0.4
    run "scan" 0.4 '{"scenario":"scan","n":1000000,"alpha":0.9,"rps":750,"flush":true,"duration_s":1800,"scan_start_s":600,"scan_keys":200000,"scan_frac":0.5}' ;;
  shift)
    set_maxmemory 0.4
    run "shift" 0.4 '{"scenario":"shift","n":1000000,"alpha":0.9,"rps":750,"flush":true,"duration_s":1800,"shift_at_s":900}' ;;
  tuned)
    # Same Zipf run as capacity at 0.4 GB, LFU counters decaying 10x slower.
    set_maxmemory 0.4 10
    run "tuned-decay10" 0.4 "{$ZIPF,\"duration_s\":1200}"
    run "shift-decay10" 0.4 '{"scenario":"shift","n":1000000,"alpha":0.9,"rps":750,"flush":true,"duration_s":1800,"shift_at_s":900}' ;;
  *)
    sed -n '2,7p' "$0"; exit 1 ;;
esac
