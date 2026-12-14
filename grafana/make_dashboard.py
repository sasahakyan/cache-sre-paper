"""Generate grafana/dashboards/cachelab.json.

All panels query Google Cloud Monitoring with PromQL: the load generator's own
metrics arrive through the Managed Prometheus sidecar, Memorystore and Cloud
SQL metrics are Cloud Monitoring system metrics.

    python grafana/make_dashboard.py
"""

import json
from pathlib import Path

PROJECT = "cache-sre-paper"
DS = {"type": "stackdriver", "uid": "gcm"}
COLORS = {"lru": "#E0752D", "lfu": "#3274D9"}

_id = iter(range(1, 1000))


def target(expr: str, ref: str = "A", legend: str = "{{policy}}") -> dict:
    # The Cloud Monitoring plugin treats a query with no timeSeriesList,
    # timeSeriesQuery or sloQuery as a pre-v9 one and rewrites it into an
    # empty builder query, so the PromQL is dropped and nothing runs.
    return {
        "refId": ref,
        "datasource": DS,
        "queryType": "promQL",
        "promQLQuery": {"projectName": PROJECT, "expr": expr, "step": "10s"},
        "timeSeriesList": {"projectName": PROJECT, "view": "FULL"},
        "legendFormat": legend,
    }


def overrides_by_policy() -> list:
    return [
        {
            "matcher": {"id": "byRegexp", "options": f".*{p}.*"},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}],
        }
        for p, c in COLORS.items()
    ]


def timeseries(title, exprs, x, y, w=12, h=8, unit="short", desc="", minv=None, maxv=None, thresholds=None):
    defaults = {"unit": unit, "custom": {"lineWidth": 2, "fillOpacity": 5, "showPoints": "never"}}
    if minv is not None:
        defaults["min"] = minv
    if maxv is not None:
        defaults["max"] = maxv
    if thresholds:
        defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
        defaults["custom"]["thresholdsStyle"] = {"mode": "dashed"}
    return {
        "id": next(_id), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(e, chr(65 + i), lg) for i, (e, lg) in enumerate(exprs)],
        "fieldConfig": {"defaults": defaults, "overrides": overrides_by_policy()},
        "options": {"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "mean"]},
                    "tooltip": {"mode": "multi"}},
    }


def stat(title, expr, x, y, unit="percentunit", w=4, h=4, legend="{{policy}}", decimals=1):
    return {
        "id": next(_id), "type": "stat", "title": title, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, legend=legend)],
        "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals}, "overrides": overrides_by_policy()},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "area",
                    "textMode": "value_and_name"},
    }


def row(title, y):
    return {"id": next(_id), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}}


W = "[1m]"
hit_ratio = f'sum by (policy) (rate(cachelab_requests_total{{result="hit"}}{W})) / sum by (policy) (rate(cachelab_requests_total{W}))'
byte_hit = f'sum by (policy) (rate(cachelab_bytes_total{{result="hit"}}{W})) / sum by (policy) (rate(cachelab_bytes_total{W}))'
db_qps = f"sum by (policy) (rate(cachelab_db_queries_total{W}))"
served = f"sum by (policy) (rate(cachelab_requests_total{W}))"
offered = "max by (policy) (cachelab_offered_rps)"


def quantile(q):
    return f"histogram_quantile({q}, sum by (policy, le) (rate(cachelab_request_seconds_bucket{W})))"


def info(field):
    return f'max by (policy) (cachelab_redis_info{{field="{field}"}})'


panels = [
    row("SLIs: what users and the database feel", 0),
    stat("Hit ratio", hit_ratio, 0, 1),
    stat("Byte hit ratio", byte_hit, 4, 1),
    stat("DB reads / s", db_qps, 8, 1, unit="reqps", decimals=0),
    stat("p99 latency", quantile(0.99), 12, 1, unit="s", decimals=2),
    stat("p50 latency", quantile(0.5), 16, 1, unit="s", decimals=2),
    stat("Offered load", offered, 20, 1, unit="reqps", decimals=0),
    timeseries("Hit ratio  h", [(hit_ratio, "{{policy}}")], 0, 5, unit="percentunit", minv=0, maxv=1,
               desc="Share of requests served from Redis (1-minute window). DB load = RPS x (1 - h)."),
    timeseries("Database reads per second  =  RPS x (1 - h)", [(db_qps, "{{policy}}")], 12, 5, unit="reqps", minv=0,
               desc="Every miss is a Postgres read. The dashed line is an example DB read budget of 100/s.",
               thresholds=[{"color": "transparent", "value": None}, {"color": "red", "value": 100}]),
    timeseries("Latency p50 / p99 (scheduled -> done)",
               [(quantile(0.5), "p50 {{policy}}"), (quantile(0.99), "p99 {{policy}}")], 0, 13, unit="s", minv=0,
               desc="Open-loop latency, including queueing when the backend falls behind."),
    timeseries("Byte hit ratio", [(byte_hit, "{{policy}}")], 12, 13, unit="percentunit", minv=0, maxv=1),
    row("Load and scenario", 21),
    timeseries("Offered vs served requests / s", [(offered, "offered {{policy}}"), (served, "served {{policy}}")],
               0, 22, w=8, unit="reqps", minv=0),
    timeseries("Scenario phase (0 normal, 1 scan, 2 after shift, 3 cold start)",
               [("max by (policy) (cachelab_phase)", "{{policy}}")], 8, 22, w=8, minv=0, maxv=3),
    timeseries("Backlog (scheduled, not yet started)", [("max by (policy) (cachelab_backlog)", "{{policy}}")],
               16, 22, w=8, minv=0),
    row("Redis (INFO, sampled every 5 s by the load generator)", 30),
    timeseries("Memory used vs maxmemory", [(info("used_memory"), "used {{policy}}"), (info("maxmemory"), "max {{policy}}")],
               0, 31, w=8, unit="bytes", minv=0),
    timeseries("Evictions / s", [(f'sum by (policy) (rate(cachelab_redis_info{{field="evicted_keys"}}{W}))', "{{policy}}")],
               8, 31, w=8, minv=0),
    timeseries("Server-side hit ratio (keyspace_hits / lookups)",
               [(f'sum by (policy) (rate(cachelab_redis_info{{field="keyspace_hits"}}{W})) / '
                 f'(sum by (policy) (rate(cachelab_redis_info{{field="keyspace_hits"}}{W})) + '
                 f'sum by (policy) (rate(cachelab_redis_info{{field="keyspace_misses"}}{W})))', "{{policy}}")],
               16, 31, w=8, unit="percentunit", minv=0, maxv=1),
    row("Managed services (Cloud Monitoring system metrics, 60 s resolution)", 39),
    timeseries("Memorystore cache hit ratio",
               [('max by (instance_id) (redis_googleapis_com:stats_cache_hit_ratio{monitored_resource="redis_instance"})',
                 "{{instance_id}}")], 0, 40, w=8, unit="percentunit", minv=0, maxv=1),
    timeseries("Memorystore memory usage ratio",
               [('max by (instance_id) (redis_googleapis_com:stats_memory_usage_ratio{monitored_resource="redis_instance"})',
                 "{{instance_id}}")], 8, 40, w=8, unit="percentunit", minv=0),
    timeseries("Cloud SQL CPU utilisation",
               [('max by (database_id) (cloudsql_googleapis_com:database_cpu_utilization{monitored_resource="cloudsql_database"})',
                 "{{database_id}}")], 16, 40, w=8, unit="percentunit", minv=0, maxv=1),
]

dashboard = {
    "uid": "cachelab",
    "title": "Cache eviction: LRU vs LFU (Memorystore testbed)",
    "tags": ["cachelab", "sre"],
    "timezone": "browser",
    "refresh": "10s",
    "time": {"from": "now-30m", "to": "now"},
    "schemaVersion": 39,
    "panels": panels,
}

out = Path(__file__).parent / "dashboards" / "cachelab.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {out} ({len(panels)} panels)")
