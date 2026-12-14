"""Open-loop, cache-aside load against two Redis instances that differ only in
their eviction policy. Both receive the identical request sequence at the
same offered rate; every miss reads the row from Postgres and writes it back
to Redis, as an application would.

Latency is measured from the moment a request was *scheduled*, not when a
worker picked it up, so queueing under overload is counted (no coordinated
omission).
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
import uuid
from dataclasses import asdict, dataclass, field

import asyncpg
import numpy as np
import redis.asyncio as aioredis
from prometheus_client import Counter, Gauge, Histogram

from .. import store, workloads

POLICIES = ("lru", "lfu")

REQUESTS = Counter("cachelab_requests", "Requests served", ["policy", "result"])
BYTES = Counter("cachelab_bytes", "Value bytes served", ["policy", "result"])
DB_QUERIES = Counter("cachelab_db_queries", "Rows read from Postgres on a miss", ["policy"])
ERRORS = Counter("cachelab_errors", "Failed requests", ["policy"])
LATENCY = Histogram(
    "cachelab_request_seconds",
    "Scheduled-to-done latency of one request",
    ["policy", "result"],
    buckets=(0.0005, 0.001, 0.0015, 0.002, 0.003, 0.004, 0.005, 0.0075, 0.01, 0.015, 0.02, 0.03, 0.05, 0.075, 0.1, 0.2, 0.5, 1, 2, 5),
)
OFFERED = Gauge("cachelab_offered_rps", "Offered request rate", ["policy"])
BACKLOG = Gauge("cachelab_backlog", "Scheduled requests not yet picked up", ["policy"])
PHASE = Gauge("cachelab_phase", "0 normal, 1 scan running, 2 after popularity shift, 3 cold start", ["policy"])
ACTIVE = Gauge("cachelab_run_active", "1 while a run is in progress", ["run_id", "scenario"])
REDIS_INFO = Gauge("cachelab_redis_info", "Selected fields of Redis INFO", ["policy", "field"])

INFO_FIELDS = ("used_memory", "maxmemory", "evicted_keys", "keyspace_hits", "keyspace_misses", "expired_keys")


def _env(name: str, default: str | None = None) -> str:
    v = os.environ.get(name, default)
    if v is None:
        raise RuntimeError(f"missing env {name}")
    return v


class Backends:
    def __init__(self):
        self.redis: dict[str, aioredis.Redis] = {}
        self.db: dict[str, asyncpg.Pool] = {}

    async def open(self) -> None:
        for p in POLICIES:
            port = int(os.environ.get(f"REDIS_{p.upper()}_PORT") or _env("REDIS_PORT", "6379"))
            pool = aioredis.BlockingConnectionPool(
                host=_env(f"REDIS_{p.upper()}_HOST"), port=port, password=os.environ.get(f"REDIS_{p.upper()}_AUTH"),
                max_connections=96, timeout=10, socket_timeout=5, socket_connect_timeout=5,
            )
            self.redis[p] = aioredis.Redis(connection_pool=pool)
            self.db[p] = await asyncpg.create_pool(
                host=_env("DB_HOST"), port=int(_env("DB_PORT", "5432")), database=_env("DB_NAME"), user=_env("DB_USER"), password=_env("DB_PASSWORD"),
                min_size=2, max_size=24, command_timeout=10,
            )

    async def close(self) -> None:
        for r in self.redis.values():
            await r.aclose()
        for d in self.db.values():
            await d.close()

    async def info(self) -> dict:
        out = {}
        for p, r in self.redis.items():
            info = await r.info()
            out[p] = {k: info.get(k) for k in (*INFO_FIELDS, "maxmemory_policy", "used_memory_human")}
            out[p]["dbsize"] = await r.dbsize()
        return out


# ------------------------------------------------------------------ seeding
SCHEMA = "CREATE TABLE IF NOT EXISTS items (id bigint PRIMARY KEY, payload text NOT NULL)"


def value_sizes(n: int, mean: int, sigma: float, seed: int) -> np.ndarray:
    """Log-normal object sizes with the given mean, clipped to [128 B, 64 KiB]."""
    rng = np.random.default_rng(seed)
    mu = math.log(mean) - sigma**2 / 2
    return np.clip(rng.lognormal(mu, sigma, n), 128, 65536).astype(np.int32)


async def seed(db: asyncpg.Pool, n: int, mean: int, sigma: float, seed_: int) -> dict:
    sizes = value_sizes(n, mean, sigma, seed_)
    t = time.time()
    async with db.acquire() as con:
        await con.execute(SCHEMA)
        async with con.transaction():
            await con.execute("TRUNCATE items")
            await con.execute("CREATE TEMP TABLE sizes (id bigint, size int) ON COMMIT DROP")
            await con.copy_records_to_table("sizes", records=list(zip(range(n), sizes.tolist())))
            await con.execute(
                "INSERT INTO items SELECT id, substr(repeat(md5(id::text), size / 32 + 1), 1, size) FROM sizes",
                timeout=3600,
            )
        await con.execute("ANALYZE items", timeout=600)
    return {"rows": n, "mean_size": float(sizes.mean()), "total_bytes": int(sizes.sum()), "seconds": round(time.time() - t, 1)}


# ------------------------------------------------------------------ runs
@dataclass
class RunSpec:
    scenario: str = "zipf"  # zipf | scan | shift | coldstart
    n: int = 500_000  # objects the Zipf traffic draws from (ids 0..n-1)
    alpha: float = 0.9
    rps: int = 500  # offered load per policy
    duration_s: int = 600
    seed: int = 0
    flush: bool = False  # start both caches empty
    scan_start_s: int = 0
    scan_keys: int = 200_000  # ids n..n+scan_keys-1, i.e. a second "table"
    scan_frac: float = 0.5
    shift_at_s: int = 0
    workers: int = 64


@dataclass
class Second:
    requests: int = 0
    hits: int = 0
    errors: int = 0
    bytes_req: int = 0
    bytes_hit: int = 0
    lat: list = field(default_factory=list)


class Run:
    def __init__(self, spec: RunSpec, backends: Backends, bucket: str | None):
        self.spec = spec
        self.b = backends
        self.bucket = bucket
        self.id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.state = "pending"
        self.started = 0.0
        self.error = ""
        self.keys, self.phase = self._sequence()
        self.seconds = {p: [Second() for _ in range(spec.duration_s + 120)] for p in POLICIES}
        self.redis_samples: list[dict] = []
        self.task: asyncio.Task | None = None

    def _sequence(self) -> tuple[np.ndarray, np.ndarray]:
        s = self.spec
        length = s.rps * s.duration_s
        phase = np.zeros(length, dtype=np.int8)
        if s.scenario in ("zipf", "coldstart"):
            keys = workloads.zipf(s.n, s.alpha, length, seed=s.seed)
            if s.scenario == "coldstart":
                phase[:] = 3
        elif s.scenario == "shift":
            at = s.rps * s.shift_at_s
            keys = workloads.popularity_shift(s.n, s.alpha, length, shift_at=at, seed=s.seed)
            phase[at:] = 2
        elif s.scenario == "scan":
            scan = np.arange(s.n, s.n + s.scan_keys, dtype=np.int64)
            base = workloads.zipf(s.n, s.alpha, length - s.scan_keys, seed=s.seed)
            keys, flags = workloads.with_scan(base, s.rps * s.scan_start_s, scan, s.scan_frac, seed=s.seed)
            phase[flags] = 1
        else:
            raise ValueError(f"unknown scenario {s.scenario}")
        return keys, phase

    # -------------------------------------------------------------- driving
    async def _serve(self, policy: str, queue: asyncio.Queue) -> None:
        r, db = self.b.redis[policy], self.b.db[policy]
        loop = asyncio.get_running_loop()
        while True:
            item = await queue.get()
            if item is None:
                return
            key, sched = item
            sec = self.seconds[policy][min(int(sched - self.started), len(self.seconds[policy]) - 1)]
            try:
                name = f"k:{key}"
                val = await r.get(name)
                if val is not None:
                    result, size = "hit", len(val)
                else:
                    payload = await db.fetchval("SELECT payload FROM items WHERE id = $1", key)
                    DB_QUERIES.labels(policy).inc()
                    data = (payload or "").encode()
                    await r.set(name, data)
                    result, size = "miss", len(data)
                lat = loop.time() - sched
                REQUESTS.labels(policy, result).inc()
                BYTES.labels(policy, result).inc(size)
                LATENCY.labels(policy, result).observe(lat)
                sec.requests += 1
                sec.bytes_req += size
                if result == "hit":
                    sec.hits += 1
                    sec.bytes_hit += size
                sec.lat.append(lat)
            except Exception:  # noqa: BLE001 - counted, the run goes on
                ERRORS.labels(policy).inc()
                sec.errors += 1

    async def _pace(self, queues: dict[str, asyncio.Queue]) -> None:
        """Release request i at started + i / rps to every policy's queue."""
        loop = asyncio.get_running_loop()
        rps = self.spec.rps
        keys = self.keys.tolist()
        phase = self.phase
        for p in POLICIES:
            OFFERED.labels(p).set(rps)
        i = 0
        while i < len(keys):
            now = loop.time()
            due = min(len(keys), int((now - self.started) * rps) + 1)
            for p in POLICIES:
                PHASE.labels(p).set(int(phase[min(i, len(keys) - 1)]))
            while i < due:
                sched = self.started + i / rps
                for p in POLICIES:
                    queues[p].put_nowait((keys[i], sched))
                i += 1
            for p in POLICIES:
                BACKLOG.labels(p).set(queues[p].qsize())
            await asyncio.sleep(0.005)

    async def _sample_redis(self) -> None:
        while True:
            try:
                info = await self.b.info()
                row = {"t": round(asyncio.get_running_loop().time() - self.started, 1)}
                for p, fields in info.items():
                    for f in INFO_FIELDS:
                        if fields.get(f) is not None:
                            REDIS_INFO.labels(p, f).set(fields[f])
                            row[f"{p}_{f}"] = fields[f]
                    row[f"{p}_dbsize"] = fields["dbsize"]
                self.redis_samples.append(row)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(5)

    async def execute(self) -> None:
        s = self.spec
        ACTIVE.labels(self.id, s.scenario).set(1)
        sampler = None
        try:
            if s.flush or s.scenario == "coldstart":
                for r in self.b.redis.values():
                    await r.flushall()
            loop = asyncio.get_running_loop()
            queues = {p: asyncio.Queue() for p in POLICIES}
            self.state = "running"
            self.started = loop.time()
            sampler = asyncio.create_task(self._sample_redis())
            workers = [asyncio.create_task(self._serve(p, queues[p])) for p in POLICIES for _ in range(s.workers)]
            await self._pace(queues)
            for p in POLICIES:
                for _ in range(s.workers):
                    queues[p].put_nowait(None)
            await asyncio.gather(*workers)
            self.state = "done"
        except asyncio.CancelledError:
            self.state = "cancelled"
        except Exception as e:  # noqa: BLE001
            self.state, self.error = "failed", repr(e)
        finally:
            if sampler:
                sampler.cancel()
            ACTIVE.labels(self.id, s.scenario).set(0)
            for p in POLICIES:
                OFFERED.labels(p).set(0)
                BACKLOG.labels(p).set(0)
            await asyncio.to_thread(self.save)

    # -------------------------------------------------------------- results
    def per_second(self) -> list[dict]:
        rows = []
        last = int(len(self.keys) / self.spec.rps) + 1
        for p in POLICIES:
            for t, sec in enumerate(self.seconds[p][: last + 30]):
                if not sec.requests and t > last:
                    break
                lat = np.asarray(sec.lat) if sec.lat else None
                rows.append({
                    "t": t, "policy": p, "requests": sec.requests, "hits": sec.hits, "errors": sec.errors,
                    "bytes_req": sec.bytes_req, "bytes_hit": sec.bytes_hit,
                    "phase": int(self.phase[min(t * self.spec.rps, len(self.phase) - 1)]),
                    "p50_ms": round(float(np.percentile(lat, 50)) * 1000, 3) if lat is not None else "",
                    "p99_ms": round(float(np.percentile(lat, 99)) * 1000, 3) if lat is not None else "",
                })
        return rows

    def summary(self) -> dict:
        out = {"id": self.id, "state": self.state, "error": self.error, "spec": asdict(self.spec)}
        if self.started:
            out["elapsed_s"] = round(asyncio.get_event_loop().time() - self.started, 1) if self.state == "running" else None
        totals = {}
        for p in POLICIES:
            secs = self.seconds[p]
            req = sum(s.requests for s in secs)
            hits = sum(s.hits for s in secs)
            breq = sum(s.bytes_req for s in secs)
            bhit = sum(s.bytes_hit for s in secs)
            lat = np.concatenate([np.asarray(s.lat) for s in secs if s.lat]) if req else np.array([0.0])
            totals[p] = {
                "requests": req, "hits": hits, "errors": sum(s.errors for s in secs),
                "hit_ratio": round(hits / req, 4) if req else None,
                "byte_hit_ratio": round(bhit / breq, 4) if breq else None,
                "p50_ms": round(float(np.percentile(lat, 50)) * 1000, 3),
                "p99_ms": round(float(np.percentile(lat, 99)) * 1000, 3),
            }
        out["totals"] = totals
        return out

    def save(self) -> None:
        if not self.bucket:
            return
        import csv
        import io

        prefix = f"gs://{self.bucket}/runs/{self.id}"
        store.write_text(f"{prefix}/summary.json", json.dumps(self.summary(), indent=2))
        rows = self.per_second()
        if rows:
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
            store.write_text(f"{prefix}/seconds.csv", buf.getvalue())
        if self.redis_samples:
            buf = io.StringIO()
            fields = sorted({k for r in self.redis_samples for k in r}, key=lambda k: (k != "t", k))
            w = csv.DictWriter(buf, fieldnames=fields)
            w.writeheader()
            w.writerows(self.redis_samples)
            store.write_text(f"{prefix}/redis.csv", buf.getvalue())
