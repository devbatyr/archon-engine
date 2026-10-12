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


def escape_label(text: str) -> str:
    """Escape text for Mermaid node and relation labels.

    - Escapes double quotes as #quot;
    - Replaces pipe characters with / (to avoid breaking |"..."| syntax)
    - Replaces newlines with <br/>
    - Strips unsupported control characters.
    """
    if not text:
        return ""
    # Strip carriage returns and leading/trailing whitespace
    s = text.replace("\r\n", "\n").replace("\r", "").strip()
    # Replace double quotes with HTML entity to avoid breaking ["label"]
    s = s.replace('"', "#quot;")
    # Replace pipes which break Mermaid edge syntax |"..."|
    s = s.replace("|", "/")
    # Replace newlines with <br/>
    s = s.replace("\n", "<br/>")
    return s


def make_id_map(names: list[str] | set[str], prefix: str = "") -> dict[str, str]:
    """Build collision-free mapping from original names to valid Mermaid ASCII IDs."""
    mapping: dict[str, str] = {}
    used_ids: set[str] = set()
    for name in names:
        base = to_ascii_id(name, prefix=prefix)
        candidate = base
        counter = 2
        while candidate in used_ids:
            candidate = f"{base}_{counter}"
            counter += 1
        mapping[name] = candidate
        used_ids.add(candidate)
    return mapping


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
