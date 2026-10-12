from __future__ import annotations

from ..models import DiagramType, Entities
from .container_services import render_container_services
from .data_flow_sequence import render_data_flow_sequence
from .data_model_erd import render_data_model_erd
from .deployment_runtime import render_deployment_runtime
from .system_context import render_system_context

from .utils import EntityIdMap, build_entity_id_map

RENDERERS = {
    DiagramType.system_context: render_system_context,
    DiagramType.container_services: render_container_services,
    DiagramType.data_flow_sequence: render_data_flow_sequence,
    DiagramType.data_model_erd: render_data_model_erd,
    DiagramType.deployment_runtime: render_deployment_runtime,
}


def render_diagram(dtype: DiagramType, entities: Entities, id_map: EntityIdMap | None = None) -> str:
    """Generate deterministic Mermaid code for the requested diagram type."""
    renderer = RENDERERS.get(dtype)
    if not renderer:
        raise ValueError(f"Unknown diagram type: {dtype}")
    if id_map is None:
        id_map = build_entity_id_map(entities)
    return renderer(entities, id_map)


__all__ = [
    "EntityIdMap",
    "build_entity_id_map",
    "render_diagram",
    "render_system_context",
    "render_container_services",
    "render_data_flow_sequence",
    "render_data_model_erd",
    "render_deployment_runtime",
]
