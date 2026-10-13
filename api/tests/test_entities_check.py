from __future__ import annotations

from app.entities_check import repair_entities_deterministic, resolve_kind, validate_entities
from app.models import (
    Actor,
    Component,
    Container,
    DataEntity,
    DataField,
    DataRelation,
    Deployment,
    Entities,
    ExternalSystem,
    Relation,
    Scenario,
    Step,
)


def make_valid_entities() -> Entities:
    return Entities(
        system_name="Shop",
        summary="Online store",
        actors=[Actor(name="Customer")],
        external_systems=[ExternalSystem(name="Stripe")],
        components=[
            Component(name="API Gateway", kind="gateway", tech="Nginx"),
            Component(name="Order Service", kind="service", tech="Python"),
            Component(name="PostgreSQL", kind="database", tech="PostgreSQL 16"),
        ],
        relations=[
            Relation(source="Customer", target="API Gateway"),
            Relation(source="API Gateway", target="Order Service"),
            Relation(source="Order Service", target="PostgreSQL"),
            Relation(source="Order Service", target="Stripe"),
        ],
        data_entities=[
            DataEntity(
                name="orders",
                fields=[
                    DataField(name="id", type="uuid", key="PK"),
                    DataField(name="customer_id", type="uuid", key="FK"),
                ],
            ),
            DataEntity(name="customers", fields=[DataField(name="id", type="uuid", key="PK")]),
        ],
        data_relations=[
            DataRelation(source="customers", target="orders", cardinality="1:N"),
        ],
        scenarios=[
            Scenario(
                name="Checkout",
                steps=[
                    Step(sender="Customer", receiver="API Gateway", message="POST /order"),
                    Step(sender="API Gateway", receiver="Order Service", message="Forward order"),
                ],
            )
        ],
        deployment=Deployment(
            hosts=["srv1"],
            containers=[
                Container(name="gateway", component="API Gateway", networks=["frontend-net"]),
                Container(name="order-app", component="Order Service", networks=["frontend-net", "backend-net"]),
            ],
            networks=["frontend-net", "backend-net"],
            volumes=[],
        ),
    )


def test_valid_entities_pass_validation():
    entities = make_valid_entities()
    res = validate_entities(entities)
    assert res.is_valid
    assert len(res.errors) == 0
    assert len(res.warnings) == 0


def test_mandatory_components_empty_returns_error():
    entities = make_valid_entities()
    entities.components = []
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("components' is empty" in e.message for e in res.errors)


def test_mandatory_relations_empty_returns_error():
    entities = make_valid_entities()
    entities.relations = []
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("relations' is empty" in e.message for e in res.errors)


def test_mandatory_actors_empty_returns_warning():
    entities = make_valid_entities()
    entities.actors = []
    # adjust relations to remove Customer
    entities.relations = [r for r in entities.relations if r.source != "Customer" and r.target != "Customer"]
    entities.scenarios = []
    res = validate_entities(entities)
    assert res.is_valid  # actors empty is a warning, not an error
    assert any("actors' is empty" in w.message for w in res.warnings)


def test_relation_endpoints_missing_returns_error():
    entities = make_valid_entities()
    entities.relations.append(Relation(source="Ghost", target="API Gateway"))
    entities.relations.append(Relation(source="API Gateway", target="Phantom"))
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("Ghost" in e.message for e in res.errors)
    assert any("Phantom" in e.message for e in res.errors)


def test_scenario_step_endpoints_missing_returns_error():
    entities = make_valid_entities()
    entities.scenarios[0].steps.append(Step(sender="Unknown", receiver="API Gateway", message="test"))
    entities.scenarios[0].steps.append(Step(sender="Customer", receiver="UnknownRecv", message="test"))
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("Unknown" in e.message for e in res.errors)
    assert any("UnknownRecv" in e.message for e in res.errors)


def test_component_kind_keyword_database_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="User DB", kind="service", tech="PostgreSQL"))
    res = validate_entities(entities)
    assert res.is_valid  # REVIEW-1d.1: kind suggestions are warnings, not errors
    assert any("User DB" in w.message and "database" in w.message for w in res.warnings)


def test_component_kind_keyword_broker_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="Events", kind="service", tech="RabbitMQ"))
    res = validate_entities(entities)
    assert res.is_valid
    assert any("Events" in w.message and "broker" in w.message for w in res.warnings)


def test_component_kind_keyword_cache_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="Session Store", kind="service", tech="Redis"))
    res = validate_entities(entities)
    assert res.is_valid
    assert any("Session Store" in w.message and "cache" in w.message for w in res.warnings)


def test_component_kind_keyword_object_storage_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="Media Store", kind="service", tech="MinIO"))
    res = validate_entities(entities)
    assert res.is_valid
    assert any("Media Store" in w.message and "object_storage" in w.message for w in res.warnings)


def test_component_kind_keyword_gateway_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="Proxy", kind="service", tech="Nginx"))
    res = validate_entities(entities)
    assert res.is_valid
    assert any("Proxy" in w.message and "gateway" in w.message for w in res.warnings)


def test_component_kind_keyword_frontend_mismatch():
    entities = make_valid_entities()
    entities.components.append(Component(name="Web App", kind="service", tech="React SPA"))
    res = validate_entities(entities)
    assert res.is_valid
    assert any("Web App" in w.message and "frontend" in w.message for w in res.warnings)


def test_external_system_duplicated_in_components_returns_error():
    entities = make_valid_entities()
    entities.components.append(Component(name="Stripe", kind="service", tech="REST API"))
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("Stripe' is duplicated" in e.message for e in res.errors)


def test_container_name_equals_network_name_returns_error():
    entities = make_valid_entities()
    entities.deployment.containers.append(
        Container(name="frontend-net", component="API Gateway", networks=["frontend-net"])
    )
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("frontend-net' collides with network" in e.message for e in res.errors)


def test_container_missing_network_when_networks_exist_returns_error():
    entities = make_valid_entities()
    entities.deployment.containers.append(
        Container(name="isolated-worker", component="Order Service", networks=[])
    )
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("isolated-worker' has no network assigned" in e.message for e in res.errors)


def test_data_relation_endpoints_missing_returns_error():
    entities = make_valid_entities()
    entities.data_relations.append(DataRelation(source="ghost_table", target="orders"))
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("ghost_table" in e.message for e in res.errors)


def test_data_table_fk_missing_data_relation_returns_error():
    entities = make_valid_entities()
    entities.data_entities.append(
        DataEntity(
            name="payments",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="order_id", type="uuid", key="FK"),
            ],
        )
    )
    # payments is not connected in data_relations
    res = validate_entities(entities)
    assert not res.is_valid
    assert any("payments" in e.message and "order_id" in e.message for e in res.errors)


def test_deterministic_repair_corrects_component_kinds():
    entities = make_valid_entities()
    entities.components = [
        Component(name="PostgreSQL", kind="service", tech="PostgreSQL 16"),
        Component(name="RabbitMQ", kind="service", tech="RabbitMQ"),
        Component(name="Redis", kind="service", tech="Redis"),
        Component(name="MinIO", kind="service", tech="MinIO"),
        Component(name="Nginx", kind="service", tech="Nginx"),
        Component(name="React SPA", kind="service", tech="React"),
    ]
    repaired = repair_entities_deterministic(entities)
    kind_map = {c.name: c.kind for c in repaired.components}
    assert kind_map["PostgreSQL"] == "database"
    assert kind_map["RabbitMQ"] == "broker"
    assert kind_map["Redis"] == "cache"
    assert kind_map["MinIO"] == "object_storage"
    assert kind_map["Nginx"] == "gateway"
    assert kind_map["React SPA"] == "frontend"


def test_deterministic_repair_removes_duplicate_external_systems():
    entities = make_valid_entities()
    entities.components.append(Component(name="Stripe", kind="service", tech="Payments API"))
    assert any(c.name == "Stripe" for c in entities.components)
    repaired = repair_entities_deterministic(entities)
    assert not any(c.name == "Stripe" for c in repaired.components)


def test_deterministic_repair_removes_dangling_relations_and_steps():
    entities = make_valid_entities()
    entities.relations.append(Relation(source="Ghost", target="API Gateway"))
    entities.scenarios[0].steps.append(Step(sender="Customer", receiver="Ghost", message="ping"))
    entities.data_relations.append(DataRelation(source="ghost_table", target="orders"))
    warnings: list[str] = []
    repaired = repair_entities_deterministic(entities, warnings)
    assert not any(r.source == "Ghost" for r in repaired.relations)
    assert not any(s.receiver == "Ghost" for s in repaired.scenarios[0].steps)
    assert not any(dr.source == "ghost_table" for dr in repaired.data_relations)
    assert any("entities: dropped 1 dangling relations: Ghost->API Gateway" in w for w in warnings)
    assert any("entities: dropped 1 dangling scenario steps: Customer->Ghost in Checkout" in w for w in warnings)
    assert any("entities: dropped 1 dangling data relations: ghost_table->orders" in w for w in warnings)


def test_deterministic_repair_assigns_missing_network_and_resolves_collision():
    entities = make_valid_entities()
    entities.deployment.containers.append(
        Container(name="frontend-net", component="API Gateway", networks=[])
    )
    repaired = repair_entities_deterministic(entities)
    cnt = next(c for c in repaired.deployment.containers if "frontend-net" in c.name)
    assert cnt.name == "frontend-net-cnt"
    assert cnt.networks == ["frontend-net"]


def test_deterministic_repair_synthesizes_fk_data_relation():
    entities = make_valid_entities()
    entities.data_entities.append(
        DataEntity(
            name="order_items",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="order_id", type="uuid", key="FK"),
            ],
        )
    )
    repaired = repair_entities_deterministic(entities)
    rel = next((r for r in repaired.data_relations if r.target == "order_items"), None)
    assert rel is not None
    assert rel.source == "orders"


def test_deterministic_repair_normalizes_relation_directions():
    entities = make_valid_entities()
    entities.components.append(Component(name="RabbitMQ", kind="broker"))
    entities.components.append(Component(name="Payment Worker", kind="worker"))
    # Inverted consumes: worker connects to broker
    entities.relations.append(
        Relation(
            source="Payment Worker",
            target="RabbitMQ",
            interaction="consumes",
            is_async=True,
        )
    )
    # Correct publishes
    entities.relations.append(
        Relation(
            source="Order Service",
            target="RabbitMQ",
            interaction="publishes",
            is_async=True,
        )
    )
    repaired = repair_entities_deterministic(entities)
    consumes_rel = next(r for r in repaired.relations if r.interaction == "consumes")
    assert consumes_rel.source == "RabbitMQ"
    assert consumes_rel.target == "Payment Worker"

    publishes_rel = next(r for r in repaired.relations if r.interaction == "publishes")
    assert publishes_rel.source == "Order Service"
    assert publishes_rel.target == "RabbitMQ"


def test_consumes_non_broker_preserves_direction_and_warns():
    entities = make_valid_entities()
    # Relation between two services marked as 'consumes' but neither is a broker
    entities.relations.append(
        Relation(
            source="Order Service",
            target="API Gateway",
            interaction="consumes",
            is_async=False,
        )
    )
    warnings: list[str] = []
    repaired = repair_entities_deterministic(entities, warnings=warnings)
    rel = next(r for r in repaired.relations if r.interaction == "consumes")
    # Direction should NOT be flipped
    assert rel.source == "Order Service"
    assert rel.target == "API Gateway"
    assert any("target is not a broker; keeping original direction" in w for w in warnings)


def test_deterministic_repair_normalizes_data_relations_direction_and_cardinality():
    entities = make_valid_entities()
    # Inverted: orders -> customers (child -> parent, N:1)
    entities.data_relations = [
        DataRelation(source="orders", target="customers", cardinality="N:1"),
    ]
    repaired = repair_entities_deterministic(entities)
    assert len(repaired.data_relations) == 1
    rel = repaired.data_relations[0]
    assert rel.source == "customers"
    assert rel.target == "orders"
    assert rel.cardinality == "1:N"


def test_normalize_data_relations_preserves_one_to_one():
    entities = make_valid_entities()
    # Table invoices with FK to orders, but cardinality 1:1, inverted
    entities.data_entities.append(
        DataEntity(
            name="invoices",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="order_id", type="uuid", key="FK", references="orders"),
            ],
        )
    )
    entities.data_relations = [
        DataRelation(source="invoices", target="orders", cardinality="1:1"),
    ]
    repaired = repair_entities_deterministic(entities)
    rel = next(r for r in repaired.data_relations if r.target == "invoices")
    assert rel.source == "orders"
    assert rel.target == "invoices"
    assert rel.cardinality == "1:1"  # Preserved 1:1, not turned into 1:N!


def test_data_relations_with_categories_addresses_and_statuses():
    entities = make_valid_entities()
    entities.data_entities.extend([
        DataEntity(
            name="categories",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="parent_id", type="uuid", key="FK"),
            ],
        ),
        DataEntity(
            name="products",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="category_id", type="uuid", key="FK"),
            ],
        ),
        DataEntity(
            name="addresses",
            fields=[DataField(name="id", type="uuid", key="PK")],
        ),
        DataEntity(
            name="users",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="address_id", type="uuid", key="FK"),
            ],
        ),
    ])
    # Inverted products -> categories
    entities.data_relations = [
        DataRelation(source="products", target="categories", cardinality="1:N"),
    ]
    repaired = repair_entities_deterministic(entities)
    # products -> categories should be inverted to categories -> products
    cat_prod = next(r for r in repaired.data_relations if r.target == "products")
    assert cat_prod.source == "categories"

    # Self-reference parent_id in categories should be synthesized
    cat_self = next(r for r in repaired.data_relations if r.source == "categories" and r.target == "categories")
    assert cat_self.label == "parent_id"

    # address_id in users should synthesize addresses -> users
    addr_rel = next(r for r in repaired.data_relations if r.target == "users")
    assert addr_rel.source == "addresses"


def test_data_relations_synthesizes_multiple_fks_per_table():
    entities = make_valid_entities()
    entities.data_entities.extend([
        DataEntity(name="products", fields=[DataField(name="id", type="uuid", key="PK")]),
        DataEntity(
            name="order_items",
            fields=[
                DataField(name="id", type="uuid", key="PK"),
                DataField(name="order_id", type="uuid", key="FK"),
                DataField(name="product_id", type="uuid", key="FK"),
            ],
        ),
    ])
    entities.data_relations = []
    repaired = repair_entities_deterministic(entities)
    order_items_rels = [r for r in repaired.data_relations if r.target == "order_items"]
    # Both order_id and product_id must be synthesized!
    sources = {r.source for r in order_items_rels}
    assert "orders" in sources
    assert "products" in sources



def test_deterministic_repair_deduplicates_relations_and_merges_protocols():
    entities = make_valid_entities()
    entities.relations = [
        Relation(
            source="Customer",
            target="API Gateway",
            protocol="HTTPS/REST",
            description="Browses catalog",
            is_async=False,
            interaction="calls",
        ),
        Relation(
            source="Customer",
            target="API Gateway",
            protocol="WebSocket",
            description="Live updates",
            is_async=True,
            interaction="calls",
        ),
        Relation(
            source="Customer",
            target="API Gateway",
            protocol="HTTPS/REST",
            description="Browses catalog",
            is_async=False,
            interaction="calls",
        ),
    ]
    repaired = repair_entities_deterministic(entities)
    assert len(repaired.relations) == 1
    rel = repaired.relations[0]
    assert rel.source == "Customer"
    assert rel.target == "API Gateway"
    assert rel.protocol == "HTTPS/REST, WebSocket"
    assert rel.is_async is True
    assert "Browses catalog" in rel.description
    assert "Live updates" in rel.description


def test_validator_warns_on_suspicious_actor_relations():
    entities = make_valid_entities()
    # Add external system and broker/database components
    entities.components.append(Component(name="RabbitMQ", kind="broker"))
    # Add suspicious relations: actor -> external system and actor -> broker
    entities.relations.append(
        Relation(source="Customer", target="Stripe", protocol="HTTPS", interaction="calls")
    )
    entities.relations.append(
        Relation(source="Customer", target="RabbitMQ", protocol="AMQP", interaction="publishes")
    )
    entities.relations.append(
        Relation(source="Customer", target="PostgreSQL", protocol="TCP", interaction="calls")
    )

    res = validate_entities(entities)
    # The entities are valid (warnings do not fail validation)
    assert res.is_valid

    warnings = [w.message for w in res.warnings]
    assert any("actor 'Customer' directly connects to external system 'Stripe'" in w for w in warnings)
    assert any("actor 'Customer' directly connects to broker 'RabbitMQ'" in w for w in warnings)
    assert any("actor 'Customer' directly connects to database 'PostgreSQL'" in w for w in warnings)


def test_repair_drops_suspicious_actor_relations():
    entities = make_valid_entities()
    entities.components.append(Component(name="RabbitMQ", kind="broker"))
    entities.relations.append(
        Relation(source="Customer", target="Stripe", interaction="calls")
    )
    entities.relations.append(
        Relation(source="Customer", target="RabbitMQ", interaction="publishes")
    )
    entities.relations.append(
        Relation(source="Customer", target="PostgreSQL", interaction="calls")
    )

    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings)

    # All suspicious actor relations should be dropped
    assert not any(r.source == "Customer" and r.target == "Stripe" for r in repaired.relations)
    assert not any(r.source == "Customer" and r.target == "RabbitMQ" for r in repaired.relations)
    assert not any(r.source == "Customer" and r.target == "PostgreSQL" for r in repaired.relations)

    # Legitimate actor -> API Gateway relation should remain
    assert any(r.source == "Customer" and r.target == "API Gateway" for r in repaired.relations)
    assert any("dropped 3 suspicious actor relations" in w for w in warnings)



def test_ground_component_names_from_research_text():
    from app.models import Step
    entities = make_valid_entities()
    # Add hallucinated component name "Kafka Cluster"
    entities.components.append(Component(name="Kafka Cluster", kind="broker"))
    entities.relations.append(
        Relation(source="API Gateway", target="Kafka Cluster", interaction="publishes")
    )
    entities.scenarios[0].steps.append(
        Step(sender="API Gateway", receiver="Kafka Cluster", message="OrderPlaced", kind="async")
    )
    entities.deployment.containers.append(
        Container(name="kafka", component="Kafka Cluster")
    )

    research_text = "Система использует Apache Kafka как центральную шину сообщений."
    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)

    # Component should be renamed to "Apache Kafka"
    comp_names = [c.name for c in repaired.components]
    assert "Apache Kafka" in comp_names
    assert "Kafka Cluster" not in comp_names

    # Relations, steps, and container should be updated
    assert any(r.target == "Apache Kafka" for r in repaired.relations)
    assert not any(r.target == "Kafka Cluster" for r in repaired.relations)
    assert any(s.receiver == "Apache Kafka" for s in repaired.scenarios[0].steps)
    assert any(c.component == "Apache Kafka" for c in repaired.deployment.containers)

    # Warning should be recorded
    assert any("normalized component name 'Kafka Cluster' -> 'Apache Kafka'" in w for w in warnings)


def test_resolve_kind_react_nginx_frontend():
    # React + Nginx: name matches frontend, tech matches gateway
    comp = Component(name="Web SPA", kind="frontend", tech="React, Nginx")
    is_ok, suggested = resolve_kind(comp)
    # Kind is valid because both 'frontend' and 'gateway' are allowed in union
    assert is_ok
    assert suggested == "frontend"


def test_resolve_kind_redis_celery_broker():
    # Redis used as broker for Celery worker
    comp = Component(name="Redis", kind="broker", tech="Redis 7")
    is_ok, suggested = resolve_kind(comp)
    assert is_ok
    assert suggested == "broker"


def test_resolve_kind_name_priority_over_tech_service():
    # Order Service with PostgreSQL and Redis in tech
    comp = Component(name="Order Service", kind="service", tech="Python, PostgreSQL, Redis")
    is_ok, suggested = resolve_kind(comp)
    assert is_ok
    assert suggested == "service"


def test_repair_and_validate_does_not_fail_on_react_nginx_no_repair_loop():
    entities = make_valid_entities()
    entities.components.append(Component(name="Web SPA", kind="frontend", tech="React в Nginx"))
    entities.relations.append(Relation(source="Customer", target="Web SPA"))

    # Validate before repair
    val1 = validate_entities(entities)
    assert val1.is_valid  # No errors!
    assert len(val1.errors) == 0

    # Deterministic repair should preserve 'frontend' kind
    repaired = repair_entities_deterministic(entities)
    spa = next(c for c in repaired.components if c.name == "Web SPA")
    assert spa.kind == "frontend"

    val2 = validate_entities(repaired)
    assert val2.is_valid
    assert len(val2.errors) == 0


def test_ground_component_names_respects_word_boundaries():
    entities = make_valid_entities()
    # "Sub" should not match substring in "Substring", only exact word
    entities.components.append(Component(name="Billing-cluster", kind="service"))
    research_text = "The system runs inside Substring city and has a Billing node."
    warnings = []
    repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)
    comp = next(c for c in entities.components if "Billing" in c.name)
    assert comp.name == "Billing"


def test_ground_container_names_and_strip_functional_suffixes():
    entities = make_valid_entities()
    entities.deployment.containers = [
        Container(name="postgres-db", networks=["backend-net"]),
        Container(name="redis-cache", networks=["backend-net"]),
        Container(name="rabbitmq-broker", networks=["backend-net"]),
        Container(name="minio-storage", networks=["backend-net"]),
    ]
    research_text = "Docker Compose запускает postgres, redis, rabbitmq и minio."
    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)
    cnt_names = [c.name for c in repaired.deployment.containers]
    assert cnt_names == ["postgres", "redis", "rabbitmq", "minio"]
    assert any("normalized container name 'postgres-db' -> 'postgres'" in w for w in warnings)


def test_grounding_collision_protection_deduplicates_components():
    entities = make_valid_entities()
    # If "PostgreSQL DB" and "PostgreSQL" both exist, renaming "PostgreSQL DB" -> "PostgreSQL" should merge without duplicate
    entities.components.append(Component(name="PostgreSQL DB", kind="database"))
    # entities already has Component(name="PostgreSQL")
    research_text = "PostgreSQL 16 используется как хранилище."
    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)
    pg_comps = [c for c in repaired.components if c.name == "PostgreSQL"]
    assert len(pg_comps) == 1
    assert any("collides with existing component; merging" in w for w in warnings)


def test_grounding_collision_protection_merges_containers():
    entities = make_valid_entities()
    entities.deployment.containers = [
        Container(name="postgres", networks=["net-1"]),
        Container(name="postgres-db", networks=["net-2"]),
    ]
    research_text = "Сервер запускает postgres в контейнере."
    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)
    pg_cnts = [c for c in repaired.deployment.containers if c.name == "postgres"]
    assert len(pg_cnts) == 1
    # Networks merged
    assert "net-1" in pg_cnts[0].networks
    assert "net-2" in pg_cnts[0].networks
    assert any("duplicate container 'postgres' detected after grounding; merging" in w for w in warnings)


def test_ground_container_name_preserves_suffix_when_normalized_form_matches_text():
    """REVIEW-2.5: Container names like payment-worker must not be stripped if 'Payment Worker' exists in text."""
    entities = make_valid_entities()
    entities.deployment.containers = [
        Container(name="payment-worker", networks=["backend-net"]),
        Container(name="celery-worker", networks=["backend-net"]),
    ]
    research_text = "Сервер выполняет фоновые задачи: Payment Worker и Celery Worker."
    warnings = []
    repaired = repair_entities_deterministic(entities, warnings=warnings, research_text=research_text)
    cnt_names = [c.name for c in repaired.deployment.containers]
    assert "payment-worker" in cnt_names
    assert "celery-worker" in cnt_names
    assert not any("normalized container name 'payment-worker'" in w for w in warnings)
    assert not any("normalized container name 'celery-worker'" in w for w in warnings)


