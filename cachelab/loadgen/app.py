"""HTTP control plane for the load generator (Cloud Run, IAM-only).

    GET  /healthz           liveness, no backend calls
    GET  /status            backend reachability, Redis INFO, current run
    POST /seed              (re)fill Postgres: {"n", "mean_size", "sigma", "seed"}
    POST /flush             empty both caches
    POST /runs              start a run (RunSpec fields as JSON)
    GET  /runs/current      progress of the current or last run
    POST /runs/stop         cancel the current run
    GET  /metrics           Prometheus exposition, scraped by the GMP sidecar
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from dataclasses import fields

from fastapi import Body, FastAPI, HTTPException, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .engine import Backends, Run, RunSpec, seed

state: dict = {"run": None, "seed": None, "backend_error": None}
backends = Backends()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start even if a backend is unreachable, so /status can say why.
    try:
        await backends.open()
    except Exception as e:  # noqa: BLE001
        state["backend_error"] = repr(e)
    yield
    run: Run | None = state["run"]
    if run and run.task and not run.task.done():
        run.task.cancel()
    await backends.close()


app = FastAPI(title="cachelab-loadgen", lifespan=lifespan)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/status")
async def status():
    out: dict = {"seed": state["seed"], "backend_error": state["backend_error"]}
    try:
        out["redis"] = await backends.info()
    except Exception as e:  # noqa: BLE001
        out["redis"] = {"error": repr(e)}
    try:
        async with backends.db["lru"].acquire() as con:
            out["db"] = {
                "rows": await con.fetchval("SELECT count(*) FROM items") if await con.fetchval("SELECT to_regclass('items')") else 0,
                "version": await con.fetchval("SHOW server_version"),
            }
    except Exception as e:  # noqa: BLE001
        out["db"] = {"error": repr(e)}
    run: Run | None = state["run"]
    out["run"] = run.summary() if run else None
    return out


@app.post("/seed")
async def seed_db(n: int = Body(1_000_000), mean_size: int = Body(4096), sigma: float = Body(1.0), seed_: int = Body(0, alias="seed")):
    if state["seed"] and state["seed"].get("state") == "running":
        raise HTTPException(409, "seeding already running")
    state["seed"] = {"state": "running", "n": n}

    async def job():
        try:
            state["seed"] = {"state": "done", **await seed(backends.db["lru"], n, mean_size, sigma, seed_)}
        except Exception as e:  # noqa: BLE001
            state["seed"] = {"state": "failed", "error": repr(e)}

    asyncio.create_task(job())
    return state["seed"]


@app.post("/flush")
async def flush():
    for r in backends.redis.values():
        await r.flushall()
    return await backends.info()


@app.post("/runs")
async def start_run(body: dict = Body(...)):
    run: Run | None = state["run"]
    if run and run.state in ("pending", "running"):
        raise HTTPException(409, f"run {run.id} is still {run.state}")
    known = {f.name for f in fields(RunSpec)}
    unknown = set(body) - known
    if unknown:
        raise HTTPException(422, f"unknown fields: {sorted(unknown)}")
    try:
        new = Run(RunSpec(**body), backends, os.environ.get("RESULTS_BUCKET"))
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    state["run"] = new
    new.task = asyncio.create_task(new.execute())
    return {"id": new.id, "requests_per_policy": len(new.keys)}


@app.get("/runs/current")
async def current():
    run: Run | None = state["run"]
    if not run:
        raise HTTPException(404, "no run yet")
    return run.summary()


@app.post("/runs/stop")
async def stop():
    run: Run | None = state["run"]
    if not run or not run.task or run.task.done():
        raise HTTPException(404, "nothing running")
    run.task.cancel()
    return {"id": run.id, "state": "cancelling"}


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), loop="uvloop", log_level="info")
