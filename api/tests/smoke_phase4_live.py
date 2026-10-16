"""Live smoke test of the phase 4 HTTP contract against a real Ollama and a real renderer.

Starts the API in-process (uvicorn on 127.0.0.1, token + owner headers, data in /data/smoke_p4, NOT data/projects)
and a tiny webhook receiver, then walks through the bot's scenario and records every status code, event and webhook.

Run (from the repo root):
    docker compose --profile tools run --rm -e PYTHONPATH=/srv -v $PWD/api/tests:/srv/tests -v $PWD/data:/data \
        --entrypoint python eval /srv/tests/smoke_phase4_live.py

A check passes only if it was really observed; the result is /srv/evals/results/phase4_smoke.json.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request

from app.config import Settings
from app.main import create_app
from app.storage import ProjectStore

# The renderer sidecar resolves paths against its own /data (= the host ./data), while this script keeps its
# project files in /data/smoke_p4: hand the renderer paths relative to /data, as verify_phase3_live.py does.
ProjectStore.rel = lambda self, path: str(Path(path).resolve().relative_to(Path("/data")))  # type: ignore[method-assign]

logging.basicConfig(level=logging.WARNING)
TOKEN = "smoke-token"
OWNER = {"X-Archon-Owner": "tg:1001"}
OTHER = {"X-Archon-Owner": "tg:2002"}
AUTH = {"Authorization": f"Bearer {TOKEN}"}
API, HOOK = "http://127.0.0.1:8099", "http://127.0.0.1:8098"
TYPES = ["system_context", "container_services", "data_flow_sequence", "data_model_erd", "deployment_runtime"]

report: dict = {"checks": [], "calls": []}


def check(name: str, ok: bool, detail: object = None) -> None:
    report["checks"].append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f"  {detail}" if detail is not None and not ok else ""), flush=True)


async def call(c: httpx.AsyncClient, method: str, url: str, headers: dict | None = None, **kw) -> httpx.Response:
    t0 = time.perf_counter()
    r = await c.request(method, url, headers={**AUTH, **(headers or {})}, **kw)
    report["calls"].append({"method": method, "url": url, "owner": (headers or {}).get("X-Archon-Owner"),
                            "status": r.status_code, "seconds": round(time.perf_counter() - t0, 2)})
    return r


async def poll_events(c: httpx.AsyncClient, pid: str, job_id: str, after: int = 0, timeout: float = 900) -> list[dict]:
    """Follow events?after=n the way the bot does, until job_done of this job."""
    got: list[dict] = []
    end = time.time() + timeout
    while time.time() < end:
        r = await call(c, "GET", f"/projects/{pid}/events", OWNER, params={"after": after})
        body = r.json()
        for e in body["events"]:
            got.append(e)
            if e["type"] == "job_done" and e["job_id"] == job_id:
                return got
        after = body["last"]
        await asyncio.sleep(1.0)
    raise TimeoutError(f"no job_done for {job_id}")


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


async def main() -> int:
    base = Path("/data/smoke_p4")
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True)
    settings = Settings(
        data_dir=base, renderer_url=os.getenv("RENDERER_URL", "http://renderer:8081"),
        ollama_url=os.getenv("OLLAMA_URL", "http://192.168.1.20:11434"), ollama_model=os.getenv("OLLAMA_MODEL", "gemma4:12b"),
        num_ctx=16384, max_repair_attempts=2, api_token=TOKEN, max_jobs_per_owner=2,
    )
    report["model"] = settings.ollama_model

    hooks: list[dict] = []
    recv = FastAPI()

    @recv.post("/hook")
    async def hook(request: Request):
        hooks.append(await request.json())
        return {"ok": True}

    servers = [uvicorn.Server(uvicorn.Config(a, host="127.0.0.1", port=p, log_level="warning")) for a, p in ((create_app(settings), 8099), (recv, 8098))]
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    while not all(s.started for s in servers):
        await asyncio.sleep(0.1)

    case = Path("/srv/evals/cases/lavka")
    body = {"prompt": (case / "prompt.txt").read_text(encoding="utf-8"), "research_md": (case / "research.md").read_text(encoding="utf-8"), "name": "Лавка"}
    try:
        async with httpx.AsyncClient(base_url=API, timeout=120) as c:
            # --- auth
            r = await c.get("/projects")
            check("no token -> 401", r.status_code == 401, r.status_code)
            r = await c.get("/health")
            check("/health without token answers (200 or 503, never 401)", r.status_code in (200, 503), r.status_code)
            report["health"] = r.json()
            check("Ollama and renderer are up (live run is meaningful)", r.status_code == 200, r.json())
            if r.status_code != 200:
                raise SystemExit("Ollama or renderer unavailable: live smoke impossible")

            # --- create + follow events
            r = await call(c, "POST", "/projects", OWNER, json=body)
            check("POST /projects -> 202 with job_id", r.status_code == 202 and "job_id" in r.json(), r.status_code)
            pid, job_id = r.json()["id"], r.json()["job_id"]
            j = (await call(c, "GET", f"/jobs/{job_id}", OWNER)).json()
            report["first_job_after_create"] = {k: j[k] for k in ("status", "position", "kind")}
            events = await poll_events(c, pid, job_id)
            report["generate_events"] = events
            ns = [e["n"] for e in events]
            check("events are numbered 1..N without gaps", ns == list(range(1, len(ns) + 1)), ns)
            check("every generate event carries the job id", all(e["job_id"] == job_id for e in events))
            stages = [e["data"]["stage"] for e in events if e["type"] == "stage_started"]
            check("5 extraction stages then render", stages[:5] == ["extract_system", "extract_relations", "extract_data", "extract_scenarios", "extract_deployment"] and "render" in stages, stages)
            ready = sorted(e["data"]["diagram"] for e in events if e["type"] == "diagram_ready")
            check("diagram_ready for all 5 diagrams", ready == sorted(TYPES), ready)
            job = (await call(c, "GET", f"/jobs/{job_id}", OWNER)).json()
            check("generate job done, position null", job["status"] == "done" and job["position"] is None, {k: job[k] for k in ("status", "position", "error")})
            proj = (await call(c, "GET", f"/projects/{pid}", OWNER)).json()
            check("project ready, owner stored", proj["status"] == "ready" and proj["owner"] == "tg:1001", [proj["status"], proj["owner"]])
            check("foreign owner gets 404", (await call(c, "GET", f"/projects/{pid}", OTHER)).status_code == 404)
            check("foreign owner gets 404 for events and jobs",
                  (await call(c, "GET", f"/projects/{pid}/events", OTHER)).status_code == 404 and (await call(c, "GET", f"/jobs/{job_id}", OTHER)).status_code == 404)

            # --- refine with callback, queue behaviour while it runs
            last = events[-1]["n"]
            r = await call(c, "POST", f"/projects/{pid}/refine", OWNER, json={"instruction": "Замени RabbitMQ на Kafka", "callback_url": f"{HOOK}/hook"})
            check("refine -> 202 with job_id", r.status_code == 202 and r.json().get("job_id"), r.text[:200])
            rjob = r.json()["job_id"]
            report["refine_accepted"] = {k: r.json().get(k) for k in ("status", "position", "kind")}
            j = (await call(c, "GET", f"/jobs/{rjob}", OWNER)).json()
            report["refine_job_while_active"] = {k: j[k] for k in ("status", "position")}
            check("GET /jobs/{id} shows position 0 (running) or 1 (queued)", j["position"] in (0, 1), j["position"])
            r2 = await call(c, "POST", f"/projects/{pid}/refine", OWNER, json={"instruction": "Добавь Redis"})
            check("second refine of the same project during the job -> 409", r2.status_code == 409, r2.status_code)
            r3 = await call(c, "POST", f"/projects/{pid}/diagrams/system_context/reattach", OWNER)
            check("reattach during the job -> 409", r3.status_code == 409, r3.status_code)
            r4 = await call(c, "POST", f"/projects/{pid}/diagrams/system_context/revert", OWNER, json={"version": 1})
            check("diagram revert during the job -> 409", r4.status_code == 409, r4.status_code)
            # owner limit: refine job (1) + a new project (2) fill the limit of 2, the third creation is refused
            rp = await call(c, "POST", "/projects", OWNER, json={**body, "name": "Лавка 2"})
            check("second active job of the owner is accepted (limit is 2)", rp.status_code == 202, rp.status_code)
            pid2, job2 = rp.json().get("id"), rp.json().get("job_id")
            if job2:
                j2 = (await call(c, "GET", f"/jobs/{job2}", OWNER)).json()
                report["second_project_job_position"] = j2["position"]
                check("job of the second project waits behind the refine (position >= 1)", j2["position"] and j2["position"] >= 1, j2["position"])
            r5 = await call(c, "POST", "/projects", OWNER, json={**body, "name": "Лавка 3"})
            check("third active job of the owner -> 429 with Retry-After", r5.status_code == 429 and "retry-after" in r5.headers, [r5.status_code, dict(r5.headers)])
            n_projects = len((await call(c, "GET", "/projects", OWNER)).json())
            check("the rejected request left no project behind", n_projects == 2, n_projects)
            r6 = await call(c, "POST", "/projects", OTHER, json={**body, "name": "чужой"})
            check("another owner is not limited by the first one (202)", r6.status_code == 202, r6.status_code)
            other_pid, other_job = r6.json().get("id"), r6.json().get("job_id")

            revents = await poll_events(c, pid, rjob, after=last)
            report["refine_events"] = revents
            rj = (await call(c, "GET", f"/jobs/{rjob}", OWNER)).json()
            report["refine_job"] = rj
            check("refine job done", rj["status"] == "done", rj.get("error"))
            res = rj.get("result") or {}
            check("refine result has entities_version/changed/unrendered_diagrams", {"entities_version", "changed", "unrendered_diagrams"} <= set(res), sorted(res))
            for _ in range(50):  # the receiver gets job_done asynchronously
                if any(h["event"]["type"] == "job_done" and h["job_id"] == rjob for h in hooks):
                    break
                await asyncio.sleep(0.2)
            mine = [h for h in hooks if h["job_id"] == rjob]
            report["webhooks"] = hooks
            check("webhooks of the refine job equal its polled events, in order", [h["event"]["n"] for h in mine] == [e["n"] for e in revents], [h["event"]["n"] for h in mine])
            check("webhooks carry project_id and job_id", all(h["project_id"] == pid for h in mine))
            check("no webhooks for jobs without callback_url", all(h["job_id"] == rjob for h in hooks))

            # --- artefacts of the refined project
            proj = (await call(c, "GET", f"/projects/{pid}", OWNER)).json()
            sizes: dict[str, list[int]] = {}
            for t in TYPES:
                r = await call(c, "GET", f"/projects/{pid}/diagrams/{t}/png", OWNER)
                ok = r.status_code == 200
                if ok:
                    sizes[t] = list(png_size(r.content))
                check(f"png {t}: 200 and within 2400x4800", ok and sizes[t][0] <= 2400 and sizes[t][1] <= 4800, sizes.get(t))
            report["png_sizes"] = sizes
            r = await call(c, "GET", f"/projects/{pid}/diagrams/container_services/svg", OWNER)
            check("svg 200, image/svg+xml, starts with <svg", r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and "<svg" in r.text[:500], [r.status_code, r.headers.get("content-type")])
            report["svg_bytes"] = len(r.content)
            check("no stale kafka/rabbit mismatch: container_services mentions Kafka and not RabbitMQ",
                  (lambda m: "kafka" in m.lower() and "rabbit" not in m.lower())((await call(c, "GET", f"/projects/{pid}/diagrams/container_services/mmd", OWNER)).text))

            # --- let the remaining queued jobs finish so shutdown is clean
            for p_, j_, own in ((pid2, job2, OWNER), (other_pid, other_job, OTHER)):
                if not j_:
                    continue
                end = time.time() + 900
                while time.time() < end:
                    s = (await call(c, "GET", f"/jobs/{j_}", own)).json()["status"]
                    if s in ("done", "failed"):
                        report.setdefault("other_jobs", {})[j_] = s
                        break
                    await asyncio.sleep(2)
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)

    failed = [x["check"] for x in report["checks"] if not x["ok"]]
    report["passed"], report["failed"] = len(report["checks"]) - len(failed), failed
    out = Path(os.getenv("SMOKE_OUT", "/srv/evals/results/phase4_smoke.json"))
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report['passed']}/{len(report['checks'])} checks passed. Report: {out}")
    if not failed:
        shutil.rmtree(base, ignore_errors=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
