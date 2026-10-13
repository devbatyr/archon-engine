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

    r_ref = client.post(f"/projects/{pid}/refine", json={"instruction": "Замени API Gateway на Kong Gateway"})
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

    r_ref = client.post(f"/projects/{pid}/refine", json={"instruction": "Сломай проект"})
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
        f"/projects/{pid}/diagrams/container_services/refine",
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

    r_ref = client.post(f"/projects/{pid}/refine", json={"instruction": "Обнови версию Postgres"})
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
    client.post(f"/projects/{pid}/diagrams/container_services/refine", json={"instruction": "manual tweak"})
    proj = client.get(f"/projects/{pid}").json()
    assert proj["diagrams"]["container_services"]["detached"] is True

    # Reattach diagram
    r_reattach = client.post(f"/projects/{pid}/diagrams/container_services/reattach")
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
    r_ref = client.post(f"/projects/{pid}/refine", json={"instruction": "Добавь Redis"})
    assert r_ref.status_code == 200
    assert r_ref.json()["entities_version"] == 2

    # Check version 2 has Redis
    ent_v2 = client.get(f"/projects/{pid}/entities?version=2").json()
    assert any(c["name"] == "Redis" for c in ent_v2["components"])

    # Revert to version 1
    r_rev = client.post(f"/projects/{pid}/entities/revert", json={"version": 1})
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
