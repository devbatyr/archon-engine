from __future__ import annotations

import re

from .models import Deployment, Entities

HEADING = re.compile(r"^#{1,6}\s", re.M)
MAX_STAGE_CHUNKS = 5  # a stage never reads more chunks than this: every chunk is one LLM call on the shared GPU

_KEYWORDS = {
    "extract_data": re.compile(
        r"таблиц|поле\b|поля\b|колонк|первичн|внешн\w+ ключ|модел\w+ данных|схем\w+ (?:бд|данных)|\bPK\b|\bFK\b|\bUK\b|"
        r"\btables?\b|\bcolumns?\b|\bfields?\b|primary key|foreign key|\bschema\b|create table|data model|entity",
        re.I,
    ),
    "extract_scenarios": re.compile(
        r"сценари|шаг\b|шаги\b|последовательн|поток\w* (?:данных|событий|запрос)|\bsequence\b|\bscenario|\bsteps?\b|flow\b|user journey",
        re.I,
    ),
    "extract_deployment": re.compile(
        r"docker|контейнер|\bimage\b|образ\b|\bnetworks?\b|сет[ьи]\b|сетев|\bvolumes?\b|\bтом\b|тома\b|\bports?\b|порт\b|compose|kubernetes|k8s|"
        r"\bhosts?\b|хост|сервер\b|развёртыван|развертыван|deploy",
        re.I,
    ),
}


def norm(name: str) -> str:
    """Name key used to deduplicate entities found in different chunks: case, spaces and punctuation do not matter."""
    return re.sub(r"[\W_]+", "", name.lower())


_PAREN = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_SLUG = re.compile(r"^[a-z0-9]+(?:[-_.][a-z0-9]+)*$")
_PLURAL = ("ов", "ей", "ы", "и", "s")
_SLUG_NOISE = {"service", "server", "worker", "broker", "db", "cluster", "storage", "app"}
_ROLES = {"service", "server", "worker", "broker"}


def key(name: str) -> str:
    """Looser key for the same entity named differently in two chunks: a note in parentheses ("Fast Payment System (СБП)")
    and a plural ending ("Клиенты" / "Клиент", "Operators" / "Operator") do not make a new entity."""
    k = norm(_PAREN.sub("", name)) or norm(name)
    for suf in _PLURAL:
        if len(k) > len(suf) + 3 and k.endswith(suf):
            return k[: -len(suf)]
    return k


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[\W_]+", _PAREN.sub("", name).lower()) if t]


def slug_of(slug_name: str, full_name: str) -> bool:
    """`api-gateway`, `kafka`, `label-printer` are container identifiers of `Public API Gateway`, `Apache Kafka`,
    `Label Printing Worker`: a lowercase slug whose every word starts the same five letters as some word of the name."""
    if not _SLUG.match(slug_name) or slug_name == full_name.lower():
        return False
    words = _tokens(full_name)
    own = [t for t in _tokens(slug_name) if t not in _SLUG_NOISE]  # "kafka-broker": only "kafka" has to be found
    roles, full_roles = {t for t in _tokens(slug_name) if t in _ROLES}, {w for w in words if w in _ROLES}
    if roles and full_roles and not roles <= full_roles:  # "payment-worker" is not "Payment Processing Service"
        return False
    return bool(own) and all(any(w[:5] == t[:5] for w in words) for t in own) and norm(slug_name) != norm(full_name)


# ---------------------------------------------------------------- splitting
def _split_oversized(section: str, limit: int) -> list[str]:
    """A single section above the limit is cut at paragraph, then line, then character boundaries."""
    parts: list[str] = []
    cur = ""
    for para in re.split(r"(?<=\n\n)", section):
        while len(para) > limit:  # a paragraph without blank lines: cut at a line end if possible
            cut = para.rfind("\n", 0, limit) + 1 or limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(para[:cut])
            para = para[cut:]
        if len(cur) + len(para) > limit and cur:
            parts.append(cur)
            cur = ""
        cur += para
    if cur:
        parts.append(cur)
    return parts


def split_chunks(text: str, limit: int) -> list[str]:
    """Split a markdown document into chunks of at most `limit` chars along its headings.

    A document that fits is a single chunk (the pipeline then behaves exactly as before). Otherwise sections
    (text between headings) are packed greedily in document order; a section longer than `limit` is cut at
    paragraph boundaries. Nothing is dropped: the chunks joined together are the original text.
    """
    if len(text) <= limit:
        return [text]
    starts = [m.start() for m in HEADING.finditer(text)]
    bounds = sorted({0, *starts, len(text)})
    sections = [text[a:b] for a, b in zip(bounds, bounds[1:]) if text[a:b]]
    pieces: list[str] = []
    for sec in sections:
        pieces.extend(_split_oversized(sec, limit) if len(sec) > limit else [sec])
    chunks: list[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + len(p) > limit:
            chunks.append(cur)
            cur = ""
        cur += p
    if cur:
        chunks.append(cur)
    return chunks


def select_chunks(chunks: list[str], stage: str, names: list[str], limit: int = MAX_STAGE_CHUNKS) -> list[str]:
    """Chunks worth reading for a stage, in document order.

    Stage 1 reads everything (it finds the names). Relations need chunks where at least two known names meet;
    data / scenarios / deployment need chunks that talk about tables, steps or containers. Chunks are ranked by
    how many hits they have; if nothing matches, the first chunk is used so that a stage never runs blind.
    """
    if len(chunks) == 1 or stage == "extract_system":
        return chunks
    if stage == "extract_relations":
        keys = [norm(n) for n in names if norm(n)]
        flat = [re.sub(r"[\W_]+", "", c.lower()) for c in chunks]
        scores = [sum(1 for k in keys if k in f) for f in flat]
        scores = [s if s >= 2 else 0 for s in scores]
    else:
        scores = [len(_KEYWORDS[stage].findall(c)) for c in chunks]
    ranked = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])[:limit]
    return [chunks[i] for i in sorted(ranked or [0])]


# ---------------------------------------------------------------- merging (dedupe by normalized name)
def _find_same(into: list, name: str, slugs: bool = False):
    """The entity of `into` that `name` is another name for (same key), or None. With `slugs`, a container-style
    identifier is matched to the one longer name it abbreviates; if several names fit, it is not guessed."""
    k = key(name)
    for x in into:
        if key(x.name) == k:
            return x
    if slugs and _SLUG.match(name):
        hits = [x for x in into if slug_of(name, x.name)]
        return hits[0] if len(hits) == 1 else None
    return None


def _merge_named(into: list, extra: list, fill: tuple[str, ...], slugs: bool = False) -> None:
    for x in extra:
        cur = _find_same(into, x.name, slugs)
        if cur is None:
            if slugs and not _SLUG.match(x.name):  # a slug that arrived first, the full name later: the full name wins
                short = [y for y in into if _SLUG.match(y.name) and slug_of(y.name, x.name)]
                if len(short) == 1:
                    cur = short[0]
                    cur.name = x.name
            if cur is None:
                into.append(x)
                continue
        for f in fill:  # the first chunk wins; later chunks only fill what it left empty
            if not getattr(cur, f, None) and getattr(x, f, None):
                setattr(cur, f, getattr(x, f))


def _merge_system(into: Entities, part: Entities, text: str = "") -> None:
    into.system_name = into.system_name or part.system_name
    into.summary = into.summary or part.summary
    _merge_named(into.actors, part.actors, ("description",))
    _merge_named(into.external_systems, part.external_systems, ("description", "protocol"))
    for c in part.components:  # "service" is the schema default: a more specific kind found elsewhere wins
        cur = _find_same(into.components, c.name, slugs=True)
        if cur is not None and cur.kind == "service" and c.kind != "service":
            cur.kind = c.kind
    _merge_named(into.components, part.components, ("tech", "description"), slugs=True)
    into.assumptions += [a for a in part.assumptions if a not in into.assumptions]


def _merge_relations(into: Entities, part: Entities, text: str = "") -> None:
    from .entities_check import deduplicate_relations

    into.relations = deduplicate_relations(into.relations + part.relations)


def _merge_data(into: Entities, part: Entities, text: str = "") -> None:
    by_key = {norm(t.name): t for t in into.data_entities}
    for t in part.data_entities:
        cur = by_key.get(norm(t.name))
        if cur is None:
            into.data_entities.append(t)
            by_key[norm(t.name)] = t
            continue
        have = {norm(f.name) for f in cur.fields}
        cur.fields += [f for f in t.fields if norm(f.name) not in have]
    seen = {(norm(r.source), norm(r.target), r.label) for r in into.data_relations}
    for r in part.data_relations:
        if (norm(r.source), norm(r.target), r.label) not in seen:
            into.data_relations.append(r)
            seen.add((norm(r.source), norm(r.target), r.label))


def _merge_scenarios(into: Entities, part: Entities, text: str = "") -> None:
    have = {norm(s.name) for s in into.scenarios}
    into.scenarios += [s for s in part.scenarios if norm(s.name) not in have]


def _richness(c) -> int:
    return bool(c.image) + bool(c.host) + len(c.ports) + len(c.volumes) + len(c.networks) + len(c.env_vars)


def _in_text(name: str, text: str) -> bool:
    """The identifier appears in the document as a word of its own (a name the model made up does not)."""
    return bool(text) and re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text, re.I) is not None


def _name_rank(c, text: str) -> tuple[bool, int]:
    return _in_text(c.name, text), _richness(c)


def _merge_deployment(into: Entities, part: Entities, text: str = "") -> None:
    d, p = into.deployment, part.deployment
    d.hosts += [h for h in p.hosts if h not in d.hosts]
    d.networks += [n for n in p.networks if n not in d.networks]
    d.volumes += [v for v in p.volumes if v not in d.volumes]
    earlier = list(d.containers)  # containers of the same chunk are never merged with each other (replicas)
    for c in p.containers:
        cur = _find_same(d.containers, c.name)
        if cur is None and c.component:  # another chunk named the container of the same component differently
            cur = next((x for x in earlier if x.component == c.component), None)
        if cur is None:
            d.containers.append(c)
            continue
        if _name_rank(c, text) > _name_rank(cur, text):  # a name found in the document beats an invented one; then the fuller record
            cur.name = c.name
        for f in ("component", "image", "host"):
            if not getattr(cur, f) and getattr(c, f):
                setattr(cur, f, getattr(c, f))
        for attr in ("ports", "volumes", "networks", "env_vars"):
            lst = getattr(cur, attr)
            lst += [v for v in getattr(c, attr) if v not in lst]


MERGERS = {
    "extract_system": _merge_system,
    "extract_relations": _merge_relations,
    "extract_data": _merge_data,
    "extract_scenarios": _merge_scenarios,
    "extract_deployment": _merge_deployment,
}

# What a stage owns in Entities: cleared before the chunk results are merged in (a stage run replaces its fields).
def reset_stage_fields(ent: Entities, stage: str) -> None:
    if stage == "extract_system":
        ent.system_name, ent.summary, ent.actors, ent.external_systems, ent.components, ent.assumptions = "", "", [], [], [], []
    elif stage == "extract_relations":
        ent.relations = []
    elif stage == "extract_data":
        ent.data_entities, ent.data_relations = [], []
    elif stage == "extract_scenarios":
        ent.scenarios = []
    elif stage == "extract_deployment":
        ent.deployment = Deployment()


# ---------------------------------------------------------------- relations must be supported by the text
_ITEM = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|\|)")


def text_units(text: str) -> list[str]:
    """Paragraphs, list items and table rows of a markdown document, lower-cased: the places where two names
    standing together mean that the document relates them."""
    units: list[str] = []
    cur: list[str] = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):  # a heading is its own unit, it does not glue to the next paragraph
            if cur:
                units.append(" ".join(cur))
                cur = []
            if line.strip():
                units.append(line.strip())
        elif _ITEM.match(line):
            if cur:
                units.append(" ".join(cur))
            cur = [line.strip()]
            if line.lstrip().startswith("|"):  # a table row is one unit
                units.append(cur[0])
                cur = []
        else:
            cur.append(line.strip())
    if cur:
        units.append(" ".join(cur))
    return [u.lower() for u in units]


def _words(name: str) -> list[str]:
    """Five-letter prefixes of the words of a name, so that "Printing" matches "Printer" and "Клиенты" matches "клиент"."""
    return [t[:5] for t in _tokens(name) if len(t) > 2]


def _variants(ent: Entities, name: str) -> list[list[str]]:
    """How an endpoint can be written in the text: its own name, or the name of one of the containers that run it."""
    names = [name] + [c.name for c in ent.deployment.containers if c.component == name]
    return [w for w in (_words(n) for n in names) if w]


def filter_relations_by_text(ent: Entities, text: str) -> int:
    """Drop relations whose two ends never stand together in one paragraph, list item or table row. Returns how many.

    Only for documents that were read in several chunks: each chunk adds its own "typical" links and their union
    accumulates relations the document never states. An endpoint that cannot be looked up (no word of three letters
    or more) is not judged: the relation stays.
    """
    units = text_units(text)
    src_cache: dict[str, list[list[str]]] = {}

    def variants(name: str) -> list[list[str]]:
        if name not in src_cache:
            src_cache[name] = _variants(ent, name)
        return src_cache[name]

    kept = []
    for r in ent.relations:
        a, b = variants(r.source), variants(r.target)
        if not a or not b or any(
            any(all(w in u for w in va) for va in a) and any(all(w in u for w in vb) for vb in b) for u in units
        ):
            kept.append(r)
    dropped = len(ent.relations) - len(kept)
    ent.relations = kept
    return dropped
