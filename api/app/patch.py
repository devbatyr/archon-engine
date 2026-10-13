from __future__ import annotations

import copy
import logging
import re
from typing import Any

from .models import (
    Actor,
    Component,
    Container,
    DataEntity,
    DataField,
    DataRelation,
    Deployment,
    DiagramType,
    Entities,
    EntitiesPatch,
    ExternalSystem,
    PatchOperation,
    Relation,
    Scenario,
    Step,
)

log = logging.getLogger("archon.patch")


class PatchError(ValueError):
    """The patch cannot be applied as written; the message is fed back to the LLM repair loop."""


# words that say nothing about the concrete technology and so never count as "stale"
GENERIC_TECH_WORDS = {
    "service", "server", "api", "db", "database", "cluster", "broker", "queue", "cache", "worker",
    "gateway", "app", "web", "apache", "storage", "system",
}

SECTION_AFFECTED_DIAGRAMS: dict[str, set[DiagramType]] = {
    "system_name": {DiagramType.system_context},
    "actors": {DiagramType.system_context, DiagramType.container_services, DiagramType.data_flow_sequence},
    "external_systems": {DiagramType.system_context, DiagramType.container_services, DiagramType.data_flow_sequence},
    "components": {DiagramType.container_services, DiagramType.data_flow_sequence, DiagramType.deployment_runtime},
    "relations": {DiagramType.system_context, DiagramType.container_services},
    "data_entities": {DiagramType.data_model_erd},
    "data_relations": {DiagramType.data_model_erd},
    "scenarios": {DiagramType.data_flow_sequence},
    "deployment": {DiagramType.deployment_runtime},
    "containers": {DiagramType.deployment_runtime},
    "hosts": {DiagramType.deployment_runtime},
    "networks": {DiagramType.deployment_runtime},
    "volumes": {DiagramType.deployment_runtime},
}


def get_affected_diagrams(touched_sections: set[str]) -> set[DiagramType]:
    res: set[DiagramType] = set()
    for s in touched_sections:
        res.update(SECTION_AFFECTED_DIAGRAMS.get(s, set()))
    return res


def cascade_rename_component(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    for r in entities.relations:
        if r.source == old_name:
            r.source = new_name
        if r.target == old_name:
            r.target = new_name
    for s in entities.scenarios:
        for st in s.steps:
            if st.sender == old_name:
                st.sender = new_name
            if st.receiver == old_name:
                st.receiver = new_name
    if entities.deployment:
        for cnt in entities.deployment.containers:
            if cnt.component == old_name:
                cnt.component = new_name
            if cnt.name.lower() == old_name.lower() or cnt.name.lower().replace("-", " ") == old_name.lower():
                cnt.name = new_name.lower().replace(" ", "-")


def cascade_rename_actor(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    for r in entities.relations:
        if r.source == old_name:
            r.source = new_name
        if r.target == old_name:
            r.target = new_name
    for s in entities.scenarios:
        for st in s.steps:
            if st.sender == old_name:
                st.sender = new_name
            if st.receiver == old_name:
                st.receiver = new_name


def cascade_rename_external_system(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    for r in entities.relations:
        if r.source == old_name:
            r.source = new_name
        if r.target == old_name:
            r.target = new_name
    for s in entities.scenarios:
        for st in s.steps:
            if st.sender == old_name:
                st.sender = new_name
            if st.receiver == old_name:
                st.receiver = new_name


def cascade_rename_table(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    for dr in entities.data_relations:
        if dr.source == old_name:
            dr.source = new_name
        if dr.target == old_name:
            dr.target = new_name
    for tbl in entities.data_entities:
        for f in tbl.fields:
            if getattr(f, "references", "") == old_name:
                f.references = new_name


def _apply_fields(obj: Any, payload: dict[str, Any], skip: tuple[str, ...] = ("name",)) -> None:
    for k, v in payload.items():
        if k not in skip and hasattr(obj, k):
            setattr(obj, k, v)


def _tech_words(*texts: str) -> set[str]:
    words = {w.lower() for t in texts for w in re.findall(r"[A-Za-z][A-Za-z0-9.+]{2,}", t or "")}
    return words - GENERIC_TECH_WORDS


def _check_stale_containers(ent: Entities, replaced: list[tuple[str, str, str]]) -> None:
    """After a technology replacement the image/env_vars of the linked container must not name the old technology."""
    for old_name, old_tech, new_name in replaced:
        comp = next((c for c in ent.components if c.name == new_name), None)
        if comp is None:
            continue
        stale = _tech_words(old_name, old_tech) - _tech_words(comp.name, comp.tech)
        for cnt in ent.deployment.containers:
            if cnt.component != new_name:
                continue
            haystack = {"image": cnt.image.lower(), "env_vars": " ".join(cnt.env_vars).lower()}
            for field, text in haystack.items():
                hit = next((w for w in sorted(stale) if w in text), None)
                if hit:
                    raise PatchError(
                        f"Component '{old_name}' was replaced by '{new_name}', but container '{cnt.name}' still has "
                        f"{field} mentioning '{hit}'. Add an operation: section=containers, op=update, "
                        f"target='{cnt.name}', payload with corrected image and env_vars."
                    )


def apply_entities_patch(entities: Entities, patch: EntitiesPatch) -> tuple[Entities, set[str]]:
    """Apply atomic patch operations to entities and return (updated_entities, touched_sections)."""
    ent = copy.deepcopy(entities)
    touched: set[str] = set()
    replaced: list[tuple[str, str, str]] = []  # (old name, old tech, new name) of technology replacements

    for op in patch.operations:
        action = op.op.lower()
        sec = op.section.lower()
        target = op.target.strip()
        new_name = op.new_name.strip()
        payload = dict(op.payload or {})

        if sec == "system_name":
            ent.system_name = new_name or payload.get("name") or target
            touched.add("system_name")

        elif sec == "summary":
            ent.summary = payload.get("summary") or target
            touched.add("summary")

        elif sec == "components":
            touched.add("components")
            if action == "rename":
                rename_to = new_name or payload.get("name", "")
                c = next((c for c in ent.components if c.name == target), None)
                if c and rename_to:
                    old_tech = c.tech
                    c.name = rename_to
                    _apply_fields(c, payload)
                    cascade_rename_component(ent, target, rename_to)
                    touched.update(["relations", "scenarios", "deployment"])
                    if "tech" in payload and c.tech != old_tech:
                        replaced.append((target, old_tech, rename_to))
            elif action == "remove":
                ent.components = [c for c in ent.components if c.name != target]
                ent.relations = [r for r in ent.relations if r.source != target and r.target != target]
                for s in ent.scenarios:
                    s.steps = [st for st in s.steps if st.sender != target and st.receiver != target]
                if ent.deployment:
                    ent.deployment.containers = [cnt for cnt in ent.deployment.containers if cnt.component != target and cnt.name != target]
                touched.update(["relations", "scenarios", "deployment"])
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_c = Component.model_validate(payload)
                idx = next((i for i, c in enumerate(ent.components) if c.name == new_c.name), None)
                if idx is not None:
                    ent.components[idx] = new_c
                else:
                    ent.components.append(new_c)
            elif action == "update":
                c = next((c for c in ent.components if c.name == target), None)
                if c:
                    old_name, old_tech = c.name, c.tech
                    rename_to = new_name or payload.get("name")
                    if rename_to and rename_to != c.name:
                        cascade_rename_component(ent, c.name, rename_to)
                        c.name = rename_to
                        touched.update(["relations", "scenarios", "deployment"])
                    _apply_fields(c, payload)
                    if "tech" in payload and c.tech != old_tech:
                        replaced.append((old_name, old_tech, c.name))

        elif sec == "actors":
            touched.add("actors")
            if action == "rename":
                rename_to = new_name or payload.get("name", "")
                a = next((a for a in ent.actors if a.name == target), None)
                if a and rename_to:
                    a.name = rename_to
                    cascade_rename_actor(ent, target, rename_to)
                    touched.update(["relations", "scenarios"])
            elif action == "remove":
                ent.actors = [a for a in ent.actors if a.name != target]
                ent.relations = [r for r in ent.relations if r.source != target and r.target != target]
                for s in ent.scenarios:
                    s.steps = [st for st in s.steps if st.sender != target and st.receiver != target]
                touched.update(["relations", "scenarios"])
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_a = Actor.model_validate(payload)
                ent.actors = [a for a in ent.actors if a.name != new_a.name] + [new_a]
            elif action == "update":
                a = next((a for a in ent.actors if a.name == target), None)
                if a:
                    rename_to = new_name or payload.get("name")
                    if rename_to and rename_to != a.name:
                        cascade_rename_actor(ent, a.name, rename_to)
                        a.name = rename_to
                        touched.update(["relations", "scenarios"])
                    for k, v in payload.items():
                        if k != "name" and hasattr(a, k):
                            setattr(a, k, v)

        elif sec == "external_systems":
            touched.add("external_systems")
            if action == "rename":
                rename_to = new_name or payload.get("name", "")
                x = next((x for x in ent.external_systems if x.name == target), None)
                if x and rename_to:
                    x.name = rename_to
                    cascade_rename_external_system(ent, target, rename_to)
                    touched.update(["relations", "scenarios"])
            elif action == "remove":
                ent.external_systems = [x for x in ent.external_systems if x.name != target]
                ent.relations = [r for r in ent.relations if r.source != target and r.target != target]
                for s in ent.scenarios:
                    s.steps = [st for st in s.steps if st.sender != target and st.receiver != target]
                touched.update(["relations", "scenarios"])
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_x = ExternalSystem.model_validate(payload)
                ent.external_systems = [x for x in ent.external_systems if x.name != new_x.name] + [new_x]
            elif action == "update":
                x = next((x for x in ent.external_systems if x.name == target), None)
                if x:
                    rename_to = new_name or payload.get("name")
                    if rename_to and rename_to != x.name:
                        cascade_rename_external_system(ent, x.name, rename_to)
                        x.name = rename_to
                        touched.update(["relations", "scenarios"])
                    for k, v in payload.items():
                        if k != "name" and hasattr(x, k):
                            setattr(x, k, v)

        elif sec == "relations":
            touched.add("relations")
            if action == "remove":
                if "->" in target:
                    s, t = [p.strip() for p in target.split("->", 1)]
                    ent.relations = [r for r in ent.relations if not (r.source == s and r.target == t)]
                else:
                    ent.relations = [r for r in ent.relations if r.source != target and r.target != target]
            elif action == "add":
                new_r = Relation.model_validate(payload)
                ent.relations.append(new_r)
            elif action == "update":
                src = payload.get("source") or (target.split("->")[0].strip() if "->" in target else target)
                tgt = payload.get("target") or (target.split("->")[1].strip() if "->" in target else "")
                r = next((r for r in ent.relations if r.source == src and (not tgt or r.target == tgt)), None)
                if r:
                    for k, v in payload.items():
                        if hasattr(r, k):
                            setattr(r, k, v)

        elif sec == "data_entities":
            touched.add("data_entities")
            if action == "rename":
                rename_to = new_name or payload.get("name", "")
                t = next((t for t in ent.data_entities if t.name == target), None)
                if t and rename_to:
                    t.name = rename_to
                    cascade_rename_table(ent, target, rename_to)
                    touched.add("data_relations")
            elif action == "remove":
                ent.data_entities = [t for t in ent.data_entities if t.name != target]
                ent.data_relations = [dr for dr in ent.data_relations if dr.source != target and dr.target != target]
                touched.add("data_relations")
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_tbl = DataEntity.model_validate(payload)
                ent.data_entities = [t for t in ent.data_entities if t.name != new_tbl.name] + [new_tbl]
            elif action == "update":
                t = next((t for t in ent.data_entities if t.name == target), None)
                if t:
                    rename_to = new_name or payload.get("name")
                    if rename_to and rename_to != t.name:
                        cascade_rename_table(ent, t.name, rename_to)
                        t.name = rename_to
                        touched.add("data_relations")
                    if "fields" in payload:
                        t.fields = [DataField.model_validate(f) for f in payload["fields"]]

        elif sec == "data_relations":
            touched.add("data_relations")
            if action == "remove":
                if "->" in target:
                    s, t = [p.strip() for p in target.split("->", 1)]
                    ent.data_relations = [dr for dr in ent.data_relations if not (dr.source == s and dr.target == t)]
                else:
                    ent.data_relations = [dr for dr in ent.data_relations if dr.source != target and dr.target != target]
            elif action == "add":
                new_dr = DataRelation.model_validate(payload)
                ent.data_relations.append(new_dr)
            elif action == "update":
                src = payload.get("source") or (target.split("->")[0].strip() if "->" in target else target)
                tgt = payload.get("target") or (target.split("->")[1].strip() if "->" in target else "")
                dr = next((dr for dr in ent.data_relations if dr.source == src and (not tgt or dr.target == tgt)), None)
                if dr:
                    for k, v in payload.items():
                        if hasattr(dr, k):
                            setattr(dr, k, v)

        elif sec == "scenarios":
            touched.add("scenarios")
            if action == "remove":
                ent.scenarios = [s for s in ent.scenarios if s.name != target]
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_s = Scenario.model_validate(payload)
                ent.scenarios.append(new_s)
            elif action == "update":
                s = next((s for s in ent.scenarios if s.name == target), None)
                if s:
                    if "steps" in payload:
                        s.steps = [Step.model_validate(st) for st in payload["steps"]]
                    if "name" in payload or new_name:
                        s.name = new_name or payload["name"]

        elif sec in ("deployment", "containers"):
            touched.add("deployment")
            if not ent.deployment:
                ent.deployment = Deployment()
            if action == "remove":
                ent.deployment.containers = [c for c in ent.deployment.containers if c.name != target and c.component != target]
            elif action == "add":
                if "name" not in payload and target:
                    payload["name"] = target
                new_cnt = Container.model_validate(payload)
                ent.deployment.containers = [c for c in ent.deployment.containers if c.name != new_cnt.name] + [new_cnt]
            elif action == "update":
                c = next((c for c in ent.deployment.containers if c.name == target or c.component == target), None)
                if c:
                    rename_to = new_name or payload.get("name")
                    if rename_to:
                        c.name = rename_to
                    for k, v in payload.items():
                        if k != "name" and hasattr(c, k):
                            setattr(c, k, v)

        elif sec in ("hosts", "networks", "volumes"):
            touched.add("deployment")
            if not ent.deployment:
                ent.deployment = Deployment()
            lst = getattr(ent.deployment, sec)
            if action == "remove":
                setattr(ent.deployment, sec, [x for x in lst if x != target])
            elif action == "add":
                val = new_name or payload.get("name") or target
                if val and val not in lst:
                    lst.append(val)

    _check_stale_containers(ent, replaced)
    return ent, touched
