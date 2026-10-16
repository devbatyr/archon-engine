from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.config import Settings
from app.models import DiagramType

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


# ---------------------------------------------------------------- 4.5: events and callbacks
import httpx


def events(c: TestClient, pid: str, after: int = 0) -> dict:
    return c.get(f"/projects/{pid}/events", params={"after": after}).json()


def test_generation_events_in_order_with_job_id(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        evs = events(c, p["id"])["events"]
        assert [e["n"] for e in evs] == list(range(1, len(evs) + 1))
        assert {e["job_id"] for e in evs} == {p["job_id"]}
        kinds = [(e["type"], e["data"].get("stage") or e["data"].get("diagram")) for e in evs]
        stages = [k for k in kinds if k[0].startswith("stage_")]
        assert stages[0] == ("stage_started", "extract_system") and ("stage_done", "extract_system") in stages
        assert stages[-1] == ("stage_done", "render")
        ready = [e["data"]["diagram"] for e in evs if e["type"] == "diagram_ready"]
        assert sorted(ready) == sorted(t.value for t in DiagramType)
        assert evs[-1]["type"] == "job_done" and evs[-1]["data"]["status"] == "done"
        # ready events come between render started and job_done
        assert kinds.index(("stage_started", "render")) < kinds.index(("diagram_ready", ready[0])) < len(kinds) - 1


def test_events_after_returns_only_newer_and_last(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        allev = events(c, p["id"])
        mid = allev["events"][2]["n"]
        tail = events(c, p["id"], after=mid)
        assert [e["n"] for e in tail["events"]] == [e["n"] for e in allev["events"] if e["n"] > mid]
        assert tail["last"] == allev["last"]
        empty = events(c, p["id"], after=allev["last"])
        assert empty == {"events": [], "last": allev["last"]}


def test_events_are_owner_isolated(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c, "tg:1")
        wait_job(c, p["job_id"])
        assert c.get(f"/projects/{p['id']}/events", headers={"X-Archon-Owner": "tg:1"}).status_code == 200
        assert c.get(f"/projects/{p['id']}/events", headers={"X-Archon-Owner": "tg:2"}).status_code == 404


def test_failed_diagram_emits_diagram_failed(tmp_path, monkeypatch):
    import app.pipeline as pl

    monkeypatch.setattr(pl, "render_diagram", lambda dt, ent: (_ for _ in ()).throw(ValueError("no data")))
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        evs = events(c, p["id"])["events"]
        assert any(e["type"] == "diagram_failed" and "no data" in e["data"]["error"] for e in evs)


def test_refine_events_and_job_done_failed(tmp_path):
    llm = FakeLLM()
    with make(tmp_path, llm) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        last = events(c, p["id"])["last"]
        r = c.post(f"/projects/{p['id']}/entities/revert", json={"version": 99})
        wait_job(c, r.json()["job_id"])
        evs = events(c, p["id"], after=last)["events"]
        assert [e["type"] for e in evs] == ["job_done"] and evs[0]["data"]["status"] == "failed" and "99" in evs[0]["data"]["error"]
        llm.script = ['{"summary_of_changes": "x", "operations": [{"op": "update", "section": "summary", "payload": {"summary": "new text"}}]}']
        r = c.post(f"/projects/{p['id']}/refine", json={"instruction": "change summary"})
        wait_job(c, r.json()["job_id"])
        types = [(e["type"], e["data"].get("stage")) for e in events(c, p["id"], after=last)["events"]]
        assert ("stage_started", "patch") in types and ("stage_done", "patch") in types and types[-1][0] == "job_done"


class Receiver:
    def __init__(self, fail_first: int = 0, always_fail: bool = False) -> None:
        self.got: list[dict] = []
        self.calls = 0
        self.fail_first, self.always_fail = fail_first, always_fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.always_fail or self.calls <= self.fail_first:
            return httpx.Response(500)
        import json as _j

        self.got.append(_j.loads(request.content))
        return httpx.Response(200)


def make_cb(tmp_path, receiver: Receiver) -> TestClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(receiver))
    c = TestClient(create_app(Settings(data_dir=tmp_path, max_repair_attempts=2), FakeLLM(), FakeRenderer(tmp_path), http_client=http))
    c.app.state.events.delay = 0.01
    return c


def wait_for(cond, timeout: float = 5.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met")


def test_callback_receives_all_job_events_in_order(tmp_path):
    rec = Receiver()
    with make_cb(tmp_path, rec) as c:
        r = c.post("/projects", json={**BODY, "callback_url": "http://bot.local/hook"})
        p = r.json()
        wait_job(c, p["job_id"])
        wait_for(lambda: rec.got and rec.got[-1]["event"]["type"] == "job_done")
        polled = events(c, p["id"])["events"]
        assert [g["event"]["n"] for g in rec.got] == [e["n"] for e in polled]
        assert all(g["job_id"] == p["job_id"] and g["project_id"] == p["id"] for g in rec.got)


def test_callback_is_retried_then_succeeds(tmp_path):
    rec = Receiver(fail_first=2)
    with make_cb(tmp_path, rec) as c:
        p = c.post("/projects", json={**BODY, "callback_url": "http://bot.local/hook"}).json()
        wait_for(lambda: rec.got and rec.got[-1]["event"]["type"] == "job_done")
        assert rec.got[0]["event"]["n"] == 1  # the first event was not lost by the two failures
        assert rec.calls == len(rec.got) + 2


def test_dead_callback_does_not_affect_pipeline(tmp_path):
    rec = Receiver(always_fail=True)
    with make_cb(tmp_path, rec) as c:
        p = c.post("/projects", json={**BODY, "callback_url": "http://bot.local/hook"}).json()
        j = wait_job(c, p["job_id"])
        assert j["status"] == "done" and wait_done(c, p["id"])["status"] == "ready"
        wait_for(lambda: rec.calls >= 3)  # retried 3 times for the first event
        assert not rec.got
        assert events(c, p["id"])["events"][-1]["type"] == "job_done"


def test_callback_url_must_be_http(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        assert c.post("/projects", json={**BODY, "callback_url": "file:///etc/passwd"}).status_code == 422


# ---------------------------------------------------------------- 4.6: recovery after restart
def test_restart_requeues_queued_jobs_in_order_and_fails_running_ones(tmp_path):
    import asyncio as aio
    from datetime import timedelta

    from app.models import Job, JobKind, JobStatus, utcnow
    from app.pipeline import Engine
    from app.storage import ProjectStore

    store = ProjectStore(tmp_path)
    eng = Engine(Settings(data_dir=tmp_path), store, FakeLLM(), FakeRenderer(tmp_path))
    mk = lambda: aio.run(eng.create_project("Shop with gateway", "# R\ntext"))
    running_p, q1_p, q2_p = mk(), mk(), mk()
    t0 = utcnow()
    # a generation that was running when the service died ...
    aio.run(eng.begin_generation(running_p.id, None, False))
    store.save_job(Job(id="a" * 12, project_id=running_p.id, kind=JobKind.generate, status=JobStatus.running, created_at=t0, started_at=t0))
    # ... and two queued ones; the later-created file name sorts first to prove ordering is by created_at
    store.save_job(Job(id="b" * 12, project_id=q2_p.id, kind=JobKind.generate, created_at=t0 + timedelta(seconds=2)))
    store.save_job(Job(id="c" * 12, project_id=q1_p.id, kind=JobKind.generate, created_at=t0 + timedelta(seconds=1)))

    with make(tmp_path, FakeLLM()) as c:
        dead = c.get(f"/jobs/{'a' * 12}").json()
        assert dead["status"] == "failed" and "restart" in dead["error"]
        rp = c.get(f"/projects/{running_p.id}").json()
        assert rp["status"] == "failed" and "restart" in rp["error"]  # project settled by engine.recover
        assert events(c, running_p.id)["events"][-1]["type"] == "job_done"
        first, second = wait_job(c, "c" * 12), wait_job(c, "b" * 12)
        assert first["status"] == second["status"] == "done"
        assert first["finished_at"] <= second["started_at"]
        assert wait_done(c, q1_p.id)["status"] == "ready" and wait_done(c, q2_p.id)["status"] == "ready"
        assert c.get(f"/projects/{q1_p.id}").json()["error"] is None  # not reported as "interrupted"


# ---------------------------------------------------------------- review 4.3: reattach goes through the queue
def test_reattach_is_a_job_and_wait_true_keeps_old_body(tmp_path):
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        pid = p["id"]
        c.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "tweak"})  # detaches
        r = c.post(f"/projects/{pid}/diagrams/system_context/reattach")
        assert r.status_code == 202 and r.json()["kind"] == "reattach"
        j = wait_job(c, r.json()["job_id"])
        assert j["status"] == "done" and j["result"]["state"]["detached"] is False
        evs = events(c, pid)["events"]
        assert [e["job_id"] for e in evs if e["type"] == "diagram_ready"][-1] == r.json()["job_id"]
        old = c.post(f"/projects/{pid}/diagrams/system_context/reattach?wait=true")
        assert old.status_code == 200 and old.json()["status"] == "ok" and old.json()["state"]["detached"] is False


def test_reattach_llm_fallback_runs_inside_the_worker_not_beside_it(tmp_path, monkeypatch):
    import app.pipeline as pl
    from app.events import current_job

    llm = FakeLLM()
    seen: list[str | None] = []
    orig = llm.generate

    async def spy(system, prompt, schema=None):
        seen.append(current_job.get())
        return await orig(system, prompt, schema)

    with make(tmp_path, llm) as c:
        p = create(c)
        wait_job(c, p["job_id"])
        llm.generate = spy
        monkeypatch.setattr(pl, "render_diagram", lambda dt, ent: (_ for _ in ()).throw(RuntimeError("generator broke")))
        r = c.post(f"/projects/{p['id']}/diagrams/system_context/reattach")
        j = wait_job(c, r.json()["job_id"])
        assert j["status"] == "done"
        assert seen and set(seen) == {r.json()["job_id"]}  # every LLM call belongs to the queued job


def test_reattach_and_diagram_revert_are_409_while_the_project_has_an_active_job(tmp_path):
    llm = FakeLLM()
    gate = Gate(llm)
    with make(tmp_path, llm) as c:
        p = create(c)  # generation is queued/running behind the closed gate
        pid = p["id"]
        assert c.post(f"/projects/{pid}/diagrams/system_context/reattach").status_code == 409
        assert c.post(f"/projects/{pid}/diagrams/system_context/reattach?wait=true").status_code == 409
        assert c.post(f"/projects/{pid}/diagrams/system_context/revert", json={"version": 1}).status_code == 409
        gate.open.set()
        wait_job(c, p["job_id"])
        assert c.post(f"/projects/{pid}/diagrams/system_context/revert", json={"version": 1}).status_code == 200  # idle again


def test_generate_job_fails_when_no_diagram_could_be_produced(tmp_path, monkeypatch):
    import app.pipeline as pl

    monkeypatch.setattr(pl, "render_diagram", lambda dt, ent: (_ for _ in ()).throw(ValueError("no data")))
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        j = wait_job(c, p["job_id"])
        assert j["status"] == "failed" and "no diagram could be generated" in j["error"] and "no data" in j["error"]
        assert events(c, p["id"])["events"][-1]["data"]["status"] == "failed"


def test_generate_job_with_some_diagrams_is_done(tmp_path, monkeypatch):
    import app.pipeline as pl

    real = pl.render_diagram

    def only_context(dt, ent):
        if dt != DiagramType.system_context:
            raise ValueError("no data")
        return real(dt, ent)

    monkeypatch.setattr(pl, "render_diagram", only_context)
    with make(tmp_path, FakeLLM()) as c:
        p = create(c)
        j = wait_job(c, p["job_id"])
        assert j["status"] == "done" and j["result"]["project_status"] == "partial"
