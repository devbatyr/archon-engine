from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import CallMetric, DiagramType, Project, DiagramState, DiagramStatus, ProjectStatus, utcnow
from app.pipeline import Engine
from app.storage import ProjectStore

from .conftest import FakeLLM, FakeRenderer, create_ready, wait_done

TYPES = [t.value for t in DiagramType]


def test_full_generation_creates_five_versioned_diagrams(client, settings, llm):
    p = create_ready(client)
    assert p["status"] == "ready"
    assert p["entities_extracted"] is True
    for t in TYPES:
        st = p["diagrams"][t]
        assert st["status"] == "ready" and st["current_version"] == 1
        assert st["versions"][0]["kind"] == "generate"
        assert client.get(f"/projects/{p['id']}/diagrams/{t}/png").content.startswith(b"\x89PNG")
        assert client.get(f"/projects/{p['id']}/diagrams/{t}/mmd").text.strip()
    pdir = settings.data_dir / "projects" / p["id"]
    assert (pdir / "research.md").is_file() and (pdir / "entities.json").is_file()
    assert (pdir / "diagrams" / "data_model_erd" / "v0001.png").is_file()
    assert not list((pdir / "tmp").iterdir()), "render candidates must be cleaned up"
    # Phase 2 AC: deterministic generation of 5 diagrams without LLM calls.
    # 5 extraction stages (with schema), 0 LLM calls for diagram generation.
    assert len(llm.calls) == 5 and all(c["schema"] is not None for c in llm.calls)


def test_container_and_context_headers_are_enforced(client):
    p = create_ready(client)
    ctx = client.get(f"/projects/{p['id']}/diagrams/system_context/mmd").text
    assert ctx.startswith("flowchart LR")
    assert "subgraph" in client.get(f"/projects/{p['id']}/diagrams/container_services/mmd").text


def test_render_error_triggers_repair_loop(client, llm, monkeypatch):
    import app.pipeline as pipeline_mod
    orig_render = pipeline_mod.render_diagram
    def failing_render(dtype, entities):
        if dtype == DiagramType.system_context:
            raise RuntimeError("deterministic failure, fallback to LLM")
        return orig_render(dtype, entities)
    monkeypatch.setattr(pipeline_mod, "render_diagram", failing_render)

    llm.script = ["flowchart LR\n  A --> B\n  B[BROKEN\n"]  # first diagram, first attempt only
    p = create_ready(client)
    st = p["diagrams"]["system_context"]
    assert st["status"] == "ready"
    assert st["versions"][0]["attempts"] == 2
    assert st["versions"][0]["source"] == "llm_fallback"
    assert p["diagrams"]["container_services"]["versions"][0]["source"] == "deterministic"
    assert any("fell back to LLM" in w for w in p["warnings"])
    repair_calls = [c for c in llm.calls if "failed to render" in c["prompt"]]
    assert len(repair_calls) == 1 and "Parse error" in repair_calls[0]["prompt"]


def test_diagram_that_never_renders_fails_without_breaking_others(client, llm, monkeypatch):
    import app.pipeline as pipeline_mod
    orig_render = pipeline_mod.render_diagram
    def failing_render(dtype, entities):
        if dtype == DiagramType.system_context:
            raise RuntimeError("deterministic failure, fallback to LLM")
        return orig_render(dtype, entities)
    monkeypatch.setattr(pipeline_mod, "render_diagram", failing_render)

    llm.script = ["flowchart LR\n  BROKEN --> A\n  A --> B\n"] * 3  # 1 try + 2 repairs
    p = create_ready(client)
    assert p["status"] == "partial"
    bad = p["diagrams"]["system_context"]
    assert bad["status"] == "failed" and bad["current_version"] is None
    assert "BROKEN" in bad["last_error"] and bad["last_attempt_mmd"]
    assert p["diagrams"]["container_services"]["status"] == "ready"


def test_refine_creates_new_version_and_keeps_history(client, llm):
    p = create_ready(client)
    pid = p["id"]
    llm.script = ['flowchart LR\n  U["User"] -->|"HTTPS"| S["System"]\n  S -->|"gRPC"| N["Notifier"]\n']
    r = client.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "add notifier"})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert "Notifier" in client.get(f"/projects/{pid}/diagrams/system_context/mmd").text
    assert "Notifier" not in client.get(f"/projects/{pid}/diagrams/system_context/mmd?version=1").text
    hist = client.get(f"/projects/{pid}/diagrams/system_context/history").json()
    assert [h["version"] for h in hist] == [1, 2]
    assert hist[1]["kind"] == "manual" and hist[1]["instruction"] == "add notifier" and hist[1]["parent_version"] == 1
    # refine prompt must carry the current diagram and the instruction
    last = llm.calls[-1]["prompt"]
    assert "add notifier" in last and "CURRENT diagram" in last
    assert client.get(f"/projects/{pid}/diagrams/system_context/png?version=1").status_code == 200


def test_failed_refine_leaves_current_version_untouched(client, llm):
    p = create_ready(client)
    pid = p["id"]
    llm.script = ["flowchart LR\n  BROKEN --> A\n  A --> B\n"] * 3
    r = client.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "break it"})
    assert r.status_code == 422 and r.json()["attempts"] == 3
    st = client.get(f"/projects/{pid}").json()["diagrams"]["system_context"]
    assert st["current_version"] == 1 and len(st["versions"]) == 1 and st["status"] == "ready"
    assert "BROKEN" in st["last_error"]


def test_revert_appends_new_version_copying_old_content(client, llm):
    p = create_ready(client)
    pid = p["id"]
    original = client.get(f"/projects/{pid}/diagrams/system_context/mmd").text
    llm.script = ['flowchart LR\n  A["a"] --> B["b"]\n  B --> C["c"]\n']
    client.post(f"/projects/{pid}/diagrams/system_context/refine?wait=true", json={"instruction": "x"})
    r = client.post(f"/projects/{pid}/diagrams/system_context/revert", json={"version": 1})
    assert r.status_code == 200 and r.json()["version"] == 3
    assert client.get(f"/projects/{pid}/diagrams/system_context/mmd").text == original
    hist = client.get(f"/projects/{pid}/diagrams/system_context/history").json()
    assert [h["kind"] for h in hist] == ["generate", "manual", "revert"]
    assert client.post(f"/projects/{pid}/diagrams/system_context/revert", json={"version": 99}).status_code == 409


def test_api_validation_and_not_found(client):
    assert client.get("/projects/not-a-valid-id").status_code == 422
    assert client.get("/projects/" + "a" * 12).status_code == 404
    assert client.post("/projects", json={"prompt": "", "research_md": "x"}).status_code == 422
    p = create_ready(client)
    assert client.get(f"/projects/{p['id']}/diagrams/bogus").status_code == 422
    assert client.get(f"/projects/{p['id']}/diagrams/data_model_erd/png?version=9").status_code == 404
    assert client.post(f"/projects/{p['id']}/generate").status_code == 202  # idempotent re-run


def test_upload_endpoint(client):
    r = client.post("/projects/upload", data={"prompt": "p"}, files={"research": ("research.md", "# Doc".encode(), "text/markdown")})
    assert r.status_code == 202
    assert wait_done(client, r.json()["id"])["status"] == "ready"
    bad = client.post("/projects/upload", data={"prompt": "p"}, files={"research": ("r.md", b"\xff\xfe\x00", "text/markdown")})
    assert bad.status_code == 400


def test_delete_project(client, settings):
    p = create_ready(client)
    assert client.delete(f"/projects/{p['id']}").status_code == 204
    assert not (settings.data_dir / "projects" / p["id"]).exists()


def test_long_research_is_not_shortened(client, settings):
    big = "# Title\n" + ("x" * 500 + "\n\n") * (settings.max_research_chars // 400)
    r = client.post("/projects", json={"prompt": "p", "research_md": big})
    p = wait_done(client, r.json()["id"])
    assert not any("shortened" in w for w in p["warnings"])


def test_recovery_settles_interrupted_projects(settings):
    store = ProjectStore(settings.data_dir)
    now = utcnow()
    p = Project(
        id="abcdef123456", name="n", prompt="p", status=ProjectStatus.generating, created_at=now, updated_at=now,
        diagrams={t: DiagramState(type=t, status=DiagramStatus.running) for t in DiagramType},
    )
    store.create(p, "research")
    asyncio.run(Engine(settings, store, FakeLLM(), FakeRenderer(settings.data_dir)).recover())
    fixed = store.load("abcdef123456")
    assert fixed.status == ProjectStatus.failed
    assert all(s.status == DiagramStatus.failed for s in fixed.diagrams.values())
    assert "restart" in (fixed.error or "")


def test_llm_metrics_recorded_in_project(client, llm):
    p = create_ready(client)
    metrics = p.get("metrics", [])
    # Phase 2: 5 extraction stages (deterministic diagram generation makes 0 LLM calls)
    assert len(metrics) == 5
    extraction_stages = [m["stage"] for m in metrics[:5]]
    assert extraction_stages == [
        "extract_system",
        "extract_relations",
        "extract_data",
        "extract_scenarios",
        "extract_deployment",
    ]
    assert all(m["diagram"] is None for m in metrics[:5])
    assert all(m["attempt"] == 1 for m in metrics[:5])
    assert all("duration_s" in m and "wait_s" in m and m["ok"] is True for m in metrics[:5])

    # Test refine records refine stage metric
    llm.script = ['flowchart LR\n  U["User"] --> S["System"]\n  S --> P["Partner"]\n']
    client.post(f"/projects/{p['id']}/diagrams/system_context/refine?wait=true", json={"instruction": "update"})
    updated = client.get(f"/projects/{p['id']}").json()
    assert len(updated["metrics"]) == 6
    assert updated["metrics"][-1]["stage"] == "refine"
    assert updated["metrics"][-1]["diagram"] == "system_context"


def test_ollama_client_generate_cutoff_creates_failed_metric(settings):
    import httpx
    import pytest
    from app.llm import OllamaClient
    from app.errors import LLMError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "response": "truncated output...",
                "done_reason": "length",
                "prompt_eval_count": 250,
                "eval_count": 4096,
                "load_duration": 1_200_000_000,
            },
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    ollama = OllamaClient(settings, client=client)

    with pytest.raises(LLMError) as exc_info:
        asyncio.run(ollama.generate("system", "prompt"))

    metric = exc_info.value.metric
    assert metric is not None
    assert metric.ok is False
    assert "cut off" in (metric.error or "")
    assert metric.prompt_tokens == 250
    assert metric.completion_tokens == 4096
    assert metric.load_s == 1.2


def test_pipeline_records_metric_on_generation_failure(settings, tmp_path, monkeypatch):
    import httpx
    from app.llm import OllamaClient
    from app.pipeline import Engine
    import app.pipeline as pipeline_mod
    from app.storage import ProjectStore
    from .conftest import FakeRenderer, STAGE_MOCKS

    def failing_render(dtype, entities):
        raise RuntimeError("deterministic failure, fallback to LLM")
    monkeypatch.setattr(pipeline_mod, "render_diagram", failing_render)

    def handler(request: httpx.Request) -> httpx.Response:
        content_str = request.content.decode("utf-8", errors="ignore")
        if "format" in content_str:
            data = json.loads(content_str)
            props = data.get("format", {}).get("properties", {})
            for k in ["data_entities", "scenarios", "containers", "relations", "system_name"]:
                if k in props:
                    return httpx.Response(200, json={"response": STAGE_MOCKS[k], "done_reason": "stop"})
            return httpx.Response(200, json={"response": STAGE_MOCKS["system_name"], "done_reason": "stop"})
        return httpx.Response(
            200,
            json={
                "response": "incomplete...",
                "done_reason": "length",
                "prompt_eval_count": 100,
                "eval_count": 4096,
                "load_duration": 500_000_000,
            },
        )

    transport = httpx.MockTransport(handler)
    llm = OllamaClient(settings, client=httpx.AsyncClient(transport=transport, base_url="http://test"))
    store = ProjectStore(tmp_path)
    engine = Engine(settings, store, llm, FakeRenderer(tmp_path))

    store.create(Project(
        id="123456abcdef",
        name="Test",
        prompt="Build system",
        status=ProjectStatus.created,
        created_at=utcnow(),
        updated_at=utcnow(),
        diagrams={t: DiagramState(type=t) for t in DiagramType},
    ), "research text")

    asyncio.run(engine.run_generation("123456abcdef"))
    loaded = store.load("123456abcdef")
    failed_metrics = [m for m in loaded.metrics if not m.ok]
    assert len(failed_metrics) > 0
    assert failed_metrics[0].ok is False
    assert "cut off" in (failed_metrics[0].error or "")
    assert failed_metrics[0].completion_tokens == 4096


def test_project_loads_legacy_call_metrics_with_extra_fields():
    legacy_json = {
        "id": "123456abcdef",
        "name": "Legacy Project",
        "prompt": "Test prompt",
        "status": "ready",
        "created_at": "2026-10-10T12:00:00Z",
        "updated_at": "2026-10-10T12:00:00Z",
        "diagrams": {},
        "metrics": [
            {
                "stage": "extraction",
                "diagram": None,
                "attempt": 1,
                "duration": 2.5,
                "duration_s": 2.5,
                "prompt_tokens": 100,
                "completion_tokens": 200,
                "tokens": 300,
                "extra_field_from_future": 12345,
            }
        ],
    }
    project = Project.model_validate(legacy_json)
    assert len(project.metrics) == 1
    m = project.metrics[0]
    assert m.duration_s == 2.5
    assert m.prompt_tokens == 100
    assert m.completion_tokens == 200
    assert "tokens" not in CallMetric.model_fields
    assert "duration" not in CallMetric.model_fields


def test_ollama_client_generate_timeout_records_inference_duration(settings, monkeypatch):
    import httpx
    from app.errors import LLMError
    from app.llm import OllamaClient

    # 1. t_start = 100.0
    # 2. t_acquired = 100.001 (wait_s = 0.001)
    # 3. t_inf_start = 100.001
    # 4. ReadTimeout at 700.001 (duration_s = 600.0)
    times = iter([100.0, 100.001, 100.001, 700.001, 700.001, 700.001])
    monkeypatch.setattr(time, "perf_counter", lambda: next(times, 700.001))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out reading response")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    ollama = OllamaClient(settings, client=client)

    with pytest.raises(LLMError) as exc_info:
        asyncio.run(ollama.generate("system", "prompt"))

    metric = exc_info.value.metric
    assert metric is not None
    assert metric.ok is False
    assert metric.duration_s == 600.0
    assert metric.wait_s <= 0.01
    assert "timed out" in (metric.error or "").lower()


def test_entities_loads_legacy_json_and_supports_expanded_kinds(settings):
    from pathlib import Path
    from app.models import Component, Container, Entities

    # Test loading actual legacy project entities.json
    legacy_path = settings.data_dir / "projects" / "5c0f4aff6ff0" / "entities.json"
    if legacy_path.exists():
        entities = Entities.model_validate_json(legacy_path.read_text(encoding="utf-8"))
        assert len(entities.components) > 0
        for r in entities.relations:
            assert hasattr(r, "interaction")
            assert r.interaction == ""
        for c in entities.deployment.containers:
            assert hasattr(c, "component")

    # Test new kinds
    c_front = Component(name="Web SPA", kind="frontend")
    c_broker = Component(name="Kafka", kind="broker")
    assert c_front.kind == "frontend"
    assert c_broker.kind == "broker"

    # Test container.component
    cnt = Container(name="web", component="Web SPA", volumes=["pg_data:/var/lib/postgresql/data"])
    assert cnt.component == "Web SPA"
    assert cnt.volumes == ["pg_data:/var/lib/postgresql/data"]






# ---------------------------------------------------------------- phase 4.1: project owner
def _mk(client, owner: str | None) -> str:
    h = {"X-Archon-Owner": owner} if owner else {}
    r = client.post("/projects", json={"prompt": "Shop with gateway", "research_md": "# Research\nSome text"}, headers=h)
    assert r.status_code == 202
    wait_done(client, r.json()["id"])
    return r.json()["id"]


def test_owner_is_stored_and_other_owners_get_404(client):
    pid = _mk(client, "tg:1")
    assert client.get(f"/projects/{pid}", headers={"X-Archon-Owner": "tg:1"}).json()["owner"] == "tg:1"
    other = {"X-Archon-Owner": "tg:2"}
    for method, url, kw in [
        ("get", f"/projects/{pid}", {}),
        ("get", f"/projects/{pid}/entities", {}),
        ("get", f"/projects/{pid}/entities/history", {}),
        ("get", f"/projects/{pid}/diagrams/system_context", {}),
        ("get", f"/projects/{pid}/diagrams/system_context/history", {}),
        ("get", f"/projects/{pid}/diagrams/system_context/mmd", {}),
        ("get", f"/projects/{pid}/diagrams/system_context/png", {}),
        ("post", f"/projects/{pid}/generate", {"json": {}}),
        ("post", f"/projects/{pid}/refine?wait=true", {"json": {"instruction": "x"}}),
        ("post", f"/projects/{pid}/entities/revert?wait=true", {"json": {"version": 1}}),
        ("post", f"/projects/{pid}/diagrams/system_context/refine?wait=true", {"json": {"instruction": "x"}}),
        ("post", f"/projects/{pid}/diagrams/system_context/revert", {"json": {"version": 1}}),
        ("post", f"/projects/{pid}/diagrams/system_context/reattach", {}),
        ("delete", f"/projects/{pid}", {}),
    ]:
        assert getattr(client, method)(url, headers=other, **kw).status_code == 404, (method, url)
    assert client.get(f"/projects/{pid}", headers={"X-Archon-Owner": "tg:1"}).status_code == 200  # still there


def test_list_is_filtered_by_owner_and_admin_sees_all(client):
    a, b, adm = _mk(client, "tg:1"), _mk(client, "tg:2"), _mk(client, None)
    ids = lambda h: {p["id"] for p in client.get("/projects", headers=h).json()}
    assert ids({"X-Archon-Owner": "tg:1"}) == {a}
    assert ids({"X-Archon-Owner": "tg:2"}) == {b}
    assert {a, b, adm} <= ids({})
    assert client.get(f"/projects/{a}").json()["owner"] == "tg:1"  # admin (no header) can open any project
    assert client.get(f"/projects/{adm}", headers={"X-Archon-Owner": "tg:1"}).status_code == 404  # ownerless = admin only


def test_owner_header_is_validated_and_legacy_project_has_no_owner(client):
    assert client.get("/projects", headers={"X-Archon-Owner": "bad owner!"}).status_code == 422
    from app.models import Project

    d = client.get(f"/projects/{_mk(client, None)}").json()
    d.pop("owner")  # a project.json written before phase 4 has no such field
    assert Project.model_validate(d).owner is None


# ---------------------------------------------------------------- phase 4.2: API token
@pytest.fixture
def secured(tmp_path, llm):
    from app.config import Settings

    app = create_app(Settings(data_dir=tmp_path, max_repair_attempts=2, api_token="s3cret"), llm, FakeRenderer(tmp_path))
    with TestClient(app) as c:
        yield c


def test_token_required_everywhere_except_health(secured):
    assert secured.get("/health").status_code == 200
    for method, url in [("get", "/projects"), ("post", "/projects"), ("get", "/projects/abcdefabcdef"),
                        ("get", "/docs"), ("get", "/openapi.json"), ("get", "/projects/abcdefabcdef/events")]:
        r = getattr(secured, method)(url)
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer", url
    for bad in ["Bearer wrong", "Basic s3cret", "s3cret", "Bearer "]:
        assert secured.get("/projects", headers={"Authorization": bad}).status_code == 401, bad
    assert secured.get("/projects", headers={"Authorization": "Bearer s3cret"}).json() == []


def test_without_configured_token_auth_is_off(client):
    assert client.get("/projects").status_code == 200


def test_cli_sends_token_and_owner_headers(monkeypatch):
    from app import cli

    monkeypatch.setenv("ARCHON_API_TOKEN", "t0k")
    monkeypatch.setenv("ARCHON_OWNER", "tg:7")
    with cli.client() as c:
        assert c.headers["authorization"] == "Bearer t0k" and c.headers["x-archon-owner"] == "tg:7"


# ---------------------------------------------------------------- phase 4.7: SVG
def test_svg_is_rendered_once_per_version_and_cached(client):
    p = create_ready(client)
    pid, calls = p["id"], client.app.state.engine.renderer.calls
    r = client.get(f"/projects/{pid}/diagrams/system_context/svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and r.text.startswith("<svg")
    assert client.app.state.engine.renderer.calls == calls + 1
    assert client.get(f"/projects/{pid}/diagrams/system_context/svg?version=1").text == r.text
    assert client.app.state.engine.renderer.calls == calls + 1  # served from the cache
    assert client.get(f"/projects/{pid}/diagrams/system_context/svg?version=9").status_code == 404
    assert not list((client.app.state.engine.store.project_dir(pid) / "tmp").glob("*"))


def test_svg_of_foreign_project_is_404_and_renderer_failure_is_502(client, monkeypatch):
    pid = _mk(client, "tg:1")
    assert client.get(f"/projects/{pid}/diagrams/system_context/svg", headers={"X-Archon-Owner": "tg:2"}).status_code == 404
    from app.renderer_client import RenderResult

    async def broken(*a, **k):
        return RenderResult(False, "boom")

    monkeypatch.setattr(client.app.state.engine.renderer, "render", broken)
    r = client.get(f"/projects/{pid}/diagrams/system_context/svg")
    assert r.status_code == 502 and "boom" in r.json()["detail"]
