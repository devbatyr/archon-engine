from __future__ import annotations

from ..models import Entities
from .utils import EntityIdMap, build_entity_id_map, normalize_field_type, to_ascii_id


def render_data_model_erd(entities: Entities, id_map: EntityIdMap | None = None) -> str:
    """Generate Mermaid erDiagram for Data Model / ERD diagram.

    Rules:
    - Tables in UPPER_SNAKE_CASE.
    - Fields with single-word normalized type and PK/FK/UK constraints.
    - Cardinality:
      '1:1' -> ||--||
      '1:N' -> ||--o{
      'N:1' -> }o--||
      'M:N' -> }o--o{
    - If data_entities is empty, raise ValueError("no data entities extracted").
    """
    if not entities.data_entities:
        raise ValueError("no data entities extracted")

    if id_map is None:
        id_map = build_entity_id_map(entities)

    lines = ["erDiagram"]

    for d in entities.data_entities:
        t_id = id_map.tables.get(d.name, to_ascii_id(d.name).upper())
        f_map = id_map.table_fields.get(d.name, {})

        if d.fields:
            lines.append(f"    {t_id} {{")
            for f in d.fields:
                ftype = normalize_field_type(f.type)
                fname = f_map.get(f.name, to_ascii_id(f.name).lower())
                key_part = f" {f.key}" if f.key in ("PK", "FK", "UK") else ""
                lines.append(f"        {ftype} {fname}{key_part}")
            lines.append("    }")
        else:
            lines.append(f"    {t_id}")

    # Render relationships
    card_symbols = {
        "1:1": "||--||",
        "1:N": "||--o{",
        "N:1": "}o--||",
        "M:N": "}o--o{",
    }

    for dr in entities.data_relations:
        src_table = id_map.tables.get(dr.source)
        tgt_table = id_map.tables.get(dr.target)
        if not src_table or not tgt_table:
            continue

        sym = card_symbols.get(dr.cardinality, "||--o{")
        label = dr.label or "references"
        # Escape quotes in label
        label_clean = label.replace('"', "").strip()
        lines.append(f'    {src_table} {sym} {tgt_table} : "{label_clean}"')

    return "\n".join(lines) + "\n"
