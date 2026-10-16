from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.config import Settings

from .conftest import FakeLLM, FakeRenderer, wait_done

BODY = {"prompt": "Shop with gateway", "research_md": "# Research\nSome text"}


class Gate:
    """Blocks every LLM call until opened, so tests control when a job finishes."""

    def __init__(self, llm: FakeLLM) -> None:
        self.open = threading.Event()
        self.order: list[str] = []
        orig = llm.generate

        async def gated(system, prompt, schema=None):
            while not self.open.is_set():
                await asyncio.sleep(0.01)
            return await orig(system, prompt, schema)

        llm.generate = gated


def make(tmp_path, llm, **kw) -> TestClient:
    return TestClient(create_app(Settings(data_dir=tmp_path, max_repair_attempts=2, **kw), llm, FakeRenderer(tmp_path)))


def create(c: TestClient, owner: str | None = None) -> dict:
    r = c.post("/projects", json=BODY, headers={"X-Archon-Owner": owner} if owner else {})
    assert r.status_code == 202, r.text
    return r.json()


def wait_job(c: TestClient, jid: str, timeout: float = 15.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/jobs/{jid}").json()
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_create_returns_job_id_and_job_finishes(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        j = wait_job(c, p["job_id"])
        assert j["status"] == "done" and j["kind"] == "generate" and j["project_id"] == p["id"]
        assert j["position"] is None and j["started_at"] and j["finished_at"]
        assert [x["id"] for x in c.get(f"/projects/{p['id']}/jobs").json()] == [p["job_id"]]
        assert wait_done(c, p["id"])["status"] == "ready"


def test_jobs_run_one_at_a_time_in_fifo_order_with_positions(tmp_path):
    llm = FakeLLM()
    gate = Gate(llm)
    with make(tmp_path, llm, max_jobs_per_owner=5) as c:
        ps = [create(c) for _ in range(3)]
        jobs = [c.get(f"/jobs/{p['job_id']}").json() for p in ps]
        deadline = time.time() + 5
        while c.get(f"/jobs/{ps[0]['job_id']}").json()["status"] != "running" and time.time() < deadline:
            time.sleep(0.02)
        pos = [c.get(f"/jobs/{p['job_id']}").json()["position"] for p in ps]
        assert pos == [0, 1, 2]
        assert c.get(f"/jobs/{ps[1]['job_id']}").json()["status"] == "queued"
        gate.open.set()
        done = [wait_job(c, p["job_id"]) for p in ps]
        assert [d["status"] for d in done] == ["done"] * 3
        starts = [d["started_at"] for d in done]
        assert starts == sorted(starts) and done[0]["finished_at"] <= done[1]["started_at"] <= done[1]["finished_at"] <= done[2]["started_at"]
        assert len(jobs) == 3


def test_owner_job_limit_returns_429_and_leaves_no_project(tmp_path):
    llm = FakeLLM()
    gate = Gate(llm)
    with make(tmp_path, llm, max_jobs_per_owner=2) as c:
        create(c, "tg:1"), create(c, "tg:1")
        r = c.post("/projects", json=BODY, headers={"X-Archon-Owner": "tg:1"})
        assert r.status_code == 429 and "Retry-After" in r.headers
        assert len(c.get("/projects", headers={"X-Archon-Owner": "tg:1"}).json()) == 2  # the rejected one was not created
        assert create(c, "tg:2")["job_id"]  # other owners are not affected
        assert create(c, None)["job_id"]  # admin is not limited
        gate.open.set()


def test_limit_frees_up_when_a_job_finishes(tmp_path):
    with make(tmp_path, FakeLLM(), max_jobs_per_owner=1) as c:
        p = create(c, "tg:1")
        wait_job(c, p["job_id"])
        assert create(c, "tg:1")["job_id"]


def test_project_with_active_job_rejects_second_job(tmp_path):
    llm = FakeLLM()
    gate = Gate(llm)
    with make(tmp_path, llm) as c:
        p = create(c)
        for url, body in [("/generate", {}), ("/refine", {"instruction": "x"}), ("/entities/revert", {"version": 1}),
                          ("/diagrams/system_context/refine", {"instruction": "x"})]:
            assert c.post(f"/projects/{p['id']}{url}", json=body).status_code == 409, url
        assert c.delete(f"/projects/{p['id']}").status_code == 409
        gate.open.set()
        wait_job(c, p["job_id"])


def test_failed_job_records_error(tmp_path):
    llm = FakeLLM()
    with make(tmp_path, llm) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        r = c.post(f"/projects/{p['id']}/entities/revert?wait=true", json={"version": 99})
        assert r.status_code == 409  # wait=true keeps the original HTTP mapping
        jobs = c.get(f"/projects/{p['id']}/jobs").json()
        assert jobs[0]["kind"] == "revert_entities" and jobs[0]["status"] == "failed" and "99" in jobs[0]["error"]


def test_jobs_are_isolated_between_owners(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c, "tg:1")
        assert c.get(f"/jobs/{p['job_id']}", headers={"X-Archon-Owner": "tg:1"}).status_code == 200
        assert c.get(f"/jobs/{p['job_id']}", headers={"X-Archon-Owner": "tg:2"}).status_code == 404
        assert c.get(f"/projects/{p['id']}/jobs", headers={"X-Archon-Owner": "tg:2"}).status_code == 404
        assert c.get("/jobs/ffffffffffff").status_code == 404
        wait_job(c, p["job_id"])


def test_jobs_are_persisted_on_disk(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
    from app.storage import ProjectStore

    jobs = ProjectStore(tmp_path).load_jobs(p["id"])
    assert [j.id for j in jobs] == [p["job_id"]] and jobs[0].status.value == "done"


# ---------------------------------------------------------------- 4.4: async refine
def test_refine_is_202_with_job_id_and_result_in_job(tmp_path):
    llm = FakeLLM()
    with make(tmp_path, llm) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        llm.script = ['{"summary_of_changes": "noop", "operations": []}']
        r = c.post(f"/projects/{p['id']}/refine", json={"instruction": "ничего"})
        assert r.status_code == 202 and r.json()["kind"] == "refine_project" and r.json()["job_id"]
        j = wait_job(c, r.json()["job_id"])
        assert j["status"] == "done" and j["result"]["changed"] is False and j["result"]["entities_version"] == 1


def test_entities_revert_and_diagram_refine_are_202_and_wait_true_keeps_old_body(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        pid = p["id"]
        r = c.post(f"/projects/{pid}/entities/revert", json={"version": 1})
        assert r.status_code == 202
        j = wait_job(c, r.json()["job_id"])
        assert j["status"] == "done" and j["result"]["reverted_to"] == 1 and j["result"]["entities_version"] == 2
        r = c.post(f"/projects/{pid}/diagrams/system_context/refine", json={"instruction": "x"})
        assert r.status_code == 202 and r.json()["kind"] == "refine_diagram"
        j = wait_job(c, r.json()["job_id"])
        assert j["status"] == "done" and j["result"]["version"] == 3
        old = c.post(f"/projects/{pid}/entities/revert?wait=true", json={"version": 1})
        assert old.status_code == 200 and old.json()["entities_version"] == 3 and "job_id" not in old.json()
        old = c.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "y"})
        assert old.status_code == 200 and old.json()["version"] == 4
