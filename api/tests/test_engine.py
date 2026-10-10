from __future__ import annotations

import asyncio
import json

from app.models import DiagramType, Project, DiagramState, DiagramStatus, ProjectStatus, utcnow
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
    # 1 extraction + 5 diagrams, strictly sequential
    assert len(llm.calls) == 6 and llm.calls[0]["schema"] is not None


def test_container_and_context_headers_are_enforced(client):
    p = create_ready(client)
    ctx = client.get(f"/projects/{p['id']}/diagrams/system_context/mmd").text
    assert ctx.startswith("flowchart LR")
    assert "subgraph" in client.get(f"/projects/{p['id']}/diagrams/container_services/mmd").text


def test_render_error_triggers_repair_loop(client, llm):
    llm.script = ["flowchart LR\n  A --> B\n  B[BROKEN\n"]  # first diagram, first attempt only
    p = create_ready(client)
    st = p["diagrams"]["system_context"]
    assert st["status"] == "ready"
    assert st["versions"][0]["attempts"] == 2
    repair_calls = [c for c in llm.calls if "failed to render" in c["prompt"]]
    assert len(repair_calls) == 1 and "Parse error" in repair_calls[0]["prompt"]


def test_diagram_that_never_renders_fails_without_breaking_others(client, llm):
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
    r = client.post(f"/projects/{pid}/diagrams/system_context/refine", json={"instruction": "add notifier"})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert "Notifier" in client.get(f"/projects/{pid}/diagrams/system_context/mmd").text
    assert "Notifier" not in client.get(f"/projects/{pid}/diagrams/system_context/mmd?version=1").text
    hist = client.get(f"/projects/{pid}/diagrams/system_context/history").json()
    assert [h["version"] for h in hist] == [1, 2]
    assert hist[1]["kind"] == "refine" and hist[1]["instruction"] == "add notifier" and hist[1]["parent_version"] == 1
    # refine prompt must carry the current diagram and the instruction
    last = llm.calls[-1]["prompt"]
    assert "add notifier" in last and "CURRENT diagram" in last
    assert client.get(f"/projects/{pid}/diagrams/system_context/png?version=1").status_code == 200


def test_failed_refine_leaves_current_version_untouched(client, llm):
    p = create_ready(client)
    pid = p["id"]
    llm.script = ["flowchart LR\n  BROKEN --> A\n  A --> B\n"] * 3
    r = client.post(f"/projects/{pid}/diagrams/system_context/refine", json={"instruction": "break it"})
    assert r.status_code == 422 and r.json()["attempts"] == 3
    st = client.get(f"/projects/{pid}").json()["diagrams"]["system_context"]
    assert st["current_version"] == 1 and len(st["versions"]) == 1 and st["status"] == "ready"
    assert "BROKEN" in st["last_error"]


def test_revert_appends_new_version_copying_old_content(client, llm):
    p = create_ready(client)
    pid = p["id"]
    original = client.get(f"/projects/{pid}/diagrams/system_context/mmd").text
    llm.script = ['flowchart LR\n  A["a"] --> B["b"]\n  B --> C["c"]\n']
    client.post(f"/projects/{pid}/diagrams/system_context/refine", json={"instruction": "x"})
    r = client.post(f"/projects/{pid}/diagrams/system_context/revert", json={"version": 1})
    assert r.status_code == 200 and r.json()["version"] == 3
    assert client.get(f"/projects/{pid}/diagrams/system_context/mmd").text == original
    hist = client.get(f"/projects/{pid}/diagrams/system_context/history").json()
    assert [h["kind"] for h in hist] == ["generate", "refine", "revert"]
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


def test_long_research_is_clipped_with_warning(client, settings):
    big = "x" * (settings.max_research_chars * 2)
    r = client.post("/projects", json={"prompt": "p", "research_md": big})
    p = wait_done(client, r.json()["id"])
    assert any("shortened" in w for w in p["warnings"])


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
    assert len(metrics) == 6  # 1 extraction + 5 diagram generations
    assert metrics[0]["stage"] == "extraction"
    assert metrics[0]["diagram"] is None
    assert metrics[0]["attempt"] == 1
    assert "duration" in metrics[0] and "tokens" in metrics[0]

    diagram_metrics = metrics[1:]
    assert all(m["stage"] == "generation" for m in diagram_metrics)
    assert all(m["diagram"] is not None for m in diagram_metrics)
    assert all(m["attempt"] == 1 for m in diagram_metrics)

    # Test refine records refine stage metric
    llm.script = ['flowchart LR\n  U["User"] --> S["System"]\n  S --> P["Partner"]\n']
    client.post(f"/projects/{p['id']}/diagrams/system_context/refine", json={"instruction": "update"})
    updated = client.get(f"/projects/{p['id']}").json()
    assert len(updated["metrics"]) == 7
    assert updated["metrics"][-1]["stage"] == "refine"
    assert updated["metrics"][-1]["diagram"] == "system_context"

