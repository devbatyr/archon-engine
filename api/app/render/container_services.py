from __future__ import annotations

from ..models import Component, Entities
from .utils import escape_label, to_ascii_id

KIND_TO_LAYER: dict[str, str] = {
    "frontend": "Ingress",
    "gateway": "Ingress",
    "service": "Services",
    "monolith": "Services",
    "worker": "Workers",
    "queue": "Messaging",
    "broker": "Messaging",
    "database": "Data",
    "cache": "Data",
    "object_storage": "Data",
    "other": "Services",
}

LAYER_TITLES: dict[str, str] = {
    "Ingress": "Входной слой (Ingress)",
    "Services": "Сервисный слой (Services)",
    "Workers": "Фоновые воркеры (Workers)",
    "Messaging": "Очереди и брокеры (Messaging)",
    "Data": "Слой данных (Data)",
}


def render_node(comp: Component) -> str:
    c_id = to_ascii_id(comp.name, prefix="comp")
    name_escaped = escape_label(comp.name)
    tech_escaped = escape_label(comp.tech) if comp.tech else ""
    label = f"{name_escaped}<br/>({tech_escaped})" if tech_escaped else name_escaped

    if comp.kind in ("database", "cache", "object_storage"):
        return f'        {c_id}[("{label}")]'
    elif comp.kind in ("broker", "queue"):
        return f'        {c_id}[["{label}"]]'
    else:
        return f'        {c_id}["{label}"]'


def render_container_services(entities: Entities) -> str:
    """Generate Mermaid flowchart TB for Container & Services diagram.

    Rules:
    - subgraph by layers based on kind:
      frontend/gateway -> Ingress
      service/monolith -> Services
      worker -> Workers
      queue/broker -> Messaging
      database/cache/object_storage -> Data
    - external systems in subgraph External
    - actors outside subgraphs
    - shapes: DB [("...")], broker [["..."]], others ["..."]
    - all relations rendered
    """
    lines = ["flowchart TB"]

    # Actors outside subgraphs
    if entities.actors:
        for a in entities.actors:
            a_id = to_ascii_id(a.name, prefix="act")
            a_lbl = escape_label(a.name)
            lines.append(f'    {a_id}["{a_lbl}"]')

    # External systems in subgraph External
    if entities.external_systems:
        lines.append('    subgraph External ["Внешние системы"]')
        for ext in entities.external_systems:
            ext_id = to_ascii_id(ext.name, prefix="ext")
            ext_lbl = escape_label(ext.name)
            lines.append(f'        {ext_id}["{ext_lbl}"]')
        lines.append("    end")

    # Group components by layer
    layers: dict[str, list[Component]] = {
        "Ingress": [],
        "Services": [],
        "Workers": [],
        "Messaging": [],
        "Data": [],
    }
    for comp in entities.components:
        layer = KIND_TO_LAYER.get(comp.kind, "Services")
        layers[layer].append(comp)

    # Render layer subgraphs in order
    layer_order = ["Ingress", "Services", "Workers", "Messaging", "Data"]
    for l_key in layer_order:
        comps = layers[l_key]
        if not comps:
            continue
        title = LAYER_TITLES.get(l_key, l_key)
        lines.append(f'    subgraph {l_key} ["{title}"]')
        for c in comps:
            lines.append(render_node(c))
        lines.append("    end")

    # ID lookup map for all entities
    id_map: dict[str, str] = {}
    for a in entities.actors:
        id_map[a.name] = to_ascii_id(a.name, prefix="act")
    for ext in entities.external_systems:
        id_map[ext.name] = to_ascii_id(ext.name, prefix="ext")
    for comp in entities.components:
        id_map[comp.name] = to_ascii_id(comp.name, prefix="comp")

    # Render relations
    for r in entities.relations:
        src_id = id_map.get(r.source)
        tgt_id = id_map.get(r.target)
        if not src_id or not tgt_id:
            continue

        lbl_parts = []
        if r.protocol:
            lbl_parts.append(r.protocol)
        if r.description:
            lbl_parts.append(r.description)
        elif r.interaction:
            lbl_parts.append(r.interaction)
        lbl_str = escape_label(" / ".join(lbl_parts))

        if r.is_async:
            if lbl_str:
                lines.append(f'    {src_id} -.->|"{lbl_str}"| {tgt_id}')
            else:
                lines.append(f"    {src_id} -.-> {tgt_id}")
        else:
            if lbl_str:
                lines.append(f'    {src_id} -->|"{lbl_str}"| {tgt_id}')
            else:
                lines.append(f"    {src_id} --> {tgt_id}")

    return "\n".join(lines) + "\n"
