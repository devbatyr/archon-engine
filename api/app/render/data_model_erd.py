from __future__ import annotations

from ..models import Entities
from .utils import normalize_field_type, to_ascii_id


def to_table_name(name: str) -> str:
    """Normalize table name to UPPER_SNAKE_CASE."""
    clean = to_ascii_id(name)
    return clean.upper()


def render_data_model_erd(entities: Entities) -> str:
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

    lines = ["erDiagram"]

    table_id_map: dict[str, str] = {}
    for d in entities.data_entities:
        t_id = to_table_name(d.name)
        table_id_map[d.name] = t_id

        if d.fields:
            lines.append(f"    {t_id} {{")
            for f in d.fields:
                ftype = normalize_field_type(f.type)
                fname = to_ascii_id(f.name).lower()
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
        src_table = table_id_map.get(dr.source)
        tgt_table = table_id_map.get(dr.target)
        if not src_table or not tgt_table:
            continue

        sym = card_symbols.get(dr.cardinality, "||--o{")
        label = dr.label or "references"
        # Escape quotes in label
        label_clean = label.replace('"', "").strip()
        lines.append(f'    {src_table} {sym} {tgt_table} : "{label_clean}"')

    return "\n".join(lines) + "\n"
