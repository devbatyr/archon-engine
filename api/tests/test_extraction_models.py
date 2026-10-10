from __future__ import annotations

from app.extraction_models import (
    DataExtraction,
    DeploymentExtraction,
    FullEntitiesExtraction,
    RelationsExtraction,
    ScenariosExtraction,
    SystemExtraction,
)


def test_system_extraction_schema_has_required_fields_and_min_items():
    schema = SystemExtraction.model_json_schema()
    required = schema.get("required", [])
    assert "system_name" in required
    assert "summary" in required
    assert "actors" in required
    assert "external_systems" in required
    assert "components" in required
    assert "assumptions" in required

    # Components list must require at least 1 item
    comp_prop = schema["properties"]["components"]
    assert comp_prop.get("minItems") == 1


def test_stage_schemas_have_all_fields_required_without_defaults():
    for model_cls in (RelationsExtraction, DataExtraction, ScenariosExtraction, DeploymentExtraction, FullEntitiesExtraction):
        schema = model_cls.model_json_schema()
        required = set(schema.get("required", []))
        properties = set(schema.get("properties", {}).keys())
        assert required == properties, f"Model {model_cls.__name__} has unrequired properties: {properties - required}"
