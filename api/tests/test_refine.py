from __future__ import annotations

import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.models import (
    Actor,
    Component,
    Container,
    DataEntity,
    DataField,
    DataRelation,
    Deployment,
    DiagramType,
    Entities,
    EntitiesPatch,
    ExternalSystem,
    PatchOperation,
    Relation,
    Scenario,
    Step,
    VersionKind,
)
from app.patch import PatchError, apply_entities_patch, cascade_rename_actor, cascade_rename_component, cascade_rename_external_system, cascade_rename_table, get_affected_diagrams
from tests.conftest import create_ready, wait_done


def test_cascading_rename_component_unit():
    entities = Entities(
        system_name="System",
        components=[
            Component(name="RabbitMQ", kind="broker", tech="RabbitMQ 3.12"),
            Component(name="Order Service", kind="service", tech="Python"),
        ],
        relations=[
            Relation(source="Order Service", target="RabbitMQ", protocol="AMQP", interaction="calls"),
        ],
        scenarios=[
            Scenario(name="Order", steps=[
                Step(sender="Order Service", receiver="RabbitMQ", message="msg", kind="async"),
            ]),
        ],
        deployment=Deployment(
            containers=[
                Container(name="rabbitmq", component="RabbitMQ", image="rabbitmq:3"),
            ]
        ),
    )
    cascade_rename_component(entities, "RabbitMQ", "Apache Kafka")
    assert entities.relations[0].target == "Apache Kafka"
    assert entities.scenarios[0].steps[0].receiver == "Apache Kafka"
    assert entities.deployment.containers[0].component == "Apache Kafka"
    assert entities.deployment.containers[0].name == "apache-kafka"


def test_cascading_rename_actor_and_external_system():
    entities = Entities(
        system_name="System",
        actors=[Actor(name="Old User")],
        external_systems=[ExternalSystem(name="Old Bank")],
        relations=[
            Relation(source="Old User", target="Old Bank", protocol="HTTPS", interaction="calls"),
        ],
        scenarios=[
            Scenario(name="Pay", steps=[
                Step(sender="Old User", receiver="Old Bank", message="Pay", kind="sync"),
            ]),
        ],
    )
    cascade_rename_actor(entities, "Old User", "New User")
    cascade_rename_external_system(entities, "Old Bank", "New Bank")
    assert entities.relations[0].source == "New User"
    assert entities.relations[0].target == "New Bank"
    assert entities.scenarios[0].steps[0].sender == "New User"
    assert entities.scenarios[0].steps[0].receiver == "New Bank"


def test_cascading_rename_table():
    entities = Entities(
        system_name="System",
        data_entities=[
            DataEntity(name="orders", fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="user_id", type="uuid", key="FK", references="old_users"),
            ]),
            DataEntity(name="old_users", fields=[
                DataField(name="id", type="uuid", key="PK"),
            ]),
        ],
        data_relations=[
            DataRelation(source="orders", target="old_users", cardinality="N:1", label="belongs to"),
        ],
    )
    cascade_rename_table(entities, "old_users", "users")
    assert entities.data_relations[0].target == "users"
    assert entities.data_entities[0].fields[1].references == "users"


def test_affected_diagrams_mapping():
    assert DiagramType.container_services in get_affected_diagrams({"components"})
    assert DiagramType.data_flow_sequence in get_affected_diagrams({"components"})
    assert DiagramType.deployment_runtime in get_affected_diagrams({"components"})
    assert DiagramType.system_context in get_affected_diagrams({"relations"})
    assert DiagramType.data_model_erd in get_affected_diagrams({"data_entities"})
    assert DiagramType.data_model_erd in get_affected_diagrams({"data_relations"})
    assert DiagramType.deployment_runtime in get_affected_diagrams({"containers", "hosts", "networks", "volumes"})


def test_refine_project_replace_rabbitmq_with_kafka(client: TestClient, llm):
    p = create_ready(client)
    pid = p["id"]

    # Initial entities check
    r_ent = client.get(f"/projects/{pid}/entities")
    assert r_ent.status_code == 200
    ent = r_ent.json()
    assert r_ent.json()["components"][0]["name"] == "API Gateway"

    # Script FakeLLM to return a patch replacing API Gateway with Kong Gateway
    patch = EntitiesPatch(
        summary_of_changes="Replace API Gateway with Kong Gateway",
        operations=[
            PatchOperation(
                op="rename",
                section="components",
                target="API Gateway",
                new_name="Kong Gateway",
                payload={"tech": "Kong 3.6", "kind": "gateway"},
            )
        ]
    )
    llm.script = [patch.model_dump_json()]

    r_ref = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Замени API Gateway на Kong Gateway"})
    assert r_ref.status_code == 200
    ref_data = r_ref.json()
    assert ref_data["entities_version"] == 2
    assert "container_services" in ref_data["affected_diagrams"]

    # Check updated entities
    r_ent2 = client.get(f"/projects/{pid}/entities")
    assert r_ent2.status_code == 200
    ent2 = r_ent2.json()
    comp_names = [c["name"] for c in ent2["components"]]
    assert "Kong Gateway" in comp_names
    assert "API Gateway" not in comp_names

    # Check relations cascaded
    rel_sources = [r["source"] for r in ent2["relations"]]
    rel_targets = [r["target"] for r in ent2["relations"]]
    assert "Kong Gateway" in rel_sources or "Kong Gateway" in rel_targets
    assert "API Gateway" not in rel_sources and "API Gateway" not in rel_targets

    # Check version history
    r_hist = client.get(f"/projects/{pid}/entities/history")
    assert r_hist.status_code == 200
    hist = r_hist.json()
    assert len(hist) == 2
    assert hist[0]["version"] == 1
    assert hist[1]["version"] == 2
    assert hist[1]["instruction"] == "Замени API Gateway на Kong Gateway"


def test_invalid_patch_does_not_modify_current_entities_version(client: TestClient, llm):
    p = create_ready(client)
    pid = p["id"]

    # Script FakeLLM to return malformed output across all attempts
    llm.script = ["NOT_A_JSON", "STILL_NOT_JSON", "TOTALLY_BROKEN"]

    r_ref = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Сломай проект"})
    assert r_ref.status_code in (500, 422, 502)

    # Entities version should remain 1
    r_ent = client.get(f"/projects/{pid}/entities")
    assert r_ent.status_code == 200
    proj = client.get(f"/projects/{pid}").json()
    assert proj["entities_version"] == 1


def test_detached_diagram_not_overwritten_by_project_refine(client: TestClient, llm):
    p = create_ready(client)
    pid = p["id"]

    # 1. Manually refine container_services
    r_diag_ref = client.post(
        f"/projects/{pid}/diagrams/container_services/refine?wait=true",
        json={"instruction": "Make gateway blue"}
    )
    assert r_diag_ref.status_code == 200
    diag_v = r_diag_ref.json()["version"]
    assert diag_v == 2
    assert r_diag_ref.json()["record"]["kind"] == "manual"

    # Verify diagram is marked detached
    proj = client.get(f"/projects/{pid}").json()
    assert proj["diagrams"]["container_services"]["detached"] is True

    # 2. Refine project affecting components (which would normally touch container_services)
    patch = EntitiesPatch(
        summary_of_changes="Update PostgreSQL",
        operations=[
            PatchOperation(
                op="update",
                section="components",
                target="PostgreSQL",
                payload={"tech": "PostgreSQL 16.2"},
            )
        ]
    )
    llm.script = [patch.model_dump_json()]

    r_ref = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Обнови версию Postgres"})
    assert r_ref.status_code == 200
    ref_data = r_ref.json()
    assert "container_services" in ref_data["affected_diagrams"]
    assert "container_services" not in ref_data["rendered_diagrams"]

    # Verify container_services version did NOT change
    proj2 = client.get(f"/projects/{pid}").json()
    assert proj2["diagrams"]["container_services"]["current_version"] == 2
    assert proj2["diagrams"]["container_services"]["detached"] is True


def test_reattach_diagram_rerenders_and_clears_detached(client: TestClient, llm):
    p = create_ready(client)
    pid = p["id"]

    # Detach diagram
    client.post(f"/projects/{pid}/diagrams/container_services/refine?wait=true", json={"instruction": "manual tweak"})
    proj = client.get(f"/projects/{pid}").json()
    assert proj["diagrams"]["container_services"]["detached"] is True

    # Reattach diagram
    r_reattach = client.post(f"/projects/{pid}/diagrams/container_services/reattach?wait=true")
    assert r_reattach.status_code == 200
    assert r_reattach.json()["state"]["detached"] is False
    assert r_reattach.json()["state"]["current_version"] == 3

    # Check project state
    proj2 = client.get(f"/projects/{pid}").json()
    assert proj2["diagrams"]["container_services"]["detached"] is False


def test_entities_revert_restores_previous_version_and_rerenders(client: TestClient, llm):
    p = create_ready(client)
    pid = p["id"]

    # Perform a refine
    patch = EntitiesPatch(
        summary_of_changes="Add Redis",
        operations=[
            PatchOperation(
                op="add",
                section="components",
                target="Redis",
                payload={"name": "Redis", "kind": "cache", "tech": "Redis 7"},
            )
        ]
    )
    llm.script = [patch.model_dump_json()]
    r_ref = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Добавь Redis"})
    assert r_ref.status_code == 200
    assert r_ref.json()["entities_version"] == 2

    # Check version 2 has Redis
    ent_v2 = client.get(f"/projects/{pid}/entities?version=2").json()
    assert any(c["name"] == "Redis" for c in ent_v2["components"])

    # Revert to version 1
    r_rev = client.post(f"/projects/{pid}/entities/revert?wait=true", json={"version": 1})
    assert r_rev.status_code == 200
    assert r_rev.json()["entities_version"] == 3
    assert r_rev.json()["reverted_to"] == 1

    # Check current entities (version 3) does NOT have Redis
    ent_cur = client.get(f"/projects/{pid}/entities").json()
    assert not any(c["name"] == "Redis" for c in ent_cur["components"])

    # Query version 1 explicitly
    ent_v1 = client.get(f"/projects/{pid}/entities?version=1").json()
    assert not any(c["name"] == "Redis" for c in ent_v1["components"])

    # History has 3 versions
    hist = client.get(f"/projects/{pid}/entities/history").json()
    assert len(hist) == 3


# ---------------------------------------------------------------- 3b.1: rename applies payload
def _broker_entities() -> Entities:
    return Entities(
        system_name="Лавка",
        components=[
            Component(name="RabbitMQ", kind="broker", tech="RabbitMQ 3.12", description="Брокер"),
            Component(name="Order Service", kind="service", tech="Python"),
        ],
        relations=[Relation(source="Order Service", target="RabbitMQ", protocol="AMQP", interaction="publishes")],
        deployment=Deployment(
            networks=["backend-net"],
            containers=[
                Container(name="rabbitmq", component="RabbitMQ", image="rabbitmq:3.12", networks=["backend-net"],
                          env_vars=["RABBITMQ_URL", "LOG_LEVEL"]),
                Container(name="order-service", component="Order Service", image="shop/order:1", networks=["backend-net"]),
            ],
        ),
    )


def _rename_kafka(**extra) -> PatchOperation:
    return PatchOperation(
        op="rename", section="components", target="RabbitMQ", new_name="Kafka",
        payload={"tech": "Kafka 3.7", "kind": "broker", "description": "Шина событий", **extra},
    )


def test_rename_component_applies_tech_kind_description():
    ent, _ = apply_entities_patch(
        _broker_entities(),
        EntitiesPatch(operations=[
            _rename_kafka(),
            PatchOperation(op="update", section="containers", target="kafka",
                           payload={"image": "apache/kafka:3.7", "env_vars": ["KAFKA_BROKERS"]}),
        ]),
    )
    kafka = next(c for c in ent.components if c.name == "Kafka")
    assert (kafka.tech, kafka.kind, kafka.description) == ("Kafka 3.7", "broker", "Шина событий")
    assert not any("RabbitMQ" in c.name or "RabbitMQ" in c.tech for c in ent.components)


def test_rename_with_stale_container_image_and_env_is_patch_error():
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(_broker_entities(), EntitiesPatch(operations=[_rename_kafka()]))
    msg = str(ei.value)
    assert "container 'kafka'" in msg and "rabbitmq" in msg and "containers" in msg


def test_rename_with_fixed_container_in_same_patch_passes():
    ent, _ = apply_entities_patch(
        _broker_entities(),
        EntitiesPatch(operations=[
            _rename_kafka(),
            PatchOperation(op="update", section="containers", target="kafka",
                           payload={"image": "apache/kafka:3.7", "env_vars": ["KAFKA_BROKERS"]}),
        ]),
    )
    cnt = next(c for c in ent.deployment.containers if c.component == "Kafka")
    assert cnt.image == "apache/kafka:3.7" and cnt.env_vars == ["KAFKA_BROKERS"]


def test_rename_without_tech_change_does_not_check_containers():
    # translating a name must not demand image changes: the image of own services keeps its technical name
    ent, _ = apply_entities_patch(
        _broker_entities(),
        EntitiesPatch(operations=[PatchOperation(op="rename", section="components", target="Order Service", new_name="Сервис заказов")]),
    )
    assert next(c for c in ent.deployment.containers if c.component == "Сервис заказов").image == "shop/order:1"


# ---------------------------------------------------------------- 3b.2: operations without a target are errors
def _shop() -> Entities:
    return Entities(
        system_name="Shop",
        actors=[Actor(name="Customer")],
        external_systems=[ExternalSystem(name="Stripe")],
        components=[
            Component(name="API Gateway", kind="gateway"),
            Component(name="Order Service", kind="service"),
            Component(name="PostgreSQL", kind="database"),
        ],
        relations=[
            Relation(source="Customer", target="API Gateway", protocol="HTTPS"),
            Relation(source="API Gateway", target="Order Service", protocol="HTTP"),
            Relation(source="Order Service", target="PostgreSQL", protocol="SQL"),
        ],
        data_entities=[DataEntity(name="orders"), DataEntity(name="users")],
        data_relations=[DataRelation(source="users", target="orders")],
        scenarios=[Scenario(name="Checkout", steps=[Step(sender="Customer", receiver="API Gateway", message="POST")])],
        deployment=Deployment(
            hosts=["host"], networks=["net"], volumes=["pgdata"],
            containers=[Container(name="gateway", component="API Gateway", image="nginx", networks=["net"])],
        ),
    )


def _patch(*ops: PatchOperation) -> EntitiesPatch:
    return EntitiesPatch(operations=list(ops))


@pytest.mark.parametrize("op,section", [
    ("update", "components"), ("remove", "components"), ("rename", "components"),
    ("update", "actors"), ("remove", "actors"), ("rename", "actors"),
    ("update", "external_systems"), ("remove", "external_systems"), ("rename", "external_systems"),
    ("update", "data_entities"), ("remove", "data_entities"), ("rename", "data_entities"),
    ("update", "scenarios"), ("remove", "scenarios"), ("rename", "scenarios"),
    ("update", "containers"), ("remove", "containers"), ("rename", "containers"),
    ("remove", "networks"), ("remove", "volumes"), ("remove", "hosts"),
    ("remove", "relations"), ("update", "relations"), ("remove", "data_relations"), ("update", "data_relations"),
])
def test_missing_target_is_patch_error(op: str, section: str):
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(_shop(), _patch(PatchOperation(op=op, section=section, target="Ghost", new_name="X")))
    assert "Ghost" in str(ei.value)


def test_relation_target_in_wrong_format_is_patch_error():
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(_shop(), _patch(PatchOperation(op="remove", section="relations", target="API Gateway to Order Service")))
    assert "Source -> Target" in str(ei.value)


@pytest.mark.parametrize("op,section", [
    ("rename", "relations"), ("update", "hosts"), ("rename", "networks"), ("remove", "system_name"),
    ("rename", "data_relations"), ("remove", "summary"),
])
def test_unsupported_op_section_pair_is_patch_error(op: str, section: str):
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(_shop(), _patch(PatchOperation(op=op, section=section, target="net")))
    assert "not supported" in str(ei.value)


def test_old_names_resolve_inside_one_patch_after_rename():
    ent, touched = apply_entities_patch(_shop(), _patch(
        PatchOperation(op="rename", section="components", target="API Gateway", new_name="Kong Gateway"),
        PatchOperation(op="remove", section="relations", target="API Gateway -> Order Service"),
        PatchOperation(op="update", section="components", target="API Gateway", payload={"tech": "Kong 3.6"}),
        PatchOperation(op="add", section="relations", payload={"source": "API Gateway", "target": "PostgreSQL", "protocol": "SQL"}),
        PatchOperation(op="update", section="containers", target="API Gateway", payload={"image": "kong:3.6"}),
    ))
    pairs = {(r.source, r.target) for r in ent.relations}
    assert ("Kong Gateway", "Order Service") not in pairs and ("Kong Gateway", "PostgreSQL") in pairs
    assert next(c for c in ent.components if c.name == "Kong Gateway").tech == "Kong 3.6"
    assert ent.deployment.containers[0].image == "kong:3.6"


def test_old_table_name_resolves_inside_one_patch():
    ent, _ = apply_entities_patch(_shop(), _patch(
        PatchOperation(op="rename", section="data_entities", target="users", new_name="customers"),
        PatchOperation(op="remove", section="data_relations", target="users -> orders"),
    ))
    assert ent.data_relations == []


def test_rename_to_existing_name_is_patch_error():
    with pytest.raises(PatchError):
        apply_entities_patch(_shop(), _patch(PatchOperation(op="rename", section="components", target="PostgreSQL", new_name="Order Service")))


def test_noop_patch_creates_no_entities_version(client: TestClient, llm):
    pid = create_ready(client)["id"]
    llm.script = [EntitiesPatch(summary_of_changes="nothing to do", operations=[]).model_dump_json()]
    r = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "ничего не меняй"})
    assert r.status_code == 200
    body = r.json()
    assert body["changed"] is False and body["record"] is None and body["entities_version"] == 1
    assert body["rendered_diagrams"] == []
    proj = client.get(f"/projects/{pid}").json()
    assert proj["entities_version"] == 1 and len(proj["entities_versions"]) == 1
    assert proj["diagrams"]["container_services"]["current_version"] == 1


def test_patch_with_missing_target_goes_through_repair_loop(client: TestClient, llm):
    pid = create_ready(client)["id"]
    bad = _patch(PatchOperation(op="remove", section="relations", target="Ghost to Nobody")).model_dump_json()
    good = _patch(PatchOperation(op="remove", section="relations", target="API Gateway -> Order Service")).model_dump_json()
    llm.script = [bad, good]
    r = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "убери связь шлюза с заказами"})
    assert r.status_code == 200 and r.json()["entities_version"] == 2
    assert "PREVIOUS ATTEMPT FAILED" in llm.calls[-1]["prompt"] and "not found" in llm.calls[-1]["prompt"]
    pairs = {(x["source"], x["target"]) for x in client.get(f"/projects/{pid}/entities").json()["relations"]}
    assert ("API Gateway", "Order Service") not in pairs


# ---------------------------------------------------------------- 3b.3: technical names stay ASCII
def test_cascade_rename_to_cyrillic_keeps_container_name():
    ent = _shop()
    ent.components[1].name = "Order Service"
    ent.deployment.containers.append(Container(name="order-service", component="Order Service", image="shop/order:1", networks=["net"]))
    ent, _ = apply_entities_patch(ent, _patch(PatchOperation(op="rename", section="components", target="Order Service", new_name="Сервис заказов")))
    cnt = next(c for c in ent.deployment.containers if c.component == "Сервис заказов")
    assert cnt.name == "order-service" and cnt.image == "shop/order:1"


def test_cascade_rename_to_ascii_still_renames_container():
    base = _shop()
    base.deployment.containers[0].name = "api-gateway"
    ent, _ = apply_entities_patch(base, _patch(PatchOperation(op="rename", section="components", target="API Gateway", new_name="Kong Gateway")))
    assert ent.deployment.containers[0].name == "kong-gateway"


@pytest.mark.parametrize("op", [
    PatchOperation(op="add", section="containers", payload={"name": "кэш", "component": "PostgreSQL"}),
    PatchOperation(op="update", section="containers", target="gateway", payload={"image": "энджинкс"}),
    PatchOperation(op="update", section="containers", target="gateway", new_name="шлюз"),
    PatchOperation(op="add", section="networks", target="сеть-бд"),
    PatchOperation(op="add", section="volumes", payload={"name": "данные"}),
    PatchOperation(op="update", section="containers", target="gateway", payload={"networks": ["сеть"]}),
])
def test_cyrillic_technical_names_are_patch_error(op: PatchOperation):
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(_shop(), _patch(op))
    assert "ASCII" in str(ei.value)


# ---------------------------------------------------------------- 3b.4: reextract appends a version
def _wait_versions(client: TestClient, pid: str, n: int, timeout: float = 10.0) -> dict:
    import time
    end = time.time() + timeout
    while time.time() < end:
        p = client.get(f"/projects/{pid}").json()
        if len(p["entities_versions"]) >= n and p["status"] in ("ready", "partial", "failed"):
            return p
        time.sleep(0.05)
    raise AssertionError("reextract did not finish")


def test_reextract_creates_next_entities_version_and_keeps_history(client: TestClient, llm, settings):
    pid = create_ready(client)["id"]
    llm.script = [_patch(PatchOperation(op="add", section="components", payload={"name": "Redis", "kind": "cache"})).model_dump_json()]
    assert client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Добавь Redis"}).json()["entities_version"] == 2
    edir = settings.data_dir / "projects" / pid / "entities"
    v1, v2 = (edir / "v0001.json").read_bytes(), (edir / "v0002.json").read_bytes()

    assert client.post(f"/projects/{pid}/generate", json={"reextract": True}).status_code == 202
    proj = _wait_versions(client, pid, 3)

    assert proj["entities_version"] == 3
    assert [r["version"] for r in proj["entities_versions"]] == [1, 2, 3]
    assert proj["entities_versions"][2]["parent_version"] == 2
    assert (edir / "v0001.json").read_bytes() == v1 and (edir / "v0002.json").read_bytes() == v2
    assert (edir / "v0003.json").is_file()
    assert proj["diagrams"]["container_services"]["versions"][-1]["entities_version"] == 3
    # the next refine goes to v4 and does not touch v0002/v0003
    v3 = (edir / "v0003.json").read_bytes()
    llm.script = [_patch(PatchOperation(op="add", section="components", payload={"name": "MinIO", "kind": "object_storage"})).model_dump_json()]
    assert client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Добавь MinIO"}).json()["entities_version"] == 4
    assert (edir / "v0002.json").read_bytes() == v2 and (edir / "v0003.json").read_bytes() == v3


def test_reextract_of_legacy_project_without_version_files_keeps_v1(client: TestClient, settings):
    pid = create_ready(client)["id"]
    pdir = settings.data_dir / "projects" / pid
    (pdir / "entities" / "v0001.json").unlink()  # legacy layout: only entities.json
    legacy = (pdir / "entities.json").read_bytes()
    client.post(f"/projects/{pid}/generate", json={"reextract": True})
    proj = _wait_versions(client, pid, 2)
    assert proj["entities_version"] == 2
    assert (pdir / "entities" / "v0001.json").read_bytes() == legacy


# ---------------------------------------------------------------- 3b.5: project-wide lock for refine/revert
def test_parallel_refines_are_serialized_no_duplicate_version(tmp_path):
    import asyncio
    from app.config import Settings
    from app.errors import DiagramBusy
    from app.llm import LLMResult
    from app.pipeline import Engine
    from app.storage import ProjectStore
    from tests.conftest import FakeLLM, FakeRenderer

    class SlowLLM(FakeLLM):
        async def generate(self, system, prompt, schema=None):
            if schema is not None and "operations" in schema.get("properties", {}):
                await asyncio.sleep(0.3)  # long enough for the second refine to start inside the LLM call
            return await super().generate(system, prompt, schema)

    def add(name: str) -> str:
        return _patch(PatchOperation(op="add", section="components", payload={"name": name, "kind": "cache"})).model_dump_json()

    async def main():
        llm = SlowLLM()
        store = ProjectStore(tmp_path)
        engine = Engine(Settings(data_dir=tmp_path, max_repair_attempts=2), store, llm, FakeRenderer(tmp_path))
        pid = (await engine.create_project("Shop", "# Research\ntext")).id
        await engine.run_generation(pid)
        llm.script = [add("Redis"), add("Memcached")]
        res = await asyncio.gather(engine.refine_project(pid, "a"), engine.refine_project(pid, "b"), return_exceptions=True)
        ok = [r for r in res if isinstance(r, dict)]
        busy = [r for r in res if isinstance(r, DiagramBusy)]
        assert len(ok) == 1 and len(busy) == 1, res
        assert not engine.is_busy(pid)
        proj = store.load(pid)
        assert proj.entities_version == 2 and [r.version for r in proj.entities_versions] == [1, 2]
        # lock is released: the next refine gets version 3 and v0002 stays intact
        v2 = (store.entities_dir(pid) / "v0002.json").read_bytes()
        llm.script = [add("MinIO")]
        assert (await engine.refine_project(pid, "c"))["entities_version"] == 3
        assert (store.entities_dir(pid) / "v0002.json").read_bytes() == v2

    asyncio.run(main())


def test_refine_while_generation_runs_is_busy(tmp_path):
    import asyncio
    from app.config import Settings
    from app.errors import DiagramBusy
    from app.pipeline import Engine
    from app.storage import ProjectStore
    from tests.conftest import FakeLLM, FakeRenderer

    async def main():
        store = ProjectStore(tmp_path)
        engine = Engine(Settings(data_dir=tmp_path, max_repair_attempts=2), store, FakeLLM(), FakeRenderer(tmp_path))
        pid = (await engine.create_project("Shop", "# Research\ntext")).id
        await engine.run_generation(pid)
        async with store.op_lock(pid):
            assert engine.is_busy(pid)
            with pytest.raises(DiagramBusy):
                await engine.refine_project(pid, "x")
            with pytest.raises(DiagramBusy):
                await engine.revert_entities(pid, 1)

    asyncio.run(main())


# ---------------------------------------------------------------- 3b.7: language, network warning, unrendered diagrams
def _create_with_research(client: TestClient, research: str) -> str:
    r = client.post("/projects", json={"prompt": "Shop with gateway", "research_md": research})
    return wait_done(client, r.json()["id"])["id"]


def test_refine_language_follows_research_not_instruction(client: TestClient, llm):
    en_pid = _create_with_research(client, "# Research\nThe shop has an API Gateway and an Order Service.")
    client.post(f"/projects/{en_pid}/refine?wait=true", json={"instruction": "Добавь кэш Redis для каталога товаров"})
    assert "must be written in English" in llm.calls[-1]["prompt"]

    ru_pid = _create_with_research(client, "# Исследование\nМагазин состоит из шлюза API Gateway и сервиса заказов Order Service.")
    client.post(f"/projects/{ru_pid}/refine?wait=true", json={"instruction": "Add a Redis cache for the catalog"})
    assert "must be written in Russian" in llm.calls[-1]["prompt"]


def test_validator_warns_when_communicating_components_share_no_network():
    from app.entities_check import validate_entities
    ent = _shop()
    ent.deployment.containers = [
        Container(name="gateway", component="API Gateway", networks=["edge-net"]),
        Container(name="order-service", component="Order Service", networks=["edge-net", "backend-net"]),
        Container(name="postgres", component="PostgreSQL", networks=["isolated-db-net"]),
    ]
    msgs = validate_entities(ent).warning_messages()
    hit = [m for m in msgs if "share no network" in m]
    assert len(hit) == 1 and "'Order Service' and 'PostgreSQL'" in hit[0]
    ent.deployment.containers[2].networks = ["isolated-db-net", "backend-net"]
    assert not [m for m in validate_entities(ent).warning_messages() if "share no network" in m]


def test_refine_reports_detached_and_failed_diagrams(client: TestClient, llm, monkeypatch):
    pid = create_ready(client)["id"]
    client.post(f"/projects/{pid}/diagrams/container_services/refine?wait=true", json={"instruction": "manual tweak"})  # detaches it

    import app.pipeline as pipeline
    real = pipeline.render_diagram

    def flaky(dtype, entities):
        if dtype == DiagramType.data_model_erd:
            raise ValueError("cannot draw the ERD")
        return real(dtype, entities)

    monkeypatch.setattr(pipeline, "render_diagram", flaky)
    llm.script = [_patch(
        PatchOperation(op="add", section="components", payload={"name": "Redis", "kind": "cache"}),
        PatchOperation(op="add", section="data_entities", payload={"name": "reviews"}),
    ).model_dump_json()]
    body = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Добавь Redis и таблицу reviews"}).json()
    unrendered = {u["diagram"]: u for u in body["unrendered_diagrams"]}
    assert unrendered["container_services"]["reason"] == "detached"
    assert unrendered["data_model_erd"]["reason"] == "failed" and "cannot draw the ERD" in unrendered["data_model_erd"]["error"]
    assert "data_model_erd" not in body["rendered_diagrams"] and "container_services" not in body["rendered_diagrams"]
    assert set(body["rendered_diagrams"]) | set(unrendered) == set(body["affected_diagrams"])


# ---------------------------------------------------------------- live-run findings (3b): traces of old names
def test_rename_replaces_old_name_in_free_text():
    ent = _shop()
    ent.summary = "Order Service принимает заказы"
    ent.relations[1].description = "Пересылка запросов в Order Service"
    ent.scenarios[0].steps[0].message = "Order Service получает POST"
    ent.components[2].description = "Хранит данные Order Service"
    ent, _ = apply_entities_patch(ent, _patch(PatchOperation(op="rename", section="components", target="Order Service", new_name="Сервис заказов")))
    assert "Order Service" not in ent.model_dump_json()
    assert ent.relations[1].description == "Пересылка запросов в Сервис заказов"


def test_rename_does_not_touch_longer_identifiers():
    ent = _shop()
    ent.relations[1].description = "see order-service and Order Services docs"
    ent, _ = apply_entities_patch(ent, _patch(PatchOperation(op="rename", section="components", target="Order Service", new_name="Orders")))
    assert ent.relations[1].description == "see order-service and Order Services docs"


def test_stale_env_var_of_any_container_is_patch_error():
    ent = _broker_entities()
    ent.deployment.containers[1].env_vars = ["RABBITMQ_URL", "JWT_SECRET"]  # order-service, not the broker's own container
    fix_broker = PatchOperation(op="update", section="containers", target="kafka", payload={"image": "apache/kafka:3.7", "env_vars": ["KAFKA_BROKERS"]})
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(ent, _patch(_rename_kafka(), fix_broker))
    assert "container 'order-service': env_vars mention 'rabbitmq'" in str(ei.value)
    fix_app = PatchOperation(op="update", section="containers", target="order-service", payload={"env_vars": ["KAFKA_BROKERS", "JWT_SECRET"]})
    out, _ = apply_entities_patch(ent, _patch(_rename_kafka(), fix_broker, fix_app))
    assert "rabbit" not in out.model_dump_json().lower()


def test_relation_remove_after_cascading_component_remove_is_not_an_error():
    ent, _ = apply_entities_patch(_shop(), _patch(
        PatchOperation(op="remove", section="components", target="PostgreSQL"),
        PatchOperation(op="remove", section="relations", target="Order Service -> PostgreSQL"),
    ))
    assert not any("PostgreSQL" in (r.source, r.target) for r in ent.relations)
    with pytest.raises(PatchError):  # a relation that never existed is still an error
        apply_entities_patch(_shop(), _patch(
            PatchOperation(op="remove", section="components", target="PostgreSQL"),
            PatchOperation(op="remove", section="relations", target="Customer -> Stripe"),
        ))


def test_relation_target_given_as_json_is_understood():
    target = '{"source": "Order Service", "target": "PostgreSQL", "protocol": "SQL"}'
    ent, _ = apply_entities_patch(_shop(), _patch(PatchOperation(op="remove", section="relations", target=target)))
    assert ("Order Service", "PostgreSQL") not in {(r.source, r.target) for r in ent.relations}


def test_rename_replaces_old_name_in_assumptions():
    ent = _shop()
    ent.assumptions = ["Сервисы общаются через события в PostgreSQL LISTEN"]
    ent, _ = apply_entities_patch(ent, _patch(PatchOperation(op="rename", section="components", target="PostgreSQL", new_name="MariaDB")))
    assert ent.assumptions == ["Сервисы общаются через события в MariaDB LISTEN"]


def test_container_remove_after_component_remove_is_not_an_error():
    ent, _ = apply_entities_patch(_shop(), _patch(
        PatchOperation(op="remove", section="components", target="API Gateway"),
        PatchOperation(op="remove", section="containers", target="gateway"),
    ))
    assert ent.deployment.containers == []
    with pytest.raises(PatchError):
        apply_entities_patch(_shop(), _patch(PatchOperation(op="remove", section="containers", target="gateway-typo")))


# ---------------------------------------------------------------- review 3b.1: stale check false positives
def _two_python_services() -> Entities:
    return Entities(
        system_name="Shop",
        components=[
            Component(name="Order Service", kind="service", tech="Python 3.12 FastAPI"),
            Component(name="Notification Service", kind="service", tech="Python 3.12"),
        ],
        deployment=Deployment(containers=[
            Container(name="order-service", component="Order Service", image="python:3.12", env_vars=["ORDER_DB_URL"]),
            Container(name="notification-service", component="Notification Service", image="python:3.12"),
        ]),
    )


def test_tech_change_checks_image_only_of_own_containers():
    ops = [
        PatchOperation(op="update", section="components", target="Order Service", payload={"tech": "Go 1.22"}),
        PatchOperation(op="update", section="containers", target="order-service", payload={"image": "golang:1.22"}),
    ]
    ent, _ = apply_entities_patch(_two_python_services(), _patch(*ops))
    assert next(c for c in ent.deployment.containers if c.name == "notification-service").image == "python:3.12"
    with pytest.raises(PatchError) as ei:  # the own container is still checked
        apply_entities_patch(_two_python_services(), _patch(ops[0]))
    assert "container 'order-service': image mention 'python'" in str(ei.value)


def test_rename_with_tech_change_ignores_words_of_component_name():
    ent, _ = apply_entities_patch(_two_python_services(), _patch(
        PatchOperation(op="rename", section="components", target="Order Service", new_name="Сервис заказов",
                       payload={"tech": "Go 1.22"}),
        PatchOperation(op="update", section="containers", target="order-service", payload={"image": "golang:1.22"}),
    ))
    assert next(c for c in ent.deployment.containers if c.name == "order-service").env_vars == ["ORDER_DB_URL"]


def test_stale_check_reports_all_replacements_at_once():
    ent = _two_python_services()
    with pytest.raises(PatchError) as ei:
        apply_entities_patch(ent, _patch(
            PatchOperation(op="update", section="components", target="Order Service", payload={"tech": "Go"}),
            PatchOperation(op="update", section="components", target="Notification Service", payload={"tech": "Go"}),
        ))
    assert "container 'order-service'" in str(ei.value) and "container 'notification-service'" in str(ei.value)


def test_refine_and_entities_revert_are_409_while_generation_task_is_running(client: TestClient, llm):
    import asyncio
    import threading

    pid = create_ready(client)["id"]
    release = threading.Event()
    orig = llm.generate

    async def slow(system, prompt, schema=None):
        while not release.is_set():
            await asyncio.sleep(0.02)
        return await orig(system, prompt, schema)

    llm.generate = slow
    try:
        assert client.post(f"/projects/{pid}/generate", json={"reextract": True}).status_code == 202
        r1 = client.post(f"/projects/{pid}/refine?wait=true", json={"instruction": "Add cache"})
        r2 = client.post(f"/projects/{pid}/entities/revert?wait=true", json={"version": 1})
        assert (r1.status_code, r2.status_code) == (409, 409)
    finally:
        release.set()
    wait_done(client, pid)
