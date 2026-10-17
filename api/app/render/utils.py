from __future__ import annotations

import hashlib
import re
from typing import Any

# Russian transliteration mapping
TRANSLIT_TABLE: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}

MERMAID_RESERVED_WORDS = {
    "end", "graph", "flowchart", "subgraph", "class", "style", "click", "call", "link",
    "sequencediagram", "erdiagram", "participant", "actor", "note", "loop", "alt", "opt",
    "par", "critical", "break", "rect", "autonumber", "activate", "deactivate",
}


def transliterate(text: str) -> str:
    """Transliterate Cyrillic characters to Latin ASCII equivalents."""
    chars = []
    for ch in text:
        lower_ch = ch.lower()
        if lower_ch in TRANSLIT_TABLE:
            tr = TRANSLIT_TABLE[lower_ch]
            chars.append(tr.capitalize() if ch.isupper() else tr)
        else:
            chars.append(ch)
    return "".join(chars)


def to_ascii_id(name: str, prefix: str = "") -> str:
    """Generate a stable, valid ASCII identifier for Mermaid nodes.

    - Transliterates Cyrillic.
    - Converts non-alphanumeric characters to underscores.
    - Avoids Mermaid reserved words.
    - Appends short deterministic hash if empty or collisions are guarded.
    """
    clean = transliterate(name.strip())
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", clean).strip("_")

    if not slug:
        h = hashlib.sha256(name.encode("utf-8")).hexdigest()[:6]
        slug = f"node_{h}"
    elif slug.lower() in MERMAID_RESERVED_WORDS:
        slug = f"{slug}_node"

    if slug[0].isdigit():
        slug = f"n_{slug}"

    if prefix:
        return f"{prefix}_{slug}"
    return slug


def short_protocol(p: str) -> str:
    """First item of a protocol list: "gRPC/REST, gRPC" -> "gRPC/REST"."""
    return (p or "").split(",")[0].strip()


def clean_tech(t: str) -> str:
    """Technology without parenthesised notes: "Python (implied)" -> "Python", "PostgreSQL 16 (Patroni, PgBouncer)" -> "PostgreSQL 16"."""
    prev = None
    while prev != t:
        prev, t = t, re.sub(r"\s*\([^()]*\)", "", t)
    return re.sub(r"\s+", " ", t).strip()


def short_text(s: str, limit: int = 24) -> str:
    """First sentence of a description (descriptions of merged relations are joined with "; "), at most `limit`
    chars: cut at the last word boundary and marked with an ellipsis, never mid-word with "..."."""
    first = (s or "").split("; ")[0].strip()
    if len(first) <= limit:
        return first
    cut = first[:limit]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(",.;:/- ") + "…"


def escape_label(text: str, is_sequence: bool = False) -> str:
    """Escape text for Mermaid node and relation labels.

    - Escapes double quotes as #quot;
    - Replaces pipe characters with / (to avoid breaking |"..."| syntax)
    - Replaces < with #lt; and > with #gt; to prevent broken HTML tags
    - In sequence diagrams, escapes ; with #59; and # with #35;
    - Replaces newlines with <br/>
    - Strips unsupported control characters.
    """
    if not text:
        return ""
    # Strip carriage returns and leading/trailing whitespace
    s = text.replace("\r\n", "\n").replace("\r", "").strip()
    s = s.replace('"', "#quot;")
    s = s.replace("|", "/")
    s = s.replace("<", "#lt;").replace(">", "#gt;")
    if is_sequence:
        s = s.replace(";", "#59;")
        s = re.sub(r"#(?!quot;|lt;|gt;|59;|35;)", "#35;", s)
    s = s.replace("\n", "<br/>")
    return s


from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from ..models import Entities


@dataclass
class EntityIdMap:
    entities: dict[str, str] = field(default_factory=dict)
    tables: dict[str, str] = field(default_factory=dict)
    table_fields: dict[str, dict[str, str]] = field(default_factory=dict)
    hosts: dict[str, str] = field(default_factory=dict)
    networks: dict[str, str] = field(default_factory=dict)
    containers: dict[str, str] = field(default_factory=dict)
    volumes: dict[str, str] = field(default_factory=dict)
    sys_id: str = "System_Boundary"

    def get_entity_id(self, name: str, default: str = "") -> str:
        return self.entities.get(name, default or self.sys_id)


def make_id_map(
    names: Iterable[str], prefix: str = "", uppercase: bool = False, used_ids: set[str] | None = None
) -> dict[str, str]:
    """Build collision-free mapping from original names to valid Mermaid ASCII IDs."""
    mapping: dict[str, str] = {}
    used = used_ids if used_ids is not None else set()
    for name in names:
        if name in mapping:
            continue
        base = to_ascii_id(name, prefix=prefix)
        if uppercase:
            base = base.upper()
        candidate = base
        counter = 2
        while candidate in used:
            candidate = f"{base}_{counter}"
            counter += 1
        mapping[name] = candidate
        used.add(candidate)
    return mapping


def build_entity_id_map(entities: Entities) -> EntityIdMap:
    """Build a single, consistent, collision-free ID map for the entire Entities object."""
    used_ids: set[str] = set()
    sys_id = "System_Boundary"
    used_ids.add(sys_id)

    ent_map: dict[str, str] = {}
    ent_map.update(make_id_map([a.name for a in entities.actors], prefix="act", used_ids=used_ids))
    ent_map.update(make_id_map([e.name for e in entities.external_systems], prefix="ext", used_ids=used_ids))
    ent_map.update(make_id_map([c.name for c in entities.components], prefix="comp", used_ids=used_ids))

    if entities.scenarios:
        scen_participants = [
            st.sender for s in entities.scenarios for st in s.steps if st.sender and st.sender not in ent_map
        ] + [
            st.receiver for s in entities.scenarios for st in s.steps if st.receiver and st.receiver not in ent_map
        ]
        ent_map.update(make_id_map(scen_participants, prefix="comp", used_ids=used_ids))

    table_map: dict[str, str] = {}
    table_fields: dict[str, dict[str, str]] = {}
    if entities.data_entities:
        table_map = make_id_map([d.name for d in entities.data_entities], uppercase=True, used_ids=used_ids)
        for d in entities.data_entities:
            f_used: set[str] = set()
            table_fields[d.name] = make_id_map([f.name for f in d.fields], used_ids=f_used)

    dep = entities.deployment
    hosts_map: dict[str, str] = {}
    nets_map: dict[str, str] = {}
    cnts_map: dict[str, str] = {}
    vols_map: dict[str, str] = {}

    if dep:
        h_names = dep.hosts or ["Host Infrastructure"]
        hosts_map = make_id_map(h_names, prefix="host", used_ids=used_ids)

        all_nets = list(dict.fromkeys((dep.networks or []) + [n for c in dep.containers for n in c.networks if n]))
        if not all_nets:
            all_nets = ["default-net"]
        nets_map = make_id_map(all_nets, prefix="net", used_ids=used_ids)

        cnts_map = make_id_map([c.name for c in dep.containers], prefix="cnt", used_ids=used_ids)

        cnt_vols = [v.split(":")[0].strip() for c in dep.containers for v in c.volumes if v]
        all_vols = list(dict.fromkeys((dep.volumes or []) + cnt_vols))
        vols_map = make_id_map(all_vols, prefix="vol", used_ids=used_ids)

    return EntityIdMap(
        entities=ent_map,
        tables=table_map,
        table_fields=table_fields,
        hosts=hosts_map,
        networks=nets_map,
        containers=cnts_map,
        volumes=vols_map,
        sys_id=sys_id,
    )


def normalize_field_type(raw_type: str) -> str:
    """Normalize data field type to a single word for Mermaid ERD."""
    t = raw_type.strip().lower()
    if not t:
        return "string"
    # Take first word if multi-word type e.g. "varchar(255)" -> "string", "timestamp with time zone" -> "timestamp"
    if "int" in t:
        return "int"
    if "uuid" in t:
        return "uuid"
    if "bool" in t:
        return "boolean"
    if "time" in t or "date" in t:
        return "timestamp"
    if "dec" in t or "num" in t or "float" in t or "double" in t:
        return "decimal"
    if "json" in t:
        return "json"
    if "str" in t or "char" in t or "text" in t:
        return "string"
    # Fallback to single alphanumeric word
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "", t)
    return cleaned or "string"
