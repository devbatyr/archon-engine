import re

from ..models import Component, Entities
from .utils import EntityIdMap, build_entity_id_map, clean_tech, escape_label, short_protocol, short_text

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


def render_node(comp: Component, id_map: EntityIdMap) -> str:
    c_id = id_map.entities[comp.name]
    name_escaped = escape_label(comp.name)
    tech = clean_tech(comp.tech or "")  # "Python (implied)" -> "Python": notes are not shown in the node
    tech_clean = tech
    if tech_clean:
        norm_tech = re.sub(r"[^a-z0-9а-яё]", "", tech_clean.lower())
        norm_name = re.sub(r"[^a-z0-9а-яё]", "", comp.name.lower())
        if norm_tech == norm_name or norm_tech in ("notspecified", "unknown", "none", "na", "undefined", ""):
            tech_clean = ""
    tech_escaped = escape_label(tech_clean) if tech_clean else ""
    label = f"{name_escaped}<br/>({tech_escaped})" if tech_escaped else name_escaped

    if comp.kind in ("database", "cache", "object_storage"):
        return f'        {c_id}[("{label}")]'
    elif comp.kind in ("broker", "queue"):
        return f'        {c_id}[["{label}"]]'
    else:
        return f'        {c_id}["{label}"]'


def render_container_services(entities: Entities, id_map: EntityIdMap | None = None) -> str:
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
    if id_map is None:
        id_map = build_entity_id_map(entities)

    lines = ["flowchart TB"]

    # Actors outside subgraphs
    if entities.actors:
        for a in entities.actors:
            a_id = id_map.entities[a.name]
            a_lbl = escape_label(a.name)
            lines.append(f'    {a_id}["{a_lbl}"]')

    # External systems in subgraph External
    if entities.external_systems:
        lines.append('    subgraph External ["Внешние системы"]')
        for ext in entities.external_systems:
            ext_id = id_map.entities[ext.name]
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
            lines.append(render_node(c, id_map))
        lines.append("    end")

    # Render relations
    short_relations = len(entities.relations) <= 8
    for r in entities.relations:
        src_id = id_map.entities.get(r.source)
        tgt_id = id_map.entities.get(r.target)
        if not src_id or not tgt_id:
            continue

        # Phase 7.3: a short label. The description is shown only while the diagram is small (<= 8 relations);
        # interaction is never shown (the arrow style already says async).
        lbl_parts = []
        if short_protocol(r.protocol):
            lbl_parts.append(short_protocol(r.protocol))
        if r.description and short_relations:
            lbl_parts.append(short_text(r.description))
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
