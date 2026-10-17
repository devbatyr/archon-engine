from __future__ import annotations

import json
from pathlib import Path
import re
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


def test_container_services_sanitizes_tech_labels_and_truncates_edge_descriptions():
    entities = Entities(
        system_name="Shop",
        components=[
            Component(name="RabbitMQ", kind="broker", tech="RabbitMQ"),
            Component(name="PostgreSQL 16", kind="database", tech="PostgreSQL 16"),
            Component(name="Service A", kind="service", tech="Not specified"),
            Component(name="Service B", kind="service", tech="unknown"),
            Component(name="Order Service", kind="service", tech="Go 1.22"),
        ],
        relations=[
            Relation(
                source="Order Service",
                target="RabbitMQ",
                protocol="AMQP",
                description="This is a very long edge description that definitely exceeds forty characters in total length",
            )
        ],
    )
    code = render_container_services(entities)
    # Tech matching name should NOT be duplicated
    assert "RabbitMQ<br/>(RabbitMQ)" not in code
    assert 'comp_RabbitMQ[["RabbitMQ"]]' in code
    assert "PostgreSQL 16<br/>(PostgreSQL 16)" not in code
    assert 'comp_PostgreSQL_16[("PostgreSQL 16")]' in code

    # Placeholder tech should be omitted
    assert "Not specified" not in code
    assert 'comp_Service_A["Service A"]' in code
    assert "unknown" not in code
    assert 'comp_Service_B["Service B"]' in code

    # Non-matching real tech should be preserved
    assert "Order Service<br/>(Go 1.22)" in code

    # Phase 7.3: protocol and a short description (<= 24 chars, cut at a word, "…"); never "..." in labels
    assert "This is a very long edge description that definitely exceeds forty characters in total length" not in code
    assert "AMQP / This is a very long…" in code
    assert "..." not in code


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


def extract_diagram_node_ids(dtype: DiagramType, code: str) -> set[str]:
    """Parse node, participant, and table IDs from generated Mermaid diagram code."""
    nodes = set()
    for line in code.splitlines():
        line = line.strip()
        if not line or line.startswith("%%") or line.startswith("classDef") or line.startswith("direction"):
            continue
        if dtype in (DiagramType.system_context, DiagramType.container_services, DiagramType.deployment_runtime):
            if line.startswith("flowchart") or line == "end":
                continue
            m_sub = re.match(r"^subgraph\s+([A-Za-z0-9_]+)", line)
            if m_sub:
                nodes.add(m_sub.group(1))
                continue
            m_edge = re.match(r"^([A-Za-z0-9_]+)\s*(?:-->|-\.->)(?:\|.*?\|\s*)?([A-Za-z0-9_]+)", line)
            if m_edge:
                nodes.add(m_edge.group(1))
                nodes.add(m_edge.group(2))
                continue
            m_node = re.match(r"^([A-Za-z0-9_]+)(?:\[|\[\(|\[\[)", line)
            if m_node:
                nodes.add(m_node.group(1))
                continue
        elif dtype == DiagramType.data_flow_sequence:
            if line.startswith("sequenceDiagram"):
                continue
            m_part = re.match(r"^(?:actor|participant)\s+([A-Za-z0-9_]+)", line)
            if m_part:
                nodes.add(m_part.group(1))
                continue
            m_msg = re.match(r"^([A-Za-z0-9_]+)\s*(?:->>|-->>|-\))\s*([A-Za-z0-9_]+):", line)
            if m_msg:
                nodes.add(m_msg.group(1))
                nodes.add(m_msg.group(2))
                continue
        elif dtype == DiagramType.data_model_erd:
            if line.startswith("erDiagram") or line == "}":
                continue
            m_tbl = re.match(r"^([A-Za-z0-9_]+)\s*\{", line)
            if m_tbl:
                nodes.add(m_tbl.group(1))
                continue
            m_rel = re.match(r"^([A-Za-z0-9_]+)\s*(?:\|\||\}\||\}o|\|o).*?(?:\|\||\|\{|o\{|o\|)\s*([A-Za-z0-9_]+)\s*:", line)
            if m_rel:
                nodes.add(m_rel.group(1))
                nodes.add(m_rel.group(2))
                continue
    return nodes


def test_baseline_v3_strict_node_containment_all_105_diagrams():
    """REVIEW-2.7 AC verification: zero nodes outside entities across all 105 diagrams in baseline_v3."""
    baseline_path = Path("/srv/evals/results/baseline_v3.json")
    if not baseline_path.is_file():
        pytest.skip("baseline_v3.json not available")

    with baseline_path.open() as f:
        data = json.load(f)

    total_diagrams = 0
    for item in data["results"]:
        case_name = item.get("case")
        for run_idx, run in enumerate(item.get("runs", [])):
            ent_dict = run.get("entities")
            if not ent_dict:
                continue
            entities = Entities.model_validate(ent_dict)
            id_map = build_entity_id_map(entities)

            for dt in DiagramType:
                code = render_diagram(dt, entities, id_map)
                found_nodes = extract_diagram_node_ids(dt, code)

                if dt == DiagramType.system_context:
                    allowed = set(id_map.entities.values()) | {id_map.sys_id, "Actors_Group", "External_Group"}
                elif dt == DiagramType.container_services:
                    allowed = set(id_map.entities.values()) | {"External", "Ingress", "Services", "Workers", "Messaging", "Data"}
                elif dt == DiagramType.data_flow_sequence:
                    allowed = set(id_map.entities.values())
                elif dt == DiagramType.data_model_erd:
                    allowed = set(id_map.tables.values())
                elif dt == DiagramType.deployment_runtime:
                    allowed = (
                        set(id_map.hosts.values())
                        | set(id_map.networks.values())
                        | {f"{nid}_dummy" for nid in id_map.networks.values()}
                        | set(id_map.containers.values())
                        | set(id_map.volumes.values())
                        | {"Volumes"}
                    )

                unexpected = found_nodes - allowed
                assert not unexpected, f"Unexpected node IDs in {case_name} run {run_idx} {dt.value}: {unexpected}"
                total_diagrams += 1

    assert total_diagrams == 105, f"Expected 105 diagrams checked, got {total_diagrams}"


@pytest.mark.render
@pytest.mark.anyio
async def test_baseline_v3_real_render_all_105_diagrams():
    """REVIEW-2.7: Render all 105 diagrams from baseline_v3 through real headless mmdc sidecar."""
    baseline_path = Path("/srv/evals/results/baseline_v3.json")
    if not baseline_path.is_file():
        pytest.skip("baseline_v3.json not available")

    with baseline_path.open() as f:
        data = json.load(f)

    settings = Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081")
    client = RendererClient(settings)

    test_dir = Path("/data") / "tmp_test_all_105"
    test_dir.mkdir(parents=True, exist_ok=True)

    total_diagrams = 0
    try:
        for item in data["results"]:
            case_name = item.get("case")
            for run_idx, run in enumerate(item.get("runs", [])):
                ent_dict = run.get("entities")
                if not ent_dict:
                    continue
                entities = Entities.model_validate(ent_dict)
                id_map = build_entity_id_map(entities)

                for dt in DiagramType:
                    code = render_diagram(dt, entities, id_map)
                    in_rel = f"tmp_test_all_105/{case_name}_{run_idx}_{dt.value}.mmd"
                    out_rel = f"tmp_test_all_105/{case_name}_{run_idx}_{dt.value}.png"
                    (Path("/data") / in_rel).write_text(code, encoding="utf-8")
                    res = await client.render(in_rel, out_rel)
                    assert res.ok is True, f"Render failed for {case_name} run {run_idx} {dt.value}: {res.error}"
                    assert (Path("/data") / out_rel).is_file()
                    assert (Path("/data") / out_rel).stat().st_size > 0
                    total_diagrams += 1

        assert total_diagrams == 105, f"Expected 105 diagrams rendered, got {total_diagrams}"
    finally:
        for p in test_dir.iterdir():
            p.unlink(missing_ok=True)
        test_dir.rmdir()
        await client.aclose()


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


def _png_size(path: Path) -> tuple[int, int]:
    b = path.read_bytes()
    assert b[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")


@pytest.mark.render
@pytest.mark.anyio
async def test_real_renderer_caps_png_size_and_renders_svg():
    """Phase 4.7: a huge diagram stays within Telegram-friendly limits; the same input renders as SVG."""
    client = RendererClient(Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081"))
    d = Path("/data") / "tmp_test_cap"
    d.mkdir(parents=True, exist_ok=True)
    try:
        wide = "flowchart LR\n" + "\n".join(f"  N{i}[Service number {i} with a long label] --> N{i + 1}" for i in range(40))
        tall = "flowchart TB\n" + "\n".join(f"  M{i}[Service number {i}] --> M{i + 1}" for i in range(70))
        for name, code in (("wide", wide), ("tall", tall)):
            (d / f"{name}.mmd").write_text(code, encoding="utf-8")
            res = await client.render(f"tmp_test_cap/{name}.mmd", f"tmp_test_cap/{name}.png")
            assert res.ok, res.error
            w, h = _png_size(d / f"{name}.png")
            assert w <= 2400 and h <= 4800, (name, w, h)
            assert max(w, h) > 1200, (name, w, h)  # downscaled, not destroyed
        res = await client.render("tmp_test_cap/wide.mmd", "tmp_test_cap/wide.svg")
        assert res.ok, res.error
        assert "<svg" in (d / "wide.svg").read_text(encoding="utf-8")[:2000]
    finally:
        import shutil

        shutil.rmtree(d, ignore_errors=True)
        await client.aclose()


@pytest.mark.render
@pytest.mark.anyio
async def test_real_renderer_draws_wide_flowchart_at_natural_width():
    """Phase 7.2: mermaid is not squeezed into an 800 px window; an 8-node LR chain keeps its natural width."""
    client = RendererClient(Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081"))
    d = Path("/data") / "tmp_test_natural"
    d.mkdir(parents=True, exist_ok=True)
    try:
        nodes = "\n".join(f'  N{i}["Service number {i} with a long label"]' for i in range(8))
        chain = "  " + " --> ".join(f"N{i}" for i in range(8))
        (d / "lr.mmd").write_text(f"flowchart LR\n{nodes}\n{chain}\n", encoding="utf-8")
        res = await client.render("tmp_test_natural/lr.mmd", "tmp_test_natural/lr.png")
        assert res.ok, res.error
        w, h = _png_size(d / "lr.png")
        assert 1600 < w <= 2400, (w, h)
        res = await client.render("tmp_test_natural/lr.mmd", "tmp_test_natural/lr.svg")
        assert res.ok, res.error
        assert 'width="100%"' not in (d / "lr.svg").read_text(encoding="utf-8")
    finally:
        import shutil

        shutil.rmtree(d, ignore_errors=True)
        await client.aclose()


# ---------------------------------------------------------------- phase 7.3: short edge labels in container_services
def _edge_labels(code: str) -> list[str]:
    return re.findall(r'\|"([^"]*)"\|', code)


def test_short_text_and_short_protocol_rules():
    from app.render.utils import short_protocol, short_text

    assert short_protocol("gRPC/REST, gRPC") == "gRPC/REST"
    assert short_protocol("HTTPS") == "HTTPS" and short_protocol("") == ""
    assert short_text("Отправка заказов и просмотр каталога") == "Отправка заказов и…"
    assert short_text("Публикация события; Повтор при сбое") == "Публикация события"
    assert short_text("Abc, def, ghi, jkl, mno, pqr", 12) == "Abc, def…"  # trailing punctuation dropped before "…"
    assert short_text("Короткое описание") == "Короткое описание"  # within the limit: as is
    assert short_text("") == ""
    assert all(len(short_text(t)) <= 25 and not short_text(t).endswith("...") for t in ["x " * 40, "слово " * 30])


def _chain(n: int, protocol: str, description: str, interaction: str = "calls") -> Entities:
    comps = [Component(name=f"S{i}", kind="service", tech="") for i in range(n + 1)]
    rels = [
        Relation(source=f"S{i}", target=f"S{i + 1}", protocol=protocol, description=description, is_async=False, interaction=interaction)
        for i in range(n)
    ]
    return Entities(system_name="Shop", components=comps, relations=rels)


def test_nine_relations_get_no_description_in_labels():
    labels = _edge_labels(render_container_services(_chain(9, protocol="HTTP", description="Отправка заказов и просмотр каталога")))
    assert len(labels) == 9 and all(" / " not in lbl for lbl in labels) and all(lbl == "HTTP" for lbl in labels)


def test_few_relations_show_protocol_and_short_description():
    labels = _edge_labels(render_container_services(_chain(3, protocol="HTTPS", description="Отправка заказов и просмотр каталога")))
    assert labels == ["HTTPS / Отправка заказов и…"] * 3


def test_protocol_list_is_shortened_to_its_first_item():
    labels = _edge_labels(render_container_services(_chain(2, protocol="gRPC/REST, gRPC", description="")))
    assert labels == ["gRPC/REST"] * 2


def test_multi_sentence_description_uses_first_sentence_few_relations():
    ent = _chain(2, protocol="AMQP", description="Публикация события; Повтор при сбое")
    assert _edge_labels(render_container_services(ent)) == ["AMQP / Публикация события"] * 2


def test_interaction_is_never_in_edge_label():
    labels = _edge_labels(render_container_services(_chain(2, protocol="HTTPS", description="", interaction="webhook")))
    assert labels == ["HTTPS"] * 2


def test_empty_label_gives_plain_arrow():
    code = render_container_services(_chain(2, protocol="", description="", interaction=""))
    assert code.count("comp_S0 --> comp_S1") == 1 and _edge_labels(code) == []


@pytest.mark.render
@pytest.mark.anyio
async def test_real_renderer_wraps_long_sequence_message():
    """Phase 7.4: a 200-char message between two participants wraps instead of stretching the diagram to ~2300 px."""
    client = RendererClient(Settings(data_dir=Path("/data"), renderer_url="http://renderer:8081"))
    d = Path("/data") / "tmp_test_wrap"
    d.mkdir(parents=True, exist_ok=True)
    try:
        msg = " ".join(["word"] * 40)  # 199 chars, words separated by spaces
        (d / "seq.mmd").write_text(f"sequenceDiagram\n  participant A\n  participant B\n  A->>B: {msg}\n", encoding="utf-8")
        res = await client.render("tmp_test_wrap/seq.mmd", "tmp_test_wrap/seq.png")
        assert res.ok, res.error
        w, h = _png_size(d / "seq.png")
        print(f"sequence message width: {w}x{h}")
        assert w < 1600, (w, h)
    finally:
        import shutil

        shutil.rmtree(d, ignore_errors=True)
        await client.aclose()


# ---------------------------------------------------------------- phase 7.5: no noise in labels
def test_clean_tech_removes_parenthesised_notes():
    from app.render.utils import clean_tech

    assert clean_tech("Python (implied)") == "Python"
    assert clean_tech("PostgreSQL 16 (Patroni, PgBouncer)") == "PostgreSQL 16"
    assert clean_tech("(implied)") == ""
    assert clean_tech("Node.js (LTS (v20))") == "Node.js"  # nested notes, removed in passes
    assert clean_tech("Go   1.22") == "Go 1.22" and clean_tech("") == ""


def test_container_node_tech_note_is_not_shown():
    entities = Entities(
        system_name="Shop",
        components=[Component(name="Payment Worker", kind="worker", tech="Python (implied)")],
        deployment=Deployment(containers=[Container(name="payment-worker", component="Payment Worker", image="x:1")]),
    )
    code = render_container_services(entities)
    assert 'comp_Payment_Worker["Payment Worker<br/>(Python)"]' in code
    assert "implied" not in code

    entities.components[0].tech = "(implied)"
    code = render_container_services(entities)
    assert 'comp_Payment_Worker["Payment Worker"]' in code and "<br/>" not in code


def test_system_context_protocol_equal_to_interaction_is_shown_once():
    from app.models import Actor, ExternalSystem

    entities = Entities(
        system_name="Shop",
        actors=[Actor(name="Merchant", description="")],
        external_systems=[ExternalSystem(name="Partner", description="", protocol="")],
        relations=[Relation(source="Merchant", target="Partner", protocol="Webhook", description="", is_async=False, interaction="webhook")],
    )
    code = render_system_context(entities)
    assert '|"Webhook"|' in code
    assert "Webhook / webhook" not in code


def test_system_context_aggregated_protocols_are_unique_and_counted():
    from app.models import Actor, ExternalSystem

    protocols = ["FIX/FAST, FIX 4.4 over SSL/TLS", "HTTPS", "https", "gRPC", "AMQP"]
    entities = Entities(
        system_name="Shop",
        actors=[Actor(name="Merchant", description="")],
        external_systems=[ExternalSystem(name="Partner", description="", protocol="")],
        relations=[Relation(source="Merchant", target="Partner", protocol=p, description="", is_async=False, interaction="calls") for p in protocols],
    )
    code = render_system_context(entities)
    assert '|"FIX/FAST, HTTPS +2"|' in code
    # a single protocol stays as it is, two stay without a counter
    entities.relations = entities.relations[:2]
    assert '|"FIX/FAST, HTTPS"|' in render_system_context(entities)
