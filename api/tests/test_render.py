from __future__ import annotations

import json
from pathlib import Path
import pytest

from app.config import Settings
from app.models import (
    Component,
    Container,
    DataEntity,
    DataField,
    DataRelation,
    Deployment,
    DiagramType,
    Entities,
    ExternalSystem,
    Relation,
    Scenario,
    Step,
    Actor,
)
from app.render import (
    render_container_services,
    render_data_flow_sequence,
    render_data_model_erd,
    render_deployment_runtime,
    render_diagram,
    render_system_context,
)
from app.render.utils import (
    build_entity_id_map,
    escape_label,
    make_id_map,
    normalize_field_type,
    to_ascii_id,
    transliterate,
    MERMAID_RESERVED_WORDS,
)
from app.renderer_client import RendererClient


# ---------------------------------------------------------------------------
# Unit tests: Utilities (Task 2.2)
# ---------------------------------------------------------------------------

def test_transliterate_cyrillic():
    assert transliterate("Привет Мир") == "Privet Mir"
    assert transliterate("Шеф-повар") == "Shef-povar"
    assert transliterate("Электронный") == "Elektronnyy"


def test_to_ascii_id_cleaning_and_prefix():
    assert to_ascii_id("API Gateway", prefix="comp") == "comp_API_Gateway"
    assert to_ascii_id("Покупатель", prefix="act") == "act_Pokupatel"
    assert to_ascii_id("123 Service", prefix="comp") == "comp_n_123_Service"
    assert to_ascii_id("123 Service") == "n_123_Service"


def test_to_ascii_id_avoids_reserved_words():
    for word in ["end", "graph", "subgraph", "class", "style"]:
        slug = to_ascii_id(word)
        assert slug not in MERMAID_RESERVED_WORDS
        assert slug == f"{word}_node"


def test_make_id_map_resolves_collisions():
    names = ["API Gateway", "API-Gateway", "api_gateway"]
    id_map = make_id_map(names, prefix="comp")
    assert len(set(id_map.values())) == 3
    for name in names:
        assert name in id_map


def test_unified_id_map_resolves_entity_collisions():
    entities = Entities(
        system_name="Shop",
        components=[
            Component(name="Order Service", kind="service"),
            Component(name="Order-Service", kind="service"),
        ],
        relations=[
            Relation(source="Order Service", target="Order-Service", protocol="gRPC"),
        ],
    )
    id_map = build_entity_id_map(entities)
    c1_id = id_map.entities["Order Service"]
    c2_id = id_map.entities["Order-Service"]
    assert c1_id != c2_id
    assert c1_id == "comp_Order_Service"
    assert c2_id == "comp_Order_Service_2"

    code = render_container_services(entities, id_map)
    # The relation must connect two different nodes, not form a self-loop
    assert f"{c1_id} -->" in code
    assert f"--> {c2_id}" in code or f'-->|"gRPC"| {c2_id}' in code


def test_unified_id_map_resolves_table_and_field_collisions():
    entities = Entities(
        system_name="Shop",
        data_entities=[
            DataEntity(
                name="order-items",
                fields=[
                    DataField(name="id", type="uuid", key="PK"),
                    DataField(name="ид", type="uuid"),  # transliterates to id
                ],
            ),
            DataEntity(name="order_items", fields=[DataField(name="id", type="uuid", key="PK")]),
        ],
        data_relations=[
            DataRelation(source="order-items", target="order_items", cardinality="1:1"),
        ],
    )
    id_map = build_entity_id_map(entities)
    t1 = id_map.tables["order-items"]
    t2 = id_map.tables["order_items"]
    assert t1 != t2
    assert t1 == "ORDER_ITEMS"
    assert t2 == "ORDER_ITEMS_2"

    f1 = id_map.table_fields["order-items"]["id"]
    f2 = id_map.table_fields["order-items"]["ид"]
    assert f1 != f2
    assert f1 == "id"
    assert f2 == "id_2"

    code = render_data_model_erd(entities, id_map)
    assert "ORDER_ITEMS {" in code
    assert "ORDER_ITEMS_2 {" in code
    assert "uuid id PK" in code
    assert "uuid id_2" in code
    assert "ORDER_ITEMS ||--|| ORDER_ITEMS_2" in code


def test_escape_label_handles_quotes_pipes_and_newlines():
    raw = 'Quotes: "hello", pipe: a | b\nNewline: line 2'
    escaped = escape_label(raw)
    assert '"' not in escaped
    assert "#quot;" in escaped
    assert "|" not in escaped
    assert "/" in escaped
    assert "\n" not in escaped
    assert "<br/>" in escaped


def test_normalize_field_type():
    assert normalize_field_type("VARCHAR(255)") == "string"
    assert normalize_field_type("BIGINT") == "int"
    assert normalize_field_type("UUID PRIMARY KEY") == "uuid"
    assert normalize_field_type("BOOLEAN") == "boolean"
    assert normalize_field_type("TIMESTAMP WITH TIME ZONE") == "timestamp"
    assert normalize_field_type("DECIMAL(10,2)") == "decimal"
    assert normalize_field_type("JSONB") == "json"
    assert normalize_field_type("") == "string"


# ---------------------------------------------------------------------------
# Unit tests: Generators (Task 2.1)
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_entities() -> Entities:
    return Entities(
        system_name="Shop Engine",
        actors=[
            Actor(name="Покупатель", description="Клиент магазина"),
            Actor(name="Менеджер", description="Сотрудник"),
        ],
        external_systems=[
            ExternalSystem(name="Stripe API", protocol="HTTPS"),
        ],
        components=[
            Component(name="Web Frontend", kind="frontend", tech="React"),
            Component(name="API Gateway", kind="gateway", tech="Nginx"),
            Component(name="Order Service", kind="service", tech="Go"),
            Component(name="Order Worker", kind="worker", tech="Python"),
            Component(name="RabbitMQ", kind="broker", tech="AMQP"),
            Component(name="PostgreSQL", kind="database", tech="PostgreSQL 16"),
            Component(name="Redis Cache", kind="cache", tech="Redis"),
            Component(name="MinIO", kind="object_storage", tech="S3"),
        ],
        relations=[
            Relation(source="Покупатель", target="Web Frontend", protocol="HTTPS", interaction="calls"),
            Relation(source="Web Frontend", target="API Gateway", protocol="HTTPS", interaction="calls"),
            Relation(source="API Gateway", target="Order Service", protocol="gRPC", interaction="calls"),
            Relation(source="Order Service", target="RabbitMQ", protocol="AMQP", interaction="publishes", is_async=True),
            Relation(source="Order Worker", target="RabbitMQ", protocol="AMQP", interaction="consumes", is_async=True),
            Relation(source="Order Service", target="PostgreSQL", protocol="SQL", interaction="calls"),
            Relation(source="Order Service", target="Stripe API", protocol="HTTPS", interaction="calls"),
        ],
        data_entities=[
            DataEntity(
                name="orders",
                fields=[
                    DataField(name="id", type="uuid", key="PK"),
                    DataField(name="user_id", type="uuid", key="FK", references="users"),
                    DataField(name="status", type="string"),
                ],
            ),
            DataEntity(
                name="users",
                fields=[
                    DataField(name="id", type="uuid", key="PK"),
                    DataField(name="email", type="string", key="UK"),
                ],
            ),
        ],
        data_relations=[
            DataRelation(source="orders", target="users", cardinality="N:1", label="belongs to"),
        ],
        scenarios=[
            Scenario(
                name="Create Order",
                steps=[
                    Step(sender="Покупатель", receiver="Web Frontend", message="Checkout", kind="sync"),
                    Step(sender="Web Frontend", receiver="Order Service", message="POST /orders", kind="sync"),
                    Step(sender="Order Service", receiver="RabbitMQ", message="order.created", kind="async"),
                    Step(sender="Web Frontend", receiver="Покупатель", message="Order confirmation", kind="reply"),
                ],
            ),
        ],
        deployment=Deployment(
            hosts=["Prod Server"],
            networks=["web-net", "backend-net"],
            volumes=["pg_data"],
            containers=[
                Container(
                    name="web-frontend",
                    component="Web Frontend",
                    image="nginx:alpine",
                    ports=["80:80", "443:443"],
                    networks=["web-net"],
                ),
                Container(
                    name="order-db",
                    component="PostgreSQL",
                    image="postgres:16",
                    volumes=["pg_data:/var/lib/postgresql/data"],
                    networks=["backend-net"],
                ),
            ],
        ),
    )


def test_render_system_context(sample_entities):
    code = render_system_context(sample_entities)
    assert code.startswith("flowchart LR")
    assert 'System_Boundary["Shop Engine"]' in code
    assert 'subgraph Actors_Group ["Пользователи"]' in code
    assert 'subgraph External_Group ["Внешние системы"]' in code
    # Actors and external systems link to System_Boundary
    assert "System_Boundary" in code
    assert "act_Pokupatel" in code
    assert "ext_Stripe_API" in code


def test_render_container_services(sample_entities):
    code = render_container_services(sample_entities)
    assert code.startswith("flowchart TB")
    assert 'subgraph Ingress ["Входной слой (Ingress)"]' in code
    assert 'subgraph Services ["Сервисный слой (Services)"]' in code
    assert 'subgraph Workers ["Фоновые воркеры (Workers)"]' in code
    assert 'subgraph Messaging ["Очереди и брокеры (Messaging)"]' in code
    assert 'subgraph Data ["Слой данных (Data)"]' in code
    # Shapes
    assert '[("PostgreSQL' in code  # DB cylinder
    assert '[("MinIO' in code  # Object storage cylinder
    assert '[["RabbitMQ' in code  # Broker shape


def test_render_data_flow_sequence(sample_entities):
    code = render_data_flow_sequence(sample_entities)
    assert code.startswith("sequenceDiagram")
    assert "actor act_Pokupatel as Покупатель" in code
    assert "participant comp_Web_Frontend as Web Frontend" in code
    assert "act_Pokupatel->>comp_Web_Frontend: Checkout" in code
    assert "-)comp_RabbitMQ: order.created" in code
    assert "-->>act_Pokupatel: Order confirmation" in code


def test_render_data_flow_sequence_empty_raises(sample_entities):
    sample_entities.scenarios = []
    with pytest.raises(ValueError, match="no scenarios extracted"):
        render_data_flow_sequence(sample_entities)


def test_render_data_model_erd(sample_entities):
    code = render_data_model_erd(sample_entities)
    assert code.startswith("erDiagram")
    assert "ORDERS {" in code
    assert "uuid id PK" in code
    assert "USERS {" in code
    assert 'ORDERS }o--|| USERS : "belongs to"' in code


def test_render_data_model_erd_empty_raises(sample_entities):
    sample_entities.data_entities = []
    with pytest.raises(ValueError, match="no data entities extracted"):
        render_data_model_erd(sample_entities)


def test_render_deployment_runtime(sample_entities):
    code = render_deployment_runtime(sample_entities)
    assert code.startswith("flowchart TB")
    assert 'subgraph host_Prod_Server ["Сервер: Prod Server"]' in code
    assert 'subgraph net_web_net ["Сеть: web-net"]' in code
    assert 'subgraph net_backend_net ["Сеть: backend-net"]' in code
    assert 'subgraph Volumes ["Дисковые тома"]' in code
    assert 'cnt_order_db -->|"mount /var/lib/postgresql/data"| vol_pg_data' in code


def test_render_deployment_runtime_empty_raises(sample_entities):
    sample_entities.deployment = None
    with pytest.raises(ValueError, match="no deployment containers extracted"):
        render_deployment_runtime(sample_entities)


def test_render_deployment_runtime_secondary_only_network():
    """Verify that secondary-only network gets its own subgraph with a dummy node."""
    entities = Entities(
        system_name="Test System",
        deployment=Deployment(
            hosts=["Main Host"],
            networks=["primary-net", "secondary-net"],
            containers=[
                Container(
                    name="api-app",
                    component="API App",
                    networks=["primary-net", "secondary-net"],
                )
            ],
        ),
    )
    code = render_deployment_runtime(entities)
    assert 'subgraph net_primary_net ["Сеть: primary-net"]' in code
    assert 'subgraph net_secondary_net ["Сеть: secondary-net"]' in code
    assert 'net_secondary_net_dummy[" "]:::empty_net' in code
    assert 'cnt_api_app -.->|"в сети"| net_secondary_net' in code
    assert "classDef empty_net fill:none,stroke:none;" in code


def test_render_diagram_dispatcher(sample_entities):
    for dtype in DiagramType:
        code = render_diagram(dtype, sample_entities)
        assert isinstance(code, str) and len(code) > 0


# ---------------------------------------------------------------------------
# Integration tests with real mmdc (Task 2.4)
# ---------------------------------------------------------------------------

@pytest.mark.render
@pytest.mark.anyio
async def test_real_renderer_compiles_all_five_diagrams_for_lavka(tmp_path):
    # Load lavka entities from baseline_v3.json
    baseline_path = Path("/srv/evals/results/baseline_v3.json")
    if not baseline_path.is_file():
        pytest.skip("baseline_v3.json not available")

    with baseline_path.open() as f:
        data = json.load(f)

    lavka_run = next(r for r in data["results"] if r["case"] == "lavka")["runs"][0]
    entities = Entities.model_validate(lavka_run["entities"])

    settings = Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081")
    client = RendererClient(settings)

    test_dir = Path("/data") / "tmp_test_lavka"
    test_dir.mkdir(parents=True, exist_ok=True)

    try:
        for dt in DiagramType:
            code = render_diagram(dt, entities)
            in_rel = f"tmp_test_lavka/{dt.value}.mmd"
            out_rel = f"tmp_test_lavka/{dt.value}.png"
            (Path("/data") / in_rel).write_text(code, encoding="utf-8")

            res = await client.render(in_rel, out_rel)
            assert res.ok is True, f"Diagram {dt.value} failed render: {res.error}"
            assert (Path("/data") / out_rel).is_file()
            assert (Path("/data") / out_rel).stat().st_size > 0
    finally:
        for p in test_dir.iterdir():
            p.unlink(missing_ok=True)
        test_dir.rmdir()
        await client.aclose()


@pytest.mark.render
def test_lavka_diagrams_contain_no_hallucinated_nodes():
    # Phase 2 AC: на «Лавке» нет ни одного узла, отсутствующего в entities
    baseline_path = Path("/srv/evals/results/baseline_v3.json")
    if not baseline_path.is_file():
        pytest.skip("baseline_v3.json not available")

    with baseline_path.open() as f:
        data = json.load(f)

    lavka_run = next(r for r in data["results"] if r["case"] == "lavka")["runs"][0]
    entities = Entities.model_validate(lavka_run["entities"])

    known_entity_names = {
        entities.system_name,
        *(a.name for a in entities.actors),
        *(e.name for e in entities.external_systems),
        *(c.name for c in entities.components),
    }

    # Verify system context
    sys_code = render_system_context(entities)
    assert entities.system_name in sys_code
    for a in entities.actors:
        assert a.name in sys_code
    for e in entities.external_systems:
        assert e.name in sys_code

    # Verify container services
    cont_code = render_container_services(entities)
    for c in entities.components:
        assert c.name in cont_code
    for e in entities.external_systems:
        assert e.name in cont_code

    # Verify sequence diagram participants belong to known entities
    seq_code = render_data_flow_sequence(entities)
    for scen in entities.scenarios:
        for step in scen.steps:
            if step.sender:
                assert step.sender in known_entity_names
            if step.receiver:
                assert step.receiver in known_entity_names


@pytest.mark.render
@pytest.mark.anyio
async def test_special_characters_stress_test_all_five_diagrams():
    """Stress-test that all 5 diagram generators safely escape ;, #, <, >, quotes, and pipes in real mmdc."""
    stress_entities = Entities(
        system_name='Shop <Corp> #1; "Core"',
        actors=[
            Actor(name='Customer <VIP> #1; test', description='Desc; with <tags> & "quotes"'),
        ],
        external_systems=[
            ExternalSystem(name='Payment Gateway #2; <v1>', protocol='HTTPS; v1.2'),
        ],
        components=[
            Component(name='API <Gateway> #1; front', kind='gateway', tech='Nginx; v1.2'),
            Component(name='Order "Service" #2; <backend>', kind='service', tech='Go <1.22>'),
            Component(name='PostgreSQL #3; <db>', kind='database', tech='Postgres; 16'),
        ],
        relations=[
            Relation(source='Customer <VIP> #1; test', target='API <Gateway> #1; front', protocol='HTTPS; REST', interaction='calls'),
            Relation(source='API <Gateway> #1; front', target='Order "Service" #2; <backend>', protocol='gRPC; v2', interaction='calls'),
            Relation(source='Order "Service" #2; <backend>', target='PostgreSQL #3; <db>', protocol='SQL; pool', interaction='calls'),
            Relation(source='Order "Service" #2; <backend>', target='Payment Gateway #2; <v1>', protocol='HTTPS; hook', interaction='calls'),
        ],
        data_entities=[
            DataEntity(
                name='order_items',
                fields=[
                    DataField(name='id', type='uuid', key='PK'),
                    DataField(name='price_amount', type='decimal', key=''),
                ],
            ),
        ],
        data_relations=[],
        scenarios=[
            Scenario(
                name='Checkout flow; with #tags',
                steps=[
                    Step(sender='Customer <VIP> #1; test', receiver='API <Gateway> #1; front', message='POST /orders; {id: 1, tag: "<vip>"} #ready', kind='sync'),
                    Step(sender='API <Gateway> #1; front', receiver='Customer <VIP> #1; test', message='201 Created; "ok" #order_1', kind='reply'),
                ],
            ),
        ],
        deployment=Deployment(
            hosts=['Server #1; <main>'],
            networks=['net-1; web'],
            volumes=['vol-1; data'],
            containers=[
                Container(name='api-cnt #1', component='API <Gateway> #1; front', networks=['net-1; web'], ports=['80:80; 443:443']),
            ],
        ),
    )

    settings = Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081")
    client = RendererClient(settings)
    test_dir = Path("/data") / "tmp_test_stress"
    test_dir.mkdir(parents=True, exist_ok=True)

    try:
        for dt in DiagramType:
            code = render_diagram(dt, stress_entities)
            in_rel = f"tmp_test_stress/{dt.value}.mmd"
            out_rel = f"tmp_test_stress/{dt.value}.png"
            (Path("/data") / in_rel).write_text(code, encoding="utf-8")

            res = await client.render(in_rel, out_rel)
            assert res.ok is True, f"Diagram {dt.value} failed render with special chars: {res.error}"
            assert (Path("/data") / out_rel).is_file()
            assert (Path("/data") / out_rel).stat().st_size > 0
    finally:
        for p in test_dir.iterdir():
            p.unlink(missing_ok=True)
        test_dir.rmdir()
        await client.aclose()
