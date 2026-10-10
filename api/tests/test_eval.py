from app.eval import calc_score, evaluate_case, match_name, normalize
from app.models import (
    Actor,
    Component,
    Container,
    DataEntity,
    DataRelation,
    Deployment,
    Entities,
    ExternalSystem,
    Relation,
)


def test_normalize():
    assert normalize("API Gateway") == "apigateway"
    assert normalize("Интернет-магазин «Лавка»") == "интернетмагазинлавка"
    assert normalize("PostgreSQL 16") == "postgresql16"


def test_match_name():
    expected = {"name": "Stripe API", "aliases": ["stripe", "stripe payment"]}
    assert match_name("Stripe", expected) is True
    assert match_name("stripe API", expected) is True
    assert match_name("PayPal", expected) is False


def test_calc_score():
    s = calc_score(matched=2, total_expected=4, total_extracted=2)
    assert s["recall"] == 0.5
    assert s["precision"] == 1.0
    assert s["f1"] == round(2 * 0.5 * 1.0 / 1.5, 4)


def test_evaluate_case():
    entities = Entities(
        actors=[Actor(name="Customer")],
        external_systems=[ExternalSystem(name="Stripe")],
        components=[
            Component(name="API Gateway", kind="gateway"),
            Component(name="Order Service", kind="service"),
        ],
        relations=[Relation(source="Customer", target="API Gateway")],
        deployment=Deployment(containers=[]),
    )
    expected = {
        "actors": [{"name": "Покупатели", "aliases": ["customer"]}],
        "external_systems": [{"name": "Stripe API", "aliases": ["stripe"]}],
        "components": [
            {"name": "API Gateway", "kind": "gateway"},
            {"name": "Order Service", "kind": "service"},
            {"name": "Payment Worker", "kind": "worker"},
        ],
        "relations": [{"source": "Покупатели", "target": "API Gateway"}],
        "data_entities": [],
        "data_relations": [],
        "containers": [],
    }

    scores = evaluate_case(entities, expected)
    assert scores["actors"]["matched"] == 1
    assert scores["actors"]["recall"] == 1.0
    assert scores["external_systems"]["matched"] == 1
    assert scores["components"]["matched"] == 2
    assert scores["components"]["expected"] == 3
    assert scores["components_kind"]["matched"] == 2
    assert scores["relations"]["matched"] == 1


def test_evaluate_case_data_relations():
    entities = Entities(
        data_entities=[
            DataEntity(name="orders"),
            DataEntity(name="users"),
        ],
        data_relations=[
            DataRelation(source="users", target="orders", cardinality="1:N"),
            DataRelation(source="orders", target="unknown_table", cardinality="1:1"),
        ],
    )
    expected = {
        "data_entities": [
            {"name": "users", "aliases": ["app_users"]},
            {"name": "orders", "aliases": ["customer_orders"]},
            {"name": "payments", "aliases": []},
        ],
        "data_relations": [
            {"source": "users", "target": "orders", "cardinality": "1:N"},
            {"source": "orders", "target": "payments", "cardinality": "1:1"},
        ],
    }

    scores = evaluate_case(entities, expected)
    assert scores["data_entities"]["matched"] == 2
    assert scores["data_entities"]["expected"] == 3
    assert scores["data_relations"]["matched"] == 1
    assert scores["data_relations"]["expected"] == 2
    assert scores["data_relations"]["recall"] == 0.5
    assert scores["data_relations"]["precision"] == 0.5


def test_evaluate_case_containers_network_normalization():
    entities = Entities(
        deployment=Deployment(
            containers=[
                Container(name="api-gateway", networks=["Frontend-Net", "internal_net"]),
                Container(name="db", networks=["DB-Network"]),
            ]
        )
    )
    expected = {
        "containers": [
            {"name": "api-gateway", "networks": ["frontend_net"]},
            {"name": "db", "networks": ["other_network"]},
            {"name": "worker", "networks": ["internal_net"]},
        ],
    }

    scores = evaluate_case(entities, expected)
    assert scores["containers"]["expected"] == 3
    assert scores["containers"]["extracted"] == 2
    # api-gateway matches because normalize("Frontend-Net") == normalize("frontend_net")
    # db does not match because DB-Network != other_network
    assert scores["containers"]["matched"] == 1
    assert scores["containers"]["recall"] == round(1 / 3, 4)
    assert scores["containers"]["precision"] == 0.5

