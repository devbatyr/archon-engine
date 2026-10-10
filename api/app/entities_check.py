from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from app.models import Entities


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
        {"cache", "database"},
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
]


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

    # 4. Component kinds by technology keywords
    for comp in entities.components:
        text = f"{comp.name} {comp.tech}".strip()
        for pattern, allowed_kinds, suggested_kind in TECH_KIND_RULES:
            if pattern.search(text) and comp.kind not in allowed_kinds:
                issues.append(
                    ValidationIssue(
                        severity="error",
                        stage="extract_system",
                        target=comp.name,
                        message=(
                            f"Component '{comp.name}' has kind '{comp.kind}' "
                            f"but tech/name matches {suggested_kind}."
                        ),
                    )
                )
                break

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
