from __future__ import annotations

import asyncio
import pytest

from app.errors import ExtractionError
from app.extract import extract_entities
from app.extraction_models import (
    ActorExtraction,
    ComponentExtraction,
    ContainerExtraction,
    DataEntityExtraction,
    DataExtraction,
    DataFieldExtraction,
    DataRelationExtraction,
    DeploymentExtraction,
    ExternalSystemExtraction,
    RelationExtraction,
    RelationsExtraction,
    ScenarioExtraction,
    ScenariosExtraction,
    StepExtraction,
    SystemExtraction,
)
from app.llm import LLMResult
from app.models import Entities


STAGE1_SAMPLE = SystemExtraction(
    system_name="Lavka",
    summary="eCommerce platform",
    actors=[ActorExtraction(name="Customer", description="Shopper")],
    external_systems=[ExternalSystemExtraction(name="Stripe", description="Payments", protocol="HTTPS")],
    components=[
        ComponentExtraction(name="API Gateway", kind="gateway", tech="Nginx", description="Reverse proxy"),
        ComponentExtraction(name="Order Service", kind="service", tech="FastAPI", description="Orders API"),
        ComponentExtraction(name="PostgreSQL", kind="database", tech="PostgreSQL 16", description="Database"),
    ],
    assumptions=["Single datacenter"],
).model_dump_json()

STAGE2_SAMPLE = RelationsExtraction(
    relations=[
        RelationExtraction(source="Customer", target="API Gateway", interaction="calls", protocol="HTTPS", description="Browses", is_async=False),
        RelationExtraction(source="API Gateway", target="Order Service", interaction="calls", protocol="HTTP", description="Routes", is_async=False),
        RelationExtraction(source="Order Service", target="PostgreSQL", interaction="calls", protocol="SQL", description="Stores", is_async=False),
    ],
).model_dump_json()

STAGE3_SAMPLE = DataExtraction(
    data_entities=[
        DataEntityExtraction(
            name="orders",
            fields=[
                DataFieldExtraction(name="id", type="uuid", key="PK", references=""),
                DataFieldExtraction(name="customer_id", type="uuid", key="FK", references="customers"),
            ],
        ),
        DataEntityExtraction(
            name="customers",
            fields=[
                DataFieldExtraction(name="id", type="uuid", key="PK", references=""),
            ],
        ),
    ],
    data_relations=[
        DataRelationExtraction(source="customers", target="orders", cardinality="1:N", label="customer_id")
    ],
).model_dump_json()

STAGE4_SAMPLE = ScenariosExtraction(
    scenarios=[
        ScenarioExtraction(
            name="Checkout",
            steps=[
                StepExtraction(sender="Customer", receiver="API Gateway", message="POST /checkout", kind="sync"),
            ],
        ),
    ],
).model_dump_json()

STAGE5_SAMPLE = DeploymentExtraction(
    hosts=["Ubuntu 24.04"],
    containers=[
        ContainerExtraction(
            name="api-gateway",
            component="API Gateway",
            image="nginx:alpine",
            host="Ubuntu 24.04",
            ports=["80:80"],
            volumes=[],
            networks=["public-net"],
            env_vars=[],
        ),
    ],
    networks=["public-net"],
    volumes=[],
).model_dump_json()

DEFAULT_STAGES = [STAGE1_SAMPLE, STAGE2_SAMPLE, STAGE3_SAMPLE, STAGE4_SAMPLE, STAGE5_SAMPLE]


class ScriptableLLM:
    def __init__(self, script: list[str] | None = None):
        self.script = list(script) if script is not None else list(DEFAULT_STAGES)
        self.calls: list[dict] = []

    async def generate(self, system, prompt, schema=None):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.script:
            return LLMResult(self.script.pop(0))
        return LLMResult("{}")


def test_staged_extract_entities_success(settings):
    llm = ScriptableLLM()
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Research doc with some content")
    )
    assert isinstance(entities, Entities)
    assert entities.system_name == "Lavka"
    assert len(entities.components) == 3
    assert len(entities.relations) == 3
    assert len(entities.data_entities) == 2
    assert len(entities.scenarios) == 1
    assert len(entities.deployment.containers) == 1
    assert entities.deployment.containers[0].component == "API Gateway"

    # All 5 stages recorded in metrics
    assert len(metrics) == 5
    stages = [m.stage for m in metrics]
    assert stages == [
        "extract_system",
        "extract_relations",
        "extract_data",
        "extract_scenarios",
        "extract_deployment",
    ]
    for m in metrics:
        assert m.ok is True


def test_staged_extract_entities_dynamic_enum_injected(settings):
    llm = ScriptableLLM()
    asyncio.run(extract_entities(llm, settings, "Create arch", "Research doc with some content"))

    # Stage 2 call schema must have known names enum for source and target
    stage2_schema = llm.calls[1]["schema"]
    source_enum = stage2_schema["$defs"]["RelationExtraction"]["properties"]["source"]["enum"]
    target_enum = stage2_schema["$defs"]["RelationExtraction"]["properties"]["target"]["enum"]
    assert "Customer" in source_enum
    assert "API Gateway" in source_enum
    assert "PostgreSQL" in target_enum

    # Stage 5 call schema must have component enum
    stage5_schema = llm.calls[4]["schema"]
    comp_enum = stage5_schema["$defs"]["ContainerExtraction"]["properties"]["component"]["enum"]
    assert "API Gateway" in comp_enum
    assert "Order Service" in comp_enum


def test_extract_entities_fails_on_stage1_llm_failure(settings):
    llm = ScriptableLLM(script=["INVALID_JSON"])
    with pytest.raises(ExtractionError) as exc_info:
        asyncio.run(extract_entities(llm, settings, "Create arch", "Short research"))
    assert "extract_system" in str(exc_info.value)


STAGE1_BROKEN = SystemExtraction(
    system_name="Lavka",
    summary="eCommerce platform",
    actors=[ActorExtraction(name="Customer", description="Shopper")],
    external_systems=[ExternalSystemExtraction(name="Stripe", description="Payments", protocol="HTTPS")],
    components=[
        ComponentExtraction(name="Stripe", kind="service", tech="REST", description="Payments"),
    ],
    assumptions=[],
).model_dump_json()

STAGE3_BROKEN = DataExtraction(
    data_entities=[
        DataEntityExtraction(
            name="invoices",
            fields=[
                DataFieldExtraction(name="id", type="uuid", key="PK", references=""),
                DataFieldExtraction(name="client_uuid", type="uuid", key="FK", references=""),
            ],
        ),
    ],
    data_relations=[],
).model_dump_json()

STAGE4_BROKEN = ScenariosExtraction(
    scenarios=[
        ScenarioExtraction(
            name="Checkout",
            steps=[
                StepExtraction(sender="UnknownActor", receiver="API Gateway", message="POST", kind="sync"),
            ],
        ),
    ],
).model_dump_json()

STAGE5_BROKEN = DeploymentExtraction(
    hosts=["Ubuntu 24.04"],
    containers=[
        ContainerExtraction(
            name="public-net",
            component="API Gateway",
            image="nginx",
            host="Ubuntu 24.04",
            ports=[],
            volumes=[],
            networks=["public-net"],
            env_vars=[],
        ),
    ],
    networks=["public-net"],
    volumes=[],
).model_dump_json()


def test_extract_entities_repairs_empty_relations_via_llm_loop(settings):
    # Initial 5 stages: stage 2 returns empty relations
    initial_script = [
        STAGE1_SAMPLE,
        RelationsExtraction(relations=[]).model_dump_json(),
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair call for extract_relations
        STAGE2_SAMPLE,
    ]
    llm = ScriptableLLM(script=initial_script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert len(entities.relations) == 3
    # 5 initial + 1 repair = 6 metrics
    assert len(metrics) == 6
    repair_metric = metrics[-1]
    assert repair_metric.stage == "extract_relations"
    assert repair_metric.attempt == 2


def test_extract_entities_repairs_system_stage_via_llm_loop(settings):
    script = [
        STAGE1_BROKEN,
        STAGE2_SAMPLE,
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair call for extract_system
        STAGE1_SAMPLE,
        # Cascaded dependent stages
        STAGE2_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert len(entities.components) == 3
    repair_metric = next(m for m in metrics if m.attempt == 2 and m.stage == "extract_system")
    assert repair_metric.stage == "extract_system"
    cascaded = [m.stage for m in metrics if m.attempt == 2]
    assert cascaded == ["extract_system", "extract_relations", "extract_scenarios", "extract_deployment"]


def test_system_repair_renames_component_and_reassembles_relations(settings):
    initial_sys = SystemExtraction(
        system_name="Lavka",
        summary="eCommerce platform",
        actors=[ActorExtraction(name="Customer", description="Shopper")],
        external_systems=[ExternalSystemExtraction(name="Stripe", description="Payments", protocol="HTTPS")],
        components=[
            ComponentExtraction(name="Stripe", kind="service", tech="REST", description="Payments"),
        ],
        assumptions=[],
    ).model_dump_json()

    initial_rel = RelationsExtraction(
        relations=[
            RelationExtraction(source="Customer", target="Stripe", interaction="calls", protocol="HTTPS", description="Pay", is_async=False),
        ]
    ).model_dump_json()

    initial_scen = ScenariosExtraction(
        scenarios=[
            ScenarioExtraction(
                name="Payment",
                steps=[StepExtraction(sender="Customer", receiver="Stripe", message="pay", kind="sync")],
            )
        ]
    ).model_dump_json()

    initial_deploy = DeploymentExtraction(
        hosts=["Ubuntu"],
        containers=[
            ContainerExtraction(
                name="stripe-cnt",
                image="stripe:latest",
                component="Stripe",
                host="Ubuntu",
                ports=[],
                volumes=[],
                networks=["net"],
                env_vars=[],
            ),
        ],
        networks=["net"],
        volumes=[],
    ).model_dump_json()

    repaired_sys = SystemExtraction(
        system_name="Lavka",
        summary="eCommerce platform",
        actors=[ActorExtraction(name="Customer", description="Shopper")],
        external_systems=[ExternalSystemExtraction(name="Stripe", description="Payments", protocol="HTTPS")],
        components=[
            ComponentExtraction(name="Payment Gateway", kind="gateway", tech="FastAPI", description="Payments"),
        ],
        assumptions=[],
    ).model_dump_json()

    cascaded_rel = RelationsExtraction(
        relations=[
            RelationExtraction(source="Customer", target="Payment Gateway", interaction="calls", protocol="HTTPS", description="Pay", is_async=False),
        ]
    ).model_dump_json()

    cascaded_scen = ScenariosExtraction(
        scenarios=[
            ScenarioExtraction(
                name="Payment",
                steps=[StepExtraction(sender="Customer", receiver="Payment Gateway", message="pay", kind="sync")],
            )
        ]
    ).model_dump_json()

    cascaded_deploy = DeploymentExtraction(
        hosts=["Ubuntu"],
        containers=[
            ContainerExtraction(
                name="gateway-cnt",
                image="gateway:latest",
                component="Payment Gateway",
                host="Ubuntu",
                ports=[],
                volumes=[],
                networks=["net"],
                env_vars=[],
            ),
        ],
        networks=["net"],
        volumes=[],
    ).model_dump_json()

    script = [
        initial_sys,
        initial_rel,
        STAGE3_SAMPLE,
        initial_scen,
        initial_deploy,
        # Repair call for extract_system
        repaired_sys,
        # Cascaded calls
        cascaded_rel,
        cascaded_scen,
        cascaded_deploy,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert len(entities.relations) == 1
    assert entities.relations[0].target == "Payment Gateway"
    assert entities.relations[0].source == "Customer"
    assert len(entities.scenarios[0].steps) == 1
    assert entities.scenarios[0].steps[0].receiver == "Payment Gateway"
    assert entities.deployment.containers[0].component == "Payment Gateway"


def test_cascade_forwards_stage_errors_to_dependent_stages(settings):
    # Both stage 1 and stage 2 have errors on initial extraction
    initial_sys = SystemExtraction(
        system_name="Lavka",
        summary="eCommerce platform",
        actors=[ActorExtraction(name="Customer", description="Shopper")],
        external_systems=[],
        components=[
            ComponentExtraction(name="API Gateway", kind="gateway", tech="Nginx", description="Reverse proxy"),
        ],
        assumptions=[],
    ).model_dump_json()

    # Initial relations has a dangling source "NonExistentService"
    initial_rel = RelationsExtraction(
        relations=[
            RelationExtraction(
                source="NonExistentService",
                target="API Gateway",
                interaction="calls",
                protocol="HTTPS",
                description="Call",
                is_async=False,
            ),
        ],
    ).model_dump_json()

    repaired_sys = SystemExtraction(
        system_name="Lavka",
        summary="eCommerce platform",
        actors=[ActorExtraction(name="Customer", description="Shopper")],
        external_systems=[],
        components=[
            ComponentExtraction(name="API Gateway", kind="gateway", tech="Nginx", description="Reverse proxy"),
            ComponentExtraction(name="Order Service", kind="service", tech="FastAPI", description="Orders API"),
        ],
        assumptions=[],
    ).model_dump_json()

    cascaded_rel = RelationsExtraction(
        relations=[
            RelationExtraction(
                source="Customer",
                target="API Gateway",
                interaction="calls",
                protocol="HTTPS",
                description="Call",
                is_async=False,
            ),
        ],
    ).model_dump_json()

    script = [
        initial_sys,
        initial_rel,
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair call for extract_system
        repaired_sys,
        # Cascaded calls
        cascaded_rel,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    # Check that in the cascaded call for extract_relations (call index 6), previous errors were included in prompt
    cascaded_rel_call = llm.calls[6]
    assert "PREVIOUS EXTRACTION HAD ERRORS:" in cascaded_rel_call["prompt"]
    assert "Mandatory section 'relations' is empty" in cascaded_rel_call["prompt"]



def test_extract_entities_repairs_data_stage_via_llm_loop(settings):
    script = [
        STAGE1_SAMPLE,
        STAGE2_SAMPLE,
        STAGE3_BROKEN,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair call for extract_data
        STAGE3_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert len(entities.data_entities) == 2
    repair_metric = next(m for m in metrics if m.attempt == 2)
    assert repair_metric.stage == "extract_data"


def test_extract_entities_repairs_scenarios_stage_via_llm_loop(settings):
    script = [
        STAGE1_SAMPLE,
        STAGE2_SAMPLE,
        STAGE3_SAMPLE,
        STAGE4_BROKEN,
        STAGE5_SAMPLE,
        # Repair call for extract_scenarios
        STAGE4_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert len(entities.scenarios[0].steps) == 1
    assert entities.scenarios[0].steps[0].sender == "Customer"
    repair_metric = next(m for m in metrics if m.attempt == 2)
    assert repair_metric.stage == "extract_scenarios"


def test_extract_entities_repairs_deployment_stage_via_llm_loop(settings):
    script = [
        STAGE1_SAMPLE,
        STAGE2_SAMPLE,
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_BROKEN,
        # Repair call for extract_deployment
        STAGE5_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert entities.deployment.containers[0].name == "api-gateway"
    repair_metric = next(m for m in metrics if m.attempt == 2)
    assert repair_metric.stage == "extract_deployment"


def test_extract_entities_does_not_swallow_programmer_error(settings, monkeypatch):
    import app.extract as extract_mod

    def bugged_schema():
        raise NameError("make_broken_schema is not defined")

    monkeypatch.setattr(extract_mod, "make_system_schema", bugged_schema)

    script = [
        STAGE1_BROKEN,
        STAGE2_SAMPLE,
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
    ]
    llm = ScriptableLLM(script=script)
    with pytest.raises(NameError, match="make_broken_schema"):
        asyncio.run(extract_entities(llm, settings, "Create arch", "Short research"))


def test_extract_entities_unfixable_errors_recorded_in_warnings_with_prefix(settings):
    # Both initial and repair return empty relations
    script = [
        STAGE1_SAMPLE,
        RelationsExtraction(relations=[]).model_dump_json(),
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair attempt 1
        RelationsExtraction(relations=[]).model_dump_json(),
        # Repair attempt 2
        RelationsExtraction(relations=[]).model_dump_json(),
    ]
    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert any("entities: Mandatory section 'relations' is empty" in w for w in warnings)


def test_no_eval_leakage():
    import json
    import re
    from pathlib import Path

    candidates = [
        Path("/srv/evals"),
        Path(__file__).resolve().parents[2] / "evals",
        Path("evals"),
    ]
    evals_dir = next((c for c in candidates if c.is_dir() and (c / "cases").is_dir()), None)
    assert evals_dir is not None, "evals directory not found"

    app_dir = Path(__file__).resolve().parent.parent / "app"
    prompts_text = (app_dir / "prompts.py").read_text(encoding="utf-8")
    models_text = (app_dir / "extraction_models.py").read_text(encoding="utf-8")
    combined = (prompts_text + "\n" + models_text).lower()

    tech_whitelist = {
        "api", "rest", "grpc", "http", "https", "sql", "amqp", "tcp", "mqtt", "websocket", "webhook", "smtp",
        "gateway", "api gateway", "service", "worker", "broker", "queue", "message broker", "database",
        "cache", "frontend", "ingress", "reverse proxy", "proxy", "system", "client", "backend", "spa",
        "user", "users", "admin", "administrator", "editor", "reader", "author", "member",
        "orders", "payments", "tasks", "products", "status", "id", "created_at", "email",
        "string", "int", "uuid", "decimal", "timestamp", "boolean", "json", "pk", "fk", "uk",
        "postgresql", "postgres", "mysql", "mongodb", "sqlite", "redis", "memcached",
        "kafka", "apache kafka", "rabbitmq", "minio", "s3", "nginx", "docker", "python",
        "fastapi", "linux", "ubuntu", "ubuntu 24.04", "react", "celery", "traefik", "envoy",
    }

    expected_files = sorted(evals_dir.glob("cases/*/expected.json"))
    assert len(expected_files) >= 7, f"Expected at least 7 eval cases, found {len(expected_files)}"

    leaks = []
    for p in expected_files:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        items = []
        for a in data.get("actors", []):
            items.append(("actor", a["name"]))
            for al in a.get("aliases", []):
                items.append(("actor_alias", al))
        for e in data.get("external_systems", []):
            items.append(("ext_sys", e["name"]))
            for al in e.get("aliases", []):
                items.append(("ext_sys_alias", al))
        for c in data.get("components", []):
            items.append(("comp", c["name"]))
            for al in c.get("aliases", []):
                items.append(("comp_alias", al))
        for d in data.get("deployment", {}).get("containers", []):
            items.append(("container", d["name"]))
            for al in d.get("aliases", []):
                items.append(("container_alias", al))
        for net in data.get("deployment", {}).get("networks", []):
            items.append(("network", net))
        for v in data.get("deployment", {}).get("volumes", []):
            items.append(("volume", v))
        for de in data.get("data_entities", []):
            items.append(("data_entity", de["name"]))
            for al in de.get("aliases", []):
                items.append(("data_entity_alias", al))

        for kind, val in items:
            val_clean = val.strip().lower()
            if not val_clean or val_clean in tech_whitelist:
                continue
            pattern = r"\b" + re.escape(val_clean) + r"\b"
            if re.search(pattern, combined):
                leaks.append((p.parent.name, kind, val))

    assert not leaks, f"Eval leakage detected in prompts/models: {leaks}"


def test_cascade_skipped_when_names_unchanged_and_no_errors(settings, monkeypatch):
    import app.extract as extract_mod
    from app.entities_check import ValidationIssue, ValidationResult

    # Simulate an error on extract_system that doesn't alter actor/component names when repaired
    orig_validate = extract_mod.validate_entities
    call_count = {"count": 0}

    def mock_validate(ent):
        call_count["count"] += 1
        if call_count["count"] == 1:
            # On first validation, inject an extract_system error
            return ValidationResult(
                issues=[
                    ValidationIssue(
                        severity="error",
                        stage="extract_system",
                        message="Simulated system issue",
                    )
                ]
            )
        return orig_validate(ent)

    monkeypatch.setattr(extract_mod, "validate_entities", mock_validate)

    script = [
        STAGE1_SAMPLE,
        STAGE2_SAMPLE,
        STAGE3_SAMPLE,
        STAGE4_SAMPLE,
        STAGE5_SAMPLE,
        # Repair call for extract_system ONLY (returning the same names)
        STAGE1_SAMPLE,
    ]

    llm = ScriptableLLM(script=script)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )

    # 5 initial calls + 1 repair call for extract_system = 6 calls total
    assert len(metrics) == 6
    assert metrics[-1].stage == "extract_system"
    assert metrics[-1].attempt == 2
    cascade_stages = [m.stage for m in metrics if m.attempt == 2]
    # Dependent stages (relations, scenarios, deployment) were NOT cascaded because names did not change
    assert cascade_stages == ["extract_system"]


def test_references_field_is_required_in_extraction_schema():
    from app.extraction_models import DataExtraction, DataFieldExtraction
    from app.models import DataField

    schema = DataExtraction.model_json_schema()
    defs = schema.get("$defs", {})
    field_schema = defs.get("DataFieldExtraction", {})
    required_fields = field_schema.get("required", [])

    # In DataFieldExtraction, references MUST be in required
    assert "references" in required_fields
    assert "name" in required_fields
    assert "type" in required_fields
    assert "key" in required_fields

    # In stored DataField, references has default="" for backward compatibility
    stored_df = DataField(name="order_id")
    assert stored_df.references == ""




# ---------------------------------------------------------------- 3b.6: labels are localized after extraction
RU_RESEARCH = "Исследование: интернет-магазин. Покупатель оформляет заказ через API Gateway, Order Service сохраняет его в PostgreSQL."
LOCALIZED = (
    '{"items":[{"index":0,"description":"Просмотр каталога"},{"index":1,"description":"Маршрутизация запросов"},'
    '{"index":2,"description":"Сохранение заказа"},{"index":3,"description":"Оформление заказа: POST /checkout"}]}'
)


def test_russian_document_gets_a_separate_localization_call(settings):
    llm = ScriptableLLM(DEFAULT_STAGES + [LOCALIZED])
    entities, warnings, metrics = asyncio.run(extract_entities(llm, settings, "Создай архитектуру", RU_RESEARCH))
    assert [m.stage for m in metrics][-1] == "localize_labels" and len(metrics) == 6
    assert [r.description for r in entities.relations] == ["Просмотр каталога", "Маршрутизация запросов", "Сохранение заказа"]
    assert entities.scenarios[0].steps[0].message == "Оформление заказа: POST /checkout"
    # the relations stage itself must stay language-free: a language block there made the model drop edges
    rel_call = llm.calls[1]
    assert "Russian" not in rel_call["prompt"] and "LANGUAGE" not in rel_call["prompt"]
    assert "Russian" in llm.calls[-1]["prompt"] and "0. [Customer -> API Gateway]" in llm.calls[-1]["prompt"]
    assert '3. [Customer -> API Gateway] "POST /checkout"' in llm.calls[-1]["prompt"]


def test_english_document_is_not_localized(settings):
    llm = ScriptableLLM()
    _, _, metrics = asyncio.run(extract_entities(llm, settings, "Create arch", "Research doc with some content"))
    assert len(metrics) == 5


def test_failed_localization_keeps_original_labels_and_warns(settings):
    llm = ScriptableLLM(DEFAULT_STAGES + ["not json at all", "still not json"])
    entities, warnings, _ = asyncio.run(extract_entities(llm, settings, "Создай архитектуру", RU_RESEARCH))
    assert [r.description for r in entities.relations] == ["Browses", "Routes", "Stores"]
    assert any("not translated" in w for w in warnings)


def test_skipped_items_are_asked_again_and_non_russian_answers_ignored(settings):
    first = '{"items":[{"index":0,"description":"Browses catalog"},{"index":1,"description":"Маршрутизация"},{"index":9,"description":"Лишнее"}]}'
    second = '{"items":[{"index":0,"description":"Просмотр"},{"index":1,"description":"Сохранение"},{"index":2,"description":"Оформление: POST /checkout"}]}'
    llm = ScriptableLLM(DEFAULT_STAGES + [first, second])
    entities, _, metrics = asyncio.run(extract_entities(llm, settings, "Создай архитектуру", RU_RESEARCH))
    # round 1 translated only "Routes"; round 2 got the remaining three (renumbered from 0)
    assert [m.stage for m in metrics].count("localize_labels") == 2
    assert [r.description for r in entities.relations] == ["Просмотр", "Маршрутизация", "Сохранение"]
    assert entities.scenarios[0].steps[0].message == "Оформление: POST /checkout"


def test_localize_prompt_forbids_adding_names_not_in_source():
    from app.prompts import localize_prompt

    p = localize_prompt([(0, "A -> B", "Save order data")])
    assert "do NOT add entity, product or technology names" in p and '0. [A -> B] "Save order data"' in p


# ---------------------------------------------------------------- phase 5: chunking of long documents
from app.chunking import select_chunks, split_chunks
from app.config import Settings


def test_short_document_is_a_single_untouched_chunk():
    assert split_chunks("# T\nshort", 100) == ["# T\nshort"]


def test_long_document_is_split_along_headings_and_loses_nothing():
    doc = "# Intro\n" + "a" * 40 + "\n\n## One\n" + "b" * 40 + "\n\n## Two\n" + "c" * 40 + "\n\n## Three\n" + "d" * 40 + "\n"
    chunks = split_chunks(doc, 100)
    assert len(chunks) > 1 and "".join(chunks) == doc
    assert all(len(c) <= 100 for c in chunks)
    assert all(c.startswith("#") for c in chunks)  # cut only at headings while sections fit


def test_oversized_section_is_cut_at_paragraphs_then_lines_then_chars():
    doc = "# Big\n" + "\n\n".join("p%d " % i + "x" * 30 for i in range(10)) + "\n" + "y" * 250
    chunks = split_chunks(doc, 100)
    assert "".join(chunks) == doc and all(len(c) <= 100 for c in chunks)


def test_select_chunks_picks_relevant_ones_and_never_none():
    chunks = ["intro text", "CREATE TABLE orders, columns id, primary key", "docker containers and networks", "nothing here"]
    assert select_chunks(chunks, "extract_system", []) == chunks
    assert select_chunks(chunks, "extract_data", []) == [chunks[1]]
    assert select_chunks(chunks, "extract_deployment", []) == [chunks[2]]
    assert select_chunks(chunks, "extract_scenarios", []) == [chunks[0]]  # nothing matches: the first chunk, never blind
    rel = select_chunks(["Alpha talks to Beta", "only Alpha", "Beta and Gamma and Alpha"], "extract_relations", ["Alpha", "Beta", "Gamma"])
    assert rel == ["Alpha talks to Beta", "Beta and Gamma and Alpha"]


class ChunkAwareLLM:
    """Answers each stage from the markers that are present in the chunk it is shown."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def generate(self, system, prompt, schema=None):
        props = set((schema or {}).get("properties", {}))
        stage = "system" if "actors" in props else "relations" if "relations" in props else "data" if "data_entities" in props \
            else "scenarios" if "scenarios" in props else "deployment"
        self.calls.append((stage, prompt))
        if stage == "system":
            comps = []
            if "MARK_A" in prompt:
                comps.append(ComponentExtraction(name="Alpha Service", kind="service", tech="", description=""))
            if "MARK_B" in prompt:
                comps.append(ComponentExtraction(name="alpha-service", kind="service", tech="FastAPI", description="Alpha"))
                comps.append(ComponentExtraction(name="Beta Cache", kind="cache", tech="Redis", description=""))
            if "MARK_C" in prompt:
                comps.append(ComponentExtraction(name="Gamma DB", kind="database", tech="PostgreSQL", description=""))
            return LLMResult(SystemExtraction(system_name="Big" if "MARK_A" in prompt else "", summary="", actors=[], external_systems=[], components=comps, assumptions=[]).model_dump_json())
        if stage == "relations":
            rels = []
            if "MARK_B" in prompt:
                rels.append(RelationExtraction(source="Alpha Service", target="Beta Cache", interaction="calls", protocol="RESP", description="", is_async=False))
            if "MARK_C" in prompt:
                rels.append(RelationExtraction(source="Alpha Service", target="Gamma DB", interaction="calls", protocol="SQL", description="", is_async=False))
            return LLMResult(RelationsExtraction(relations=rels).model_dump_json())
        return LLMResult("{}")


def _long_doc() -> str:
    pad = "filler text. " * 12
    return f"# A\nMARK_A Alpha Service {pad}\n# B\nMARK_B alpha-service uses Beta Cache {pad}\n# C\nMARK_C Alpha Service stores in Gamma DB {pad}\n"


def test_long_document_is_read_in_chunks_and_merged_without_shortening():
    doc = _long_doc()
    settings = Settings(max_research_chars=len(doc) // 3 + 20, max_repair_attempts=0)
    llm = ChunkAwareLLM()
    entities, warnings, _ = asyncio.run(extract_entities(llm, settings, "Create arch", doc))
    system_calls = [p for st, p in llm.calls if st == "system"]
    assert len(system_calls) == 3  # stage 1 reads every chunk
    assert not any("shortened" in w for w in warnings)
    names = sorted(c.name for c in entities.components)
    assert names == ["Alpha Service", "Beta Cache", "Gamma DB"]  # "alpha-service" is the same component
    alpha = next(c for c in entities.components if c.name == "Alpha Service")
    assert alpha.tech == "FastAPI" and alpha.description == "Alpha"  # blanks filled from the later chunk
    assert entities.system_name == "Big"
    # facts from the last and the middle chunk survive: relations come from chunks that mention several names
    assert {(r.source, r.target) for r in entities.relations} == {("Alpha Service", "Beta Cache"), ("Alpha Service", "Gamma DB")}
    assert all(sum(m in p for m in ("MARK_A", "MARK_B", "MARK_C")) == 1 for p in system_calls)  # a call sees one chunk, not the document


def test_one_failed_chunk_does_not_lose_the_others():
    doc = _long_doc()
    settings = Settings(max_research_chars=len(doc) // 3 + 20, max_repair_attempts=0)

    class Flaky(ChunkAwareLLM):
        async def generate(self, system, prompt, schema=None):
            if schema and "actors" in schema.get("properties", {}) and "MARK_B" in prompt:
                return LLMResult("not json")
            return await super().generate(system, prompt, schema)

    entities, warnings, _ = asyncio.run(extract_entities(Flaky(), settings, "Create arch", doc))
    assert {c.name for c in entities.components} == {"Alpha Service", "Gamma DB"}
    assert any("skipped chunk 2/3" in w for w in warnings)


def test_short_document_still_makes_exactly_five_calls(settings):
    llm = ScriptableLLM()
    asyncio.run(extract_entities(llm, settings, "Create arch", "Short research"))
    assert len(llm.calls) == 5
    assert "Short research" in llm.calls[0]["prompt"]


# ---------------------------------------------------------------- phase 5.2: a document that fits is one chunk, as before
def test_document_at_the_limit_is_one_chunk_and_one_char_more_is_two():
    doc = "# T\n" + "x" * 96
    assert len(split_chunks(doc, 100)) == 1
    assert len(split_chunks(doc + "y", 100)) == 2


def test_fitting_document_gets_the_same_prompts_as_before_chunking(settings):
    from app.extract import STAGES, _build_system_prompt

    research = "# Research\nSome text about a shop with a gateway."
    llm = ScriptableLLM()
    asyncio.run(extract_entities(llm, settings, "Create arch", research))
    assert len(llm.calls) == 5
    assert llm.calls[0]["prompt"] == _build_system_prompt("Create arch", research, Entities())  # the whole text, untouched
    assert all(research in c["prompt"] for c in llm.calls)
    assert [s.name for s in STAGES][0] == "extract_system"


def test_fitting_document_has_no_chunk_warnings(settings):
    llm = ScriptableLLM()
    _, warnings, _ = asyncio.run(extract_entities(llm, settings, "Create arch", "# R\nShort"))
    assert not any("chunk" in w or "shortened" in w for w in warnings)


# ---------------------------------------------------------------- phase 5.3: duplicates between chunks
from app.chunking import MERGERS, key, slug_of
from app.models import Actor, Component, Container, Deployment, ExternalSystem


def _ents(**kw) -> Entities:
    return Entities(**kw)


def test_note_in_parentheses_and_plural_do_not_make_a_new_entity():
    assert key("Fast Payment System (СБП)") == key("Fast Payment System")
    assert key("Клиенты") == key("клиент") and key("Операторы") == key("оператор") and key("Operators") == key("Operator")
    assert key("Redis Cluster") != key("Redis Cache")


def test_merge_external_systems_and_actors_across_chunks():
    into = _ents(actors=[Actor(name="Retail Client")], external_systems=[ExternalSystem(name="Fast Payment System", description="")])
    part = _ents(actors=[Actor(name="Retail Clients", description="people")], external_systems=[ExternalSystem(name="Fast Payment System (СБП)", description="SBP")])
    MERGERS["extract_system"](into, part)
    assert [a.name for a in into.actors] == ["Retail Client"] and into.actors[0].description == "people"
    assert [x.name for x in into.external_systems] == ["Fast Payment System"] and into.external_systems[0].description == "SBP"


@pytest.mark.parametrize("slug,full", [
    ("api-gateway", "Public API Gateway"), ("kafka", "Apache Kafka"), ("postgres", "Core PostgreSQL"),
    ("scanner-service", "Warehouse Scanner Service"), ("label-printer", "Label Printing Worker"), ("route-optimizer", "Route Optimizer Worker"),
    ("kafka-broker", "Apache Kafka"), ("payment-service", "Payment Processing Service"),
])
def test_container_identifier_is_not_a_separate_component(slug, full):
    assert slug_of(slug, full)
    for first, second in ((full, slug), (slug, full)):  # whichever chunk comes first, the full name survives
        into = _ents(components=[Component(name=first, kind="service")])
        MERGERS["extract_system"](into, _ents(components=[Component(name=second, kind="service")]))
        assert [c.name for c in into.components] == [full]


def test_slug_is_not_guessed_when_it_fits_several_components_or_none():
    assert not slug_of("payment-worker", "Payment Processing Service")
    assert not slug_of("Public API Gateway", "Public API Gateway")
    into = _ents(components=[Component(name="Postgres Primary", kind="database"), Component(name="Postgres Replica", kind="database")])
    MERGERS["extract_system"](into, _ents(components=[Component(name="postgres", kind="database")]))
    assert len(into.components) == 3  # ambiguous: kept apart rather than merged into the wrong one
    into = _ents(components=[Component(name="Billing Service", kind="service")])
    MERGERS["extract_system"](into, _ents(components=[Component(name="redis", kind="cache")]))
    assert {c.name for c in into.components} == {"Billing Service", "redis"}


def _cnt(name, component, **kw) -> Container:
    return Container(name=name, component=component, image=kw.pop("image", ""), **kw)


def test_containers_of_one_component_from_different_chunks_are_one_container():
    into = _ents(deployment=Deployment(containers=[_cnt("identity-provider", "Identity Provider", networks=["app-net"]),
                                                   _cnt("postgres", "Core PostgreSQL Cluster")], networks=["app-net"]))
    part = _ents(deployment=Deployment(containers=[_cnt("idp-service", "Identity Provider", image="keycloak:24", networks=["data-net"]),
                                                   _cnt("postgres-ledger", "Core PostgreSQL Cluster"),
                                                   _cnt("redis-cluster", "Redis Cluster")], networks=["data-net"]))
    MERGERS["extract_deployment"](into, part)
    names = [c.name for c in into.deployment.containers]
    assert names == ["idp-service", "postgres", "redis-cluster"]  # the fuller record names the merged container
    idp = into.deployment.containers[0]
    assert idp.image == "keycloak:24" and idp.networks == ["app-net", "data-net"]  # blanks filled, networks united
    assert into.deployment.networks == ["app-net", "data-net"]


def test_replicas_of_one_chunk_stay_separate_containers():
    into = _ents(deployment=Deployment(containers=[_cnt("api-1", "API Gateway"), _cnt("api-2", "API Gateway")]))
    MERGERS["extract_deployment"](into, _ents(deployment=Deployment(containers=[_cnt("api-1", "API Gateway", image="x:1")])))
    assert [c.name for c in into.deployment.containers] == ["api-1", "api-2"] and into.deployment.containers[0].image == "x:1"
    fresh = _ents()
    MERGERS["extract_deployment"](fresh, _ents(deployment=Deployment(containers=[_cnt("api-1", "API Gateway"), _cnt("api-2", "API Gateway")])))
    assert len(fresh.deployment.containers) == 2


def test_later_chunks_are_told_what_the_earlier_ones_found():
    doc = _long_doc()
    settings = Settings(max_research_chars=len(doc) // 3 + 20, max_repair_attempts=0)
    llm = ChunkAwareLLM()
    asyncio.run(extract_entities(llm, settings, "Create arch", doc))
    prompts_ = [p for st, p in llm.calls if st == "system"]
    assert "ALREADY EXTRACTED" not in prompts_[0]  # the first chunk sees nothing
    assert "ALREADY EXTRACTED" in prompts_[1] and "Alpha Service" in prompts_[1].split("ALREADY EXTRACTED")[1]
    assert "Beta Cache" in prompts_[2].split("ALREADY EXTRACTED")[1]  # the third one also gets what the second added
    assert "do NOT invent another name" in prompts_[1]


def test_short_document_prompt_has_no_known_block(settings):
    llm = ScriptableLLM()
    asyncio.run(extract_entities(llm, settings, "Create arch", "Short research"))
    assert all("ALREADY EXTRACTED" not in c["prompt"] for c in llm.calls)


def test_merged_container_prefers_the_name_that_is_in_the_document():
    doc = "The table lists `idp-service` and `ledger-service` on app-net."
    into = _ents(deployment=Deployment(containers=[_cnt("identity-provider", "Identity Provider", image="x", networks=["a", "b"]),
                                                   _cnt("ledger-service", "Ledger")]))
    part = _ents(deployment=Deployment(containers=[_cnt("idp-service", "Identity Provider"), _cnt("account-ledger", "Ledger", image="y")]))
    MERGERS["extract_deployment"](into, part, doc)
    # the fuller invented name loses to the literal one; for "ledger-service" the old name is the literal one and stays
    assert [c.name for c in into.deployment.containers] == ["idp-service", "ledger-service"]
    MERGERS["extract_deployment"](_ents(), _ents(), "")  # no text: only richness decides, nothing breaks


def test_merged_container_keeps_the_name_of_the_fuller_record():
    # chunk 1 mentions the container in passing, chunk 2 holds the deployment table with image, ports and networks
    into = _ents(deployment=Deployment(containers=[_cnt("identity-provider", "Identity Provider")]))
    table = _cnt("idp-service", "Identity Provider", image="keycloak:24", ports=["8080:8080"], networks=["app-net"])
    MERGERS["extract_deployment"](into, _ents(deployment=Deployment(containers=[table])))
    assert [c.name for c in into.deployment.containers] == ["idp-service"]
    # the other way round nothing changes
    into = _ents(deployment=Deployment(containers=[_cnt("idp-service", "Identity Provider", image="keycloak:24", networks=["app-net"])]))
    MERGERS["extract_deployment"](into, _ents(deployment=Deployment(containers=[_cnt("identity-provider", "Identity Provider")])))
    assert [c.name for c in into.deployment.containers] == ["idp-service"]


# ---------------------------------------------------------------- review 5.3b: relations must be supported by the text
from app.chunking import filter_relations_by_text, text_units
from app.models import Relation


def test_text_units_are_paragraphs_list_items_and_table_rows():
    doc = "# T\nfirst line\nsecond line\n\n- item one\n  continues\n- item two\n\n| a | b |\n|---|---|\n| row Alpha | row Beta |\n\nlast"
    units = text_units(doc)
    assert "first line second line" in units
    assert "- item one continues" in units and "- item two" in units
    assert "| row alpha | row beta |" in units and "last" in units
    assert not any("first line" in u and "item" in u for u in units)  # units do not run into each other


def _rel(a, b) -> Relation:
    return Relation(source=a, target=b, protocol="", description="", is_async=False, interaction="calls")


def test_relation_stays_only_if_both_ends_are_in_one_unit():
    doc = (
        "# Doc\n\nThe Billing Service charges merchants through Stripe over HTTPS.\n\n"
        "- The Tracking Service keeps the history in Redis.\n\n"
        "| Container | Component |\n|---|---|\n| `kafka` | Apache Kafka |\n\n"
        "Billing Service is described here.\n\nStripe is described far away from it.\n"
    )
    ent = _ents(
        components=[Component(name="Billing Service", kind="service"), Component(name="Tracking Service", kind="service"),
                    Component(name="Redis", kind="cache"), Component(name="Apache Kafka", kind="broker")],
        external_systems=[ExternalSystem(name="Stripe", description="")],
        relations=[_rel("Billing Service", "Stripe"), _rel("Tracking Service", "Redis"), _rel("Billing Service", "Redis"),
                   _rel("Tracking Service", "Stripe"), _rel("Billing Service", "Apache Kafka")],
    )
    assert filter_relations_by_text(ent, doc) == 3
    assert [(r.source, r.target) for r in ent.relations] == [("Billing Service", "Stripe"), ("Tracking Service", "Redis")]


def test_container_name_of_a_component_counts_as_a_mention():
    doc = "The `postgres` container stores the data of the `shipment-service` container."
    ent = _ents(
        components=[Component(name="Core PostgreSQL", kind="database"), Component(name="Shipment Service", kind="service")],
        deployment=Deployment(containers=[_cnt("postgres", "Core PostgreSQL"), _cnt("shipment-service", "Shipment Service")]),
        relations=[_rel("Shipment Service", "Core PostgreSQL")],
    )
    assert filter_relations_by_text(ent, doc) == 0 and len(ent.relations) == 1


def test_endpoint_that_cannot_be_looked_up_is_not_judged_and_plural_matches():
    ent = _ents(actors=[Actor(name="UI")], components=[Component(name="Orders Service", kind="service")],
                relations=[_rel("UI", "Orders Service"), _rel("Orders Service", "Orders Service")])
    assert filter_relations_by_text(ent, "Nothing about them here.") == 1  # "UI" has no word to look for: kept
    ent2 = _ents(actors=[Actor(name="Клиент")], components=[Component(name="Gateway", kind="gateway")], relations=[_rel("Клиент", "Gateway")])
    assert filter_relations_by_text(ent2, "Клиенты обращаются к Gateway по HTTPS.") == 0


class UngroundedRelationsLLM(ChunkAwareLLM):
    """Stage 2 always answers with one relation the document never states, on top of one it does."""

    async def generate(self, system, prompt, schema=None):
        res = await super().generate(system, prompt, schema)
        if schema and "relations" in schema.get("properties", {}):
            rels = RelationsExtraction.model_validate_json(res.text).relations
            rels.append(RelationExtraction(source="Beta Cache", target="Gamma DB", interaction="calls", protocol="", description="", is_async=False))
            return LLMResult(RelationsExtraction(relations=rels).model_dump_json())
        return res


def test_long_document_drops_relations_the_text_does_not_state_and_says_how_many():
    doc = _long_doc()
    settings = Settings(max_research_chars=len(doc) // 3 + 20, max_repair_attempts=0)
    entities, warnings, _ = asyncio.run(extract_entities(UngroundedRelationsLLM(), settings, "Create arch", doc))
    pairs = {(r.source, r.target) for r in entities.relations}
    assert ("Beta Cache", "Gamma DB") not in pairs
    assert ("Alpha Service", "Beta Cache") in pairs and ("Alpha Service", "Gamma DB") in pairs
    msgs = [w for w in warnings if "dropped" in w and "relations" in w]
    assert len(msgs) == 1 and "dropped 1 relations" in msgs[0] and "Beta" not in msgs[0] and "Gamma" not in msgs[0]


def test_single_chunk_path_keeps_every_relation_and_adds_no_warning(settings):
    """The same ungrounded relation in a document that fits one chunk: nothing is filtered."""
    doc = "# Doc\nMARK_A Alpha Service. MARK_B alpha-service uses Beta Cache. MARK_C Gamma DB.\n"
    assert len(split_chunks(doc, settings.max_research_chars)) == 1
    entities, warnings, _ = asyncio.run(extract_entities(UngroundedRelationsLLM(), settings, "Create arch", doc))
    assert ("Beta Cache", "Gamma DB") in {(r.source, r.target) for r in entities.relations}
    assert not any("dropped" in w for w in warnings)
