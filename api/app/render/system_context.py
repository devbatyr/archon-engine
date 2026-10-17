from __future__ import annotations

from ..models import Entities
from .utils import EntityIdMap, build_entity_id_map, escape_label, short_protocol


def _edge_label(labels: list[str]) -> str:
    """Distinct labels of one edge (already unique, case-insensitively): the first two, then "+N" for the rest."""
    head = ", ".join(labels[:2])
    return f"{head} +{len(labels) - 2}" if len(labels) > 2 else head


def render_system_context(entities: Entities, id_map: EntityIdMap | None = None) -> str:
    """Generate Mermaid flowchart LR for System Context diagram.

    Rules:
    - Actors on the left.
    - Central system boundary with system_name as a single central node.
    - External systems on the right.
    - Edges from relations where one end is external/actor, collapsed into the system node.
    - Duplicate edges merged, protocol on arrows, async dashed.
    """
    if id_map is None:
        id_map = build_entity_id_map(entities)

    sys_name = entities.system_name or "System"
    sys_id = id_map.sys_id

    actor_names = {a.name for a in entities.actors}
    ext_names = {e.name for e in entities.external_systems}
    comp_names = {c.name for c in entities.components}

    lines = ["flowchart LR"]

    # Central System Node
    sys_label = escape_label(sys_name)
    lines.append(f'    {sys_id}["{sys_label}"]')

    # Actors
    if entities.actors:
        lines.append('    subgraph Actors_Group ["Пользователи"]')
        for a in entities.actors:
            a_id = id_map.entities[a.name]
            a_label = escape_label(a.name)
            lines.append(f'        {a_id}["{a_label}"]')
        lines.append("    end")

    # External Systems
    if entities.external_systems:
        lines.append('    subgraph External_Group ["Внешние системы"]')
        for e in entities.external_systems:
            e_id = id_map.entities[e.name]
            e_label = escape_label(e.name)
            lines.append(f'        {e_id}["{e_label}"]')
        lines.append("    end")

    # Map entity names to diagram IDs
    def map_id(name: str) -> str:
        if name in actor_names or name in ext_names:
            return id_map.entities.get(name, sys_id)
        return sys_id

    # Deduplicate and aggregate collapsed relations
    # key: (src_id, tgt_id, is_async) -> set of protocols/labels
    rel_map: dict[tuple[str, str, bool], list[str]] = {}
    for r in entities.relations:
        src_id = map_id(r.source)
        tgt_id = map_id(r.target)
        if src_id == tgt_id:
            # Internal relations within components are collapsed inside system
            continue

        key = (src_id, tgt_id, r.is_async)
        proto = short_protocol(r.protocol)
        label_parts = [proto] if proto else []
        # interaction only when it says something the arrow does not (and is not just the protocol again)
        if r.interaction and r.interaction not in ("calls", "publishes", "consumes") and r.interaction.lower() != proto.lower():
            label_parts.append(r.interaction)
        label_str = " / ".join(label_parts)
        if key not in rel_map:
            rel_map[key] = []
        if label_str and label_str.lower() not in {x.lower() for x in rel_map[key]}:
            rel_map[key].append(label_str)

    # Render edges
    for (src_id, tgt_id, is_async), labels in rel_map.items():
        lbl = escape_label(_edge_label(labels))
        if is_async:
            if lbl:
                lines.append(f'    {src_id} -.->|"{lbl}"| {tgt_id}')
            else:
                lines.append(f"    {src_id} -.-> {tgt_id}")
        else:
            if lbl:
                lines.append(f'    {src_id} -->|"{lbl}"| {tgt_id}')
            else:
                lines.append(f"    {src_id} --> {tgt_id}")

    return "\n".join(lines) + "\n"
