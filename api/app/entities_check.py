from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from .models import DataRelation, Entities, Relation


@dataclass
class ValidationIssue:
    severity: Literal["error", "warning"]
    stage: str
    message: str
    target: str | None = None


@dataclass
class ValidationResult:
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def error_messages(self) -> list[str]:
        return [i.message for i in self.errors]

    def warning_messages(self) -> list[str]:
        return [i.message for i in self.warnings]


TECH_KIND_RULES: list[tuple[re.Pattern, set[str], str]] = [
    (
        re.compile(r"\b(postgres|postgresql|mysql|clickhouse|mariadb|sqlite|mongo|mongodb)\b", re.IGNORECASE),
        {"database"},
        "database",
    ),
    (
        re.compile(r"\b(rabbit|rabbitmq|kafka|mqtt|activemq|nats)\b", re.IGNORECASE),
        {"broker", "queue"},
        "broker",
    ),
    (
        re.compile(r"\b(redis|memcached|valkey)\b", re.IGNORECASE),
        {"cache", "database", "broker", "queue"},
        "cache",
    ),
    (
        re.compile(r"\b(minio|s3|ceph)\b", re.IGNORECASE),
        {"object_storage"},
        "object_storage",
    ),
    (
        re.compile(r"\b(nginx|traefik|envoy|kong|caddy)\b", re.IGNORECASE),
        {"gateway"},
        "gateway",
    ),
    (
        re.compile(r"\b(spa|react|vue|angular|next\.?js|svelte|frontend)\b", re.IGNORECASE),
        {"frontend"},
        "frontend",
    ),
    (
        re.compile(r"\b(worker|consumer|celery)\b", re.IGNORECASE),
        {"worker", "service"},
        "worker",
    ),
    (
        re.compile(r"\b(service|microservice|monolith|backend|api)\b", re.IGNORECASE),
        {"service", "monolith", "worker", "gateway"},
        "service",
    ),
]


def resolve_kind(comp: Component) -> tuple[bool, str]:
    """Resolve component kind against rules.

    A kind is valid if it belongs to the union of allowed kinds across ALL matching rules.
    If invalid, suggested kind prioritizes matching rules on comp.name over comp.tech.
    Returns (is_valid, suggested_kind).
    """
    name_matches: list[tuple[set[str], str]] = []
    tech_matches: list[tuple[set[str], str]] = []

    for pattern, allowed_kinds, suggested in TECH_KIND_RULES:
        if pattern.search(comp.name):
            name_matches.append((allowed_kinds, suggested))
        if pattern.search(comp.tech or ""):
            tech_matches.append((allowed_kinds, suggested))

    all_matches = name_matches + tech_matches
    if not all_matches:
        return True, comp.kind

    union_allowed: set[str] = set()
    for allowed_kinds, _ in all_matches:
        union_allowed.update(allowed_kinds)

    if comp.kind in union_allowed:
        return True, comp.kind

    # Pick suggestion: priority to name matches, then tech matches
    suggested = name_matches[0][1] if name_matches else tech_matches[0][1]
    return False, suggested



def validate_entities(entities: Entities) -> ValidationResult:
    """Validate architectural entities graph consistency and integrity."""
    issues: list[ValidationIssue] = []

    # 1. Mandatory sections
    if not entities.components:
        issues.append(
            ValidationIssue(
                severity="error",
                stage="extract_system",
                message="Mandatory section 'components' is empty.",
            )
        )
    if not entities.relations:
        issues.append(
            ValidationIssue(
                severity="error",
                stage="extract_relations",
                message="Mandatory section 'relations' is empty.",
            )
        )
    if not entities.actors:
        issues.append(
            ValidationIssue(
                severity="warning",
                stage="extract_system",
                message="Section 'actors' is empty.",
            )
        )

    actor_names = {a.name for a in entities.actors}
    ext_names = {e.name for e in entities.external_systems}
    comp_names = {c.name for c in entities.components}
    known_entities = actor_names | ext_names | comp_names

    # 2. Relations endpoints
    comp_by_name = {c.name: c for c in entities.components}
    for rel in entities.relations:
        if rel.source not in known_entities:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_relations",
                    target=rel.source,
                    message=f"Relation source '{rel.source}' not found in actors, external systems, or components.",
                )
            )
        if rel.target not in known_entities:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_relations",
                    target=rel.target,
                    message=f"Relation target '{rel.target}' not found in actors, external systems, or components.",
                )
            )

        # REVIEW-1.8: Warning for suspicious actor relations
        if rel.source in actor_names:
            if rel.target in ext_names:
                issues.append(
                    ValidationIssue(
                        severity="warning",
                        stage="extract_relations",
                        target=f"{rel.source}->{rel.target}",
                        message=f"Suspicious relation: actor '{rel.source}' directly connects to external system '{rel.target}'.",
                    )
                )
            elif rel.target in comp_by_name:
                target_comp = comp_by_name[rel.target]
                if target_comp.kind in ("broker", "queue", "database", "cache"):
                    issues.append(
                        ValidationIssue(
                            severity="warning",
                            stage="extract_relations",
                            target=f"{rel.source}->{rel.target}",
                            message=f"Suspicious relation: actor '{rel.source}' directly connects to {target_comp.kind} '{rel.target}'.",
                        )
                    )

    # 3. Scenarios endpoints
    for scen in entities.scenarios:
        for step in scen.steps:
            if step.sender not in known_entities:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        stage="extract_scenarios",
                        target=step.sender,
                        message=f"Scenario '{scen.name}' step sender '{step.sender}' not found in known entities.",
                    )
                )
            if step.receiver not in known_entities:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        stage="extract_scenarios",
                        target=step.receiver,
                        message=f"Scenario '{scen.name}' step receiver '{step.receiver}' not found in known entities.",
                    )
                )

    # 4. Component kinds by technology keywords (REVIEW-1d.1: warning only, never error)
    for comp in entities.components:
        is_ok, suggested_kind = resolve_kind(comp)
        if not is_ok:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    stage="extract_system",
                    target=comp.name,
                    message=(
                        f"Component '{comp.name}' has kind '{comp.kind}' "
                        f"but tech/name suggests '{suggested_kind}'."
                    ),
                )
            )

    # 5. External systems duplicated in components
    ext_names_norm = {e.name.strip().lower(): e.name for e in entities.external_systems}
    for comp in entities.components:
        c_norm = comp.name.strip().lower()
        if c_norm in ext_names_norm:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_system",
                    target=comp.name,
                    message=f"External system '{ext_names_norm[c_norm]}' is duplicated as component '{comp.name}'.",
                )
            )

    # 6. Deployment checks
    network_names = set(entities.deployment.networks)
    for cnt in entities.deployment.containers:
        if cnt.name in network_names:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_deployment",
                    target=cnt.name,
                    message=f"Container name '{cnt.name}' collides with network name.",
                )
            )
        if network_names and not cnt.networks:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_deployment",
                    target=cnt.name,
                    message=f"Container '{cnt.name}' has no network assigned while networks are defined.",
                )
            )
        if cnt.component and cnt.component not in comp_names:
            issues.append(
                ValidationIssue(
                    severity="warning",
                    stage="extract_deployment",
                    target=cnt.name,
                    message=f"Container '{cnt.name}' references unknown component '{cnt.component}'.",
                )
            )

    # 6b. components that talk to each other but sit in disjoint docker networks (e.g. DB moved to an isolated net)
    nets_by_comp: dict[str, set[str]] = {}
    for cnt in entities.deployment.containers:
        if cnt.component and cnt.networks:
            nets_by_comp.setdefault(cnt.component, set()).update(cnt.networks)
    reported: set[tuple[str, str]] = set()
    for rel in entities.relations:
        src_nets, tgt_nets = nets_by_comp.get(rel.source), nets_by_comp.get(rel.target)
        if src_nets and tgt_nets and not (src_nets & tgt_nets) and (rel.source, rel.target) not in reported:
            reported.add((rel.source, rel.target))
            issues.append(
                ValidationIssue(
                    severity="warning",
                    stage="extract_deployment",
                    target=f"{rel.source}->{rel.target}",
                    message=(
                        f"Components '{rel.source}' and '{rel.target}' communicate but their containers share no network "
                        f"({', '.join(sorted(src_nets))} vs {', '.join(sorted(tgt_nets))})."
                    ),
                )
            )

    # 7. Data model relations and Foreign Keys
    data_entity_names = {d.name for d in entities.data_entities}
    for drel in entities.data_relations:
        if drel.source not in data_entity_names:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_data",
                    target=drel.source,
                    message=f"Data relation source '{drel.source}' not found in data_entities.",
                )
            )
        if drel.target not in data_entity_names:
            issues.append(
                ValidationIssue(
                    severity="error",
                    stage="extract_data",
                    target=drel.target,
                    message=f"Data relation target '{drel.target}' not found in data_entities.",
                )
            )

    for d in entities.data_entities:
        fk_fields = [f.name for f in d.fields if f.key == "FK"]
        if fk_fields:
            has_rel = any(drel.source == d.name or drel.target == d.name for drel in entities.data_relations)
            if not has_rel:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        stage="extract_data",
                        target=d.name,
                        message=f"Table '{d.name}' defines foreign key field(s) {fk_fields} but has no corresponding data_relation.",
                    )
                )

    return ValidationResult(issues=issues)


COMMON_NAME_SUFFIXES = [
    "cluster",
    "server",
    "service",
    "broker",
    "db",
    "database",
    "instance",
    "system",
    "кластер",
    "сервис",
    "сервер",
    "брокер",
    "бд",
    "база данных",
]


def normalize_component_names_grounded(
    entities: Entities,
    research_text: str = "",
    warnings: list[str] | None = None,
) -> None:
    """Ground and normalize component names against research text."""
    if not research_text or not entities.components:
        return
    text_lower = research_text.lower()

    for comp in entities.components:
        old_name = comp.name.strip()
        if not old_name:
            continue
        # Use word boundary search so short names like "API" don't match arbitrary words
        if re.search(rf"\b{re.escape(old_name)}\b", research_text, re.IGNORECASE):
            continue

        found_target: str | None = None

        # 1. Check if name ends with common suffix (e.g. "Kafka Cluster" -> "Apache Kafka" or "Kafka")
        for suffix in COMMON_NAME_SUFFIXES:
            pattern = rf"(?i)[-\s_]+{re.escape(suffix)}$"
            if re.search(pattern, old_name):
                candidate = re.sub(pattern, "", old_name).strip()
                if candidate and re.search(rf"\b{re.escape(candidate)}\b", research_text, re.IGNORECASE):
                    m_prefix = re.search(
                        rf"\b(?:Apache\s+)?{re.escape(candidate)}\b",
                        research_text,
                        re.IGNORECASE,
                    )
                    if m_prefix:
                        found_target = m_prefix.group(0)
                    else:
                        m = re.search(
                            rf"\b{re.escape(candidate)}\b",
                            research_text,
                            re.IGNORECASE,
                        )
                        found_target = m.group(0) if m else candidate
                    break

        # 2. Check hyphenated names like "postgres-db", "rabbitmq-broker"
        if not found_target and "-" in old_name:
            parts = [p.strip() for p in old_name.split("-") if p.strip()]
            for part in parts:
                if part.lower() not in COMMON_NAME_SUFFIXES and re.search(rf"\b{re.escape(part)}\b", research_text, re.IGNORECASE):
                    m = re.search(rf"\b{re.escape(part)}\b", research_text, re.IGNORECASE)
                    if m:
                        found_target = m.group(0)
                        break

        # 3. Check postgresql / postgres variants
        if not found_target and old_name.lower() in ("postgres", "postgresql"):
            m_pg = re.search(
                r"\b(?:PostgreSQL|Postgres)(?:\s+\d+)?\b",
                research_text,
                re.IGNORECASE,
            )
            if m_pg:
                found_target = m_pg.group(0)

        # 4. Check if version number is present in research text
        if not found_target:
            m_ver = re.search(
                rf"\b{re.escape(old_name)}(?:\s+\d+)\b",
                research_text,
                re.IGNORECASE,
            )
            if m_ver:
                found_target = m_ver.group(0)

        if found_target and found_target != old_name:
            # REVIEW-1d.4: Check for collision if found_target already exists among other components
            existing_comp = next((c for c in entities.components if c != comp and c.name == found_target), None)
            if existing_comp:
                if warnings is not None:
                    warnings.append(
                        f"entities: renaming component '{old_name}' -> '{found_target}' collides with existing component; merging"
                    )
                # Redirect references to existing component and drop comp later
                comp.name = found_target
            else:
                comp.name = found_target
                if warnings is not None:
                    warnings.append(
                        f"entities: normalized component name '{old_name}' -> '{found_target}' (grounded to research text)"
                    )
            for r in entities.relations:
                if r.source == old_name:
                    r.source = found_target
                if r.target == old_name:
                    r.target = found_target
            for scen in entities.scenarios:
                for step in scen.steps:
                    if step.sender == old_name:
                        step.sender = found_target
                    if step.receiver == old_name:
                        step.receiver = found_target
            for cnt in entities.deployment.containers:
                if cnt.component == old_name:
                    cnt.component = found_target
        else:
            if warnings is not None:
                warnings.append(f"entities: component '{old_name}' not found verbatim in research text")

    # Deduplicate components if collision merge occurred
    seen_comp_names: set[str] = set()
    deduped_comps = []
    for c in entities.components:
        if c.name not in seen_comp_names:
            seen_comp_names.add(c.name)
            deduped_comps.append(c)
    entities.components = deduped_comps


CONTAINER_SUFFIXES = [
    "-db",
    "-cache",
    "-broker",
    "-storage",
    "-service",
    "-cluster",
    "-app",
    "-worker",
    "-server",
    "-instance",
]


def is_name_in_text_normalized(name: str, text: str) -> bool:
    """Check if name appears in text, matching flexibly across case and separators (- / _ / space)."""
    if not name or not text:
        return False
    parts = [re.escape(p) for p in re.split(r"[-_\s]+", name.strip()) if p]
    if not parts:
        return False
    pattern = r"\b" + r"[-_\s]+".join(parts) + r"\b"
    return bool(re.search(pattern, text, re.IGNORECASE))


def normalize_container_names_grounded(
    entities: Entities,
    research_text: str = "",
    warnings: list[str] | None = None,
) -> None:
    """Ground and normalize container names against research text and networks.

    Handles functional suffixes generated by LLMs like 'postgres-db' -> 'postgres',
    'redis-cache' -> 'redis', 'rabbitmq-broker' -> 'rabbitmq', 'minio-storage' -> 'minio'.
    Also provides collision protection when renaming.
    """
    if not entities.deployment or not entities.deployment.containers:
        return

    # Check container names against research text or common container names
    for cnt in entities.deployment.containers:
        old_cnt_name = cnt.name.strip()
        if not old_cnt_name:
            continue

        # If name is already in text in normalized form (case, - / _ / space), keep it
        if research_text and is_name_in_text_normalized(old_cnt_name, research_text):
            continue

        found_candidate: str | None = None

        # 1. Strip common functional suffix
        for sfx in CONTAINER_SUFFIXES:
            if old_cnt_name.lower().endswith(sfx):
                cand = old_cnt_name[:-len(sfx)].strip()
                if cand:
                    # Check if cand appears in research text or is a known standard tech name
                    if not research_text or is_name_in_text_normalized(cand, research_text) or cand.lower() in ("postgres", "redis", "rabbitmq", "minio", "kafka"):
                        found_candidate = cand.lower()
                        break

        # 2. Check if name contains hyphen and one part is standard infra service
        if not found_candidate and "-" in old_cnt_name:
            parts = [p.strip().lower() for p in old_cnt_name.split("-") if p.strip()]
            for p in parts:
                if p in ("postgres", "redis", "rabbitmq", "minio", "kafka", "traefik", "nginx"):
                    if not research_text or is_name_in_text_normalized(p, research_text):
                        found_candidate = p
                        break

        if found_candidate and found_candidate != old_cnt_name:
            cnt.name = found_candidate
            if warnings is not None:
                warnings.append(
                    f"entities: normalized container name '{old_cnt_name}' -> '{found_candidate}' (grounded to research text)"
                )

    # Collision protection: deduplicate / merge containers with identical names
    seen_names: dict[str, Any] = {}
    deduped_containers = []
    for cnt in entities.deployment.containers:
        if cnt.name in seen_names:
            if warnings is not None:
                warnings.append(f"entities: duplicate container '{cnt.name}' detected after grounding; merging")
            # Merge networks
            existing = seen_names[cnt.name]
            for net in cnt.networks:
                if net not in existing.networks:
                    existing.networks.append(net)
        else:
            seen_names[cnt.name] = cnt
            deduped_containers.append(cnt)
    entities.deployment.containers = deduped_containers


def normalize_component_kinds_and_externals(entities: Entities) -> Entities:
    """Normalize component kinds by tech keywords and remove duplicate external systems."""
    ext_names_norm = {e.name.strip().lower() for e in entities.external_systems}
    entities.components = [
        c for c in entities.components if c.name.strip().lower() not in ext_names_norm
    ]
    for comp in entities.components:
        is_ok, suggested_kind = resolve_kind(comp)
        if not is_ok:
            comp.kind = suggested_kind  # type: ignore[assignment]
    return entities


def is_broker_component(comp_name: str, comp_by_name: dict[str, Component]) -> bool:
    """Check if component is a message broker or queue, prioritizing kind over name."""
    comp = comp_by_name.get(comp_name)
    if not comp:
        return False
    if comp.kind in ("broker", "queue"):
        return True
    return any(w in comp.name.lower() for w in ("broker", "queue", "kafka", "rabbitmq"))


def normalize_relations_direction(entities: Entities, warnings: list[str] | None = None) -> None:
    """Normalize async relation directions: broker -> consumer for consumes, producer -> broker for publishes."""
    comp_by_name = {c.name: c for c in entities.components}
    for r in entities.relations:
        interaction = getattr(r, "interaction", "")
        if interaction == "consumes":
            if is_broker_component(r.target, comp_by_name):
                r.source, r.target = r.target, r.source
            elif is_broker_component(r.source, comp_by_name):
                pass
            else:
                if warnings is not None:
                    warnings.append(
                        f"entities: relation {r.source}->{r.target} has interaction='consumes' but target is not a broker; keeping original direction"
                    )
        elif interaction == "publishes":
            if is_broker_component(r.source, comp_by_name) and not is_broker_component(r.target, comp_by_name):
                r.source, r.target = r.target, r.source


def get_table_fk_bases(table_name: str) -> set[str]:
    """Derive common FK column base names and stems from a table name."""
    name = table_name.lower().strip()
    bases = {name, f"{name}_id", f"{name}id"}
    if name.endswith("ies") and len(name) > 3:
        stem = name[:-3] + "y"
        bases.update({stem, f"{stem}_id", f"{stem}id"})
    elif name.endswith("sses") and len(name) > 4:
        stem = name[:-2]
        bases.update({stem, f"{stem}_id", f"{stem}id"})
    elif name.endswith("ses") and len(name) > 3:
        stem = name[:-2]
        bases.update({stem, f"{stem}_id", f"{stem}id"})
    elif name.endswith("s") and len(name) > 1:
        stem = name[:-1]
        bases.update({stem, f"{stem}_id", f"{stem}id"})
    return bases


def normalize_data_relations_direction(entities: Entities) -> None:
    """Normalize data relations direction: source is ALWAYS parent/referenced table, target is ALWAYS table with FK."""
    tables_map = {d.name: d.fields for d in entities.data_entities}
    normalized: list[DataRelation] = []
    for dr in entities.data_relations:
        dr_source = dr.source
        dr_target = dr.target
        card = dr.cardinality

        source_fields = tables_map.get(dr_source, [])
        target_fields = tables_map.get(dr_target, [])

        # Priority 1: check explicit field.references
        source_ref_target = any(
            f.key == "FK" and getattr(f, "references", "").strip().lower() == dr_target.lower()
            for f in source_fields
        )
        target_ref_source = any(
            f.key == "FK" and getattr(f, "references", "").strip().lower() == dr_source.lower()
            for f in target_fields
        )

        # Priority 2: fallback heuristic with accurate stems
        target_bases = get_table_fk_bases(dr_target)
        source_bases = get_table_fk_bases(dr_source)

        source_has_fk_to_target = source_ref_target or any(
            f.key == "FK" and (f.name.lower() in target_bases or any(b in f.name.lower() for b in target_bases))
            for f in source_fields
        )
        target_has_fk_to_source = target_ref_source or any(
            f.key == "FK" and (f.name.lower() in source_bases or any(b in f.name.lower() for b in source_bases))
            for f in target_fields
        )

        should_invert = False
        if source_has_fk_to_target and not target_has_fk_to_source:
            should_invert = True
        elif card == "N:1":
            should_invert = True

        if should_invert:
            dr_source, dr_target = dr_target, dr_source
            if card == "N:1":
                card = "1:N"

        normalized.append(
            DataRelation(source=dr_source, target=dr_target, cardinality=card, label=dr.label)
        )
    entities.data_relations = normalized


def deduplicate_relations(relations: list[Relation]) -> list[Relation]:
    """Deduplicate relations by (source, target), merging protocols, descriptions and flags."""
    deduped: dict[tuple[str, str], Relation] = {}
    for r in relations:
        key = (r.source, r.target)
        if key not in deduped:
            deduped[key] = Relation(
                source=r.source,
                target=r.target,
                protocol=r.protocol,
                description=r.description,
                is_async=r.is_async,
                interaction=r.interaction,
            )
        else:
            existing = deduped[key]
            # Merge protocols preserving order and uniqueness
            p_parts: list[str] = []
            for raw in (existing.protocol, r.protocol):
                for p in raw.split(","):
                    p_clean = p.strip()
                    if p_clean and p_clean not in p_parts:
                        p_parts.append(p_clean)
            existing.protocol = ", ".join(p_parts)

            # Merge descriptions
            if not existing.description:
                existing.description = r.description
            elif r.description and r.description not in existing.description:
                existing.description = f"{existing.description}; {r.description}"

            # Merge is_async
            existing.is_async = existing.is_async or r.is_async

            # Merge interaction
            if not existing.interaction:
                existing.interaction = r.interaction

    return list(deduped.values())


def repair_entities_deterministic(
    entities: Entities,
    warnings: list[str] | None = None,
    research_text: str = "",
) -> Entities:
    """Apply deterministic graph fixes to entities without LLM."""
    if isinstance(warnings, str):
        if not research_text:
            research_text = warnings
        warnings = []
    elif warnings is None:
        warnings = []

    normalize_component_names_grounded(entities, research_text=research_text, warnings=warnings)
    normalize_component_kinds_and_externals(entities)

    # 3. Normalize relation directions by interaction
    normalize_relations_direction(entities, warnings=warnings)

    # 4. Remove dangling relations and suspicious actor relations
    actor_names = {a.name for a in entities.actors}
    ext_names = {e.name for e in entities.external_systems}
    comp_by_name = {c.name: c for c in entities.components}
    known_entities = actor_names | ext_names | set(comp_by_name.keys())

    valid_relations = []
    dropped_suspicious = []
    dropped_dangling = []
    for r in entities.relations:
        if r.source not in known_entities or r.target not in known_entities:
            dropped_dangling.append(f"{r.source}->{r.target}")
            continue

        # Suspicious actor relations: actor <-> external system
        if (r.source in actor_names and r.target in ext_names) or (r.target in actor_names and r.source in ext_names):
            act_n = r.source if r.source in actor_names else r.target
            ext_n = r.target if r.source in actor_names else r.source
            dropped_suspicious.append(f"actor '{act_n}' <-> external system '{ext_n}'")
            continue

        # Suspicious actor relations: actor <-> database / broker / queue / cache
        tgt_comp = comp_by_name.get(r.target)
        src_comp = comp_by_name.get(r.source)
        if r.source in actor_names and tgt_comp and tgt_comp.kind in ("broker", "queue", "database", "cache"):
            dropped_suspicious.append(f"actor '{r.source}' <-> {tgt_comp.kind} '{r.target}'")
            continue
        if r.target in actor_names and src_comp and src_comp.kind in ("broker", "queue", "database", "cache"):
            dropped_suspicious.append(f"actor '{r.target}' <-> {src_comp.kind} '{r.source}'")
            continue

        valid_relations.append(r)

    if dropped_dangling:
        warnings.append(f"entities: dropped {len(dropped_dangling)} dangling relations: {', '.join(dropped_dangling)}")
    if dropped_suspicious:
        warnings.append(
            f"entities: dropped {len(dropped_suspicious)} suspicious actor relations: {', '.join(dropped_suspicious)}"
        )
    entities.relations = deduplicate_relations(valid_relations)

    # 5. Remove dangling scenario steps
    total_dropped_steps = 0
    dangling_steps = []
    for scen in entities.scenarios:
        valid_steps = [
            s for s in scen.steps
            if s.sender in known_entities and s.receiver in known_entities
        ]
        diff = len(scen.steps) - len(valid_steps)
        if diff > 0:
            total_dropped_steps += diff
            for s in scen.steps:
                if s.sender not in known_entities or s.receiver not in known_entities:
                    dangling_steps.append(f"{s.sender}->{s.receiver} in {scen.name}")
        scen.steps = valid_steps
    if total_dropped_steps > 0:
        warnings.append(f"entities: dropped {total_dropped_steps} dangling scenario steps: {', '.join(dangling_steps)}")

    # 6. Deployment fixes
    normalize_container_names_grounded(entities, research_text=research_text, warnings=warnings)
    net_names = set(entities.deployment.networks)
    for cnt in entities.deployment.containers:
        if cnt.name in net_names:
            cnt.name = f"{cnt.name}-cnt"
        if net_names and not cnt.networks:
            cnt.networks = [entities.deployment.networks[0]]

    # 7. Remove dangling data relations and normalize directions
    data_table_names = {d.name for d in entities.data_entities}
    valid_data_rels = [
        dr for dr in entities.data_relations
        if dr.source in data_table_names and dr.target in data_table_names
    ]
    dropped_dr = len(entities.data_relations) - len(valid_data_rels)
    if dropped_dr > 0:
        dangling_dr = [
            f"{dr.source}->{dr.target}"
            for dr in entities.data_relations
            if dr.source not in data_table_names or dr.target not in data_table_names
        ]
        warnings.append(f"entities: dropped {dropped_dr} dangling data relations: {', '.join(dangling_dr)}")
    entities.data_relations = valid_data_rels
    normalize_data_relations_direction(entities)

    # 7. Synthesize missing data_relation per FK field if parent table is identifiable
    for d in entities.data_entities:
        for f in d.fields:
            if f.key != "FK":
                continue
            parent_table: str | None = None
            ref = getattr(f, "references", "").strip()
            # 1. Explicit reference
            if ref:
                for tname in data_table_names:
                    if tname.lower() == ref.lower():
                        parent_table = tname
                        break
            # 2. Self-reference check: parent_id, prev_id
            if not parent_table and f.name.lower() in ("parent_id", "prev_id", "root_id"):
                parent_table = d.name

            # 3. Fallback heuristic from FK name
            if not parent_table:
                fk_clean = re.sub(r"(_id|Id)$", "", f.name).strip().lower()
                for other_name in data_table_names:
                    other_bases = get_table_fk_bases(other_name)
                    if fk_clean in other_bases or f.name.lower() in other_bases:
                        parent_table = other_name
                        break

            if parent_table:
                already_has_rel = any(
                    (dr.source == parent_table and dr.target == d.name)
                    or (dr.source == d.name and dr.target == parent_table)
                    for dr in entities.data_relations
                )
                if not already_has_rel:
                    entities.data_relations.append(
                        DataRelation(source=parent_table, target=d.name, cardinality="1:N", label=f.name)
                    )

    return entities

