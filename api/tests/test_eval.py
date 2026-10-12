from app.eval import aggregate_case_runs, calc_score, evaluate_case, match_name, normalize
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


def test_aggregate_case_runs():
    run1 = {
        "case": "test_case",
        "duration_s": 10.0,
        "prompt_tokens": 100,
        "completion_tokens": 200,
        "scores": {
            "components": {"expected": 10, "extracted": 10, "matched": 10, "recall": 1.0, "precision": 1.0, "f1": 1.0},
            "relations": {"expected": 5, "extracted": 0, "matched": 0, "recall": 0.0, "precision": 0.0, "f1": 0.0},
        },
    }
    run2 = {
        "case": "test_case",
        "duration_s": 20.0,
        "prompt_tokens": 100,
        "completion_tokens": 250,
        "scores": {
            "components": {"expected": 10, "extracted": 8, "matched": 8, "recall": 0.8, "precision": 1.0, "f1": 0.8889},
            "relations": {"expected": 5, "extracted": 2, "matched": 2, "recall": 0.4, "precision": 1.0, "f1": 0.5714},
        },
    }

    agg = aggregate_case_runs([run1, run2])
    assert agg["case"] == "test_case"
    assert agg["repeat"] == 2
    assert agg["duration_s"] == 15.0
    assert agg["prompt_tokens"] == 100
    assert agg["completion_tokens"] == 225

    comp = agg["scores"]["components"]
    assert comp["expected"] == 10
    assert comp["recall"] == 0.9
    assert comp["recall_min"] == 0.8
    assert comp["precision"] == 1.0
    assert comp["empty_rate"] == 0.0

    rel = agg["scores"]["relations"]
    assert rel["expected"] == 5
    assert rel["recall"] == 0.2
    assert rel["recall_min"] == 0.0
    assert rel["empty_rate"] == 0.5


def test_evaluate_case_relations_undirected():
    # Model extracted B -> A (inverted), expected has A -> B
    entities = Entities(
        components=[
            Component(name="Order Service", kind="service"),
            Component(name="PostgreSQL", kind="database"),
        ],
        relations=[
            Relation(source="PostgreSQL", target="Order Service"),
        ],
    )
    expected = {
        "components": [
            {"name": "Order Service", "kind": "service"},
            {"name": "PostgreSQL", "kind": "database"},
        ],
        "relations": [
            {"source": "Order Service", "target": "PostgreSQL"},
        ],
    }
    scores = evaluate_case(entities, expected)
    # Directed metric fails
    assert scores["relations"]["matched"] == 0
    assert scores["relations"]["recall"] == 0.0
    # Undirected diagnostic metric succeeds
    assert scores["relations_undirected"]["matched"] == 1
    assert scores["relations_undirected"]["recall"] == 1.0


def test_aggregate_case_runs_metrics():
    runs = [
        {
            "case": "test",
            "duration_s": 10.0,
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "repair_attempts": 1,
            "clipped": False,
            "parse_error": None,
            "scores": {"actors": {"recall": 1.0, "precision": 1.0, "f1": 1.0}},
        },
        {
            "case": "test",
            "duration_s": 12.0,
            "prompt_tokens": 110,
            "completion_tokens": 60,
            "repair_attempts": 2,
            "clipped": False,
            "parse_error": None,
            "scores": {"actors": {"recall": 1.0, "precision": 1.0, "f1": 1.0}},
        },
    ]
    agg = aggregate_case_runs(runs)
    assert agg["repair_attempts_mean"] == 1.5
    assert agg["duration_s"] == 11.0


def test_evaluate_case_label_language_match():
    from app.models import Scenario, Step
    entities = Entities(
        relations=[
            Relation(source="Customer", target="API Gateway", description="Создание заказа"),
            Relation(source="API Gateway", target="Order Service", description="Order creation request"),
        ],
        scenarios=[
            Scenario(
                name="Order Flow",
                steps=[
                    Step(sender="Customer", receiver="API Gateway", message="POST /orders (создать)"),
                    Step(sender="API Gateway", receiver="Order Service", message="Forward order"),
                ],
            )
        ],
    )
    # Russian document: 2 Russian labels, 2 English labels -> 50%
    scores_ru = evaluate_case(entities, expected={}, research_text="Текст архитектурного документа на русском языке.")
    assert scores_ru["label_language_match"]["expected"] == 4
    assert scores_ru["label_language_match"]["matched"] == 2
    assert scores_ru["label_language_match"]["recall"] == 0.5

    # English document: 2 English labels match English doc -> 50%
    scores_en = evaluate_case(entities, expected={}, research_text="Architecture research document in English.")
    assert scores_en["label_language_match"]["matched"] == 2
    assert scores_en["label_language_match"]["recall"] == 0.5




