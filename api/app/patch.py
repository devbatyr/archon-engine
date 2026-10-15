from __future__ import annotations

import copy
import json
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


def _rename_in_texts(entities: Entities, old: str, new: str) -> None:
    """Free text (descriptions, messages, summary) keeps mentioning the old name unless it is replaced too."""
    pat = re.compile(rf"(?<![\w-]){re.escape(old)}(?![\w-])")

    def sub(text: str) -> str:
        return pat.sub(new, text) if text else text

    entities.summary = sub(entities.summary)
    entities.assumptions = [sub(a) for a in entities.assumptions]
    for item in (*entities.actors, *entities.external_systems, *entities.components):
        item.description = sub(item.description)
    for r in entities.relations:
        r.description = sub(r.description)
    for sc in entities.scenarios:
        for st in sc.steps:
            st.message = sub(st.message)


def cascade_rename_component(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    _rename_in_texts(entities, old_name, new_name)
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
                if new_name.isascii():  # technical names (container, image, network, volume) never become Cyrillic
                    cnt.name = new_name.lower().replace(" ", "-")


def cascade_rename_actor(entities: Entities, old_name: str, new_name: str) -> None:
    if not old_name or not new_name or old_name == new_name:
        return
    _rename_in_texts(entities, old_name, new_name)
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
    _rename_in_texts(entities, old_name, new_name)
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


def _check_ascii(what: str, *values: str) -> None:
    for v in values:
        if not v.isascii():
            raise PatchError(f"{what} '{v}' must be ASCII: container, image, network and volume names are technical identifiers.")


def _check_container_ascii(c: Container) -> None:
    _check_ascii("container name", c.name)
    _check_ascii("image", c.image)
    _check_ascii("network name", *c.networks)
    _check_ascii("volume name", *(v.split(":", 1)[0] for v in c.volumes))


def _tech_words(*texts: str) -> set[str]:
    words = {w.lower() for t in texts for w in re.findall(r"[A-Za-z][A-Za-z0-9.+]{2,}", t or "")}
    return words - GENERIC_TECH_WORDS


def _check_stale_containers(ent: Entities, replaced: list[tuple[str, str, str]]) -> None:
    """After a technology replacement the component's containers keep no old image and no container keeps old env_vars.

    Only technology words count as stale (old tech minus new tech), never words of the component name: renaming
    "Order Service" must not make the variable ORDER_DB_URL an error. The image is checked only for the containers of
    the replaced component; another component's python image is none of this patch's business.
    """
    problems: list[str] = []
    for old_name, old_tech, new_name in replaced:
        comp = next((c for c in ent.components if c.name == new_name), None)
        if comp is None:
            continue
        stale = _tech_words(old_tech) - _tech_words(comp.name, comp.tech)
        for cnt in ent.deployment.containers:
            fields = [("env_vars", " ".join(cnt.env_vars).lower())]
            if cnt.component == new_name:
                fields.insert(0, ("image", cnt.image.lower()))
            for field, text in fields:
                hit = next((w for w in sorted(stale) if w in text), None)
                if hit:
                    problems.append(f"container '{cnt.name}': {field} mention '{hit}' (component '{old_name}' -> '{new_name}')")
    if problems:
        raise PatchError(
            "Technology of a component was replaced, but stale traces of the old technology remain: "
            + "; ".join(problems)
            + ". Add operations: section=containers, op=update, target=<container name>, "
            "payload with corrected image and/or the full env_vars list (rename e.g. XXX_URL to the new technology)."
        )


_CRUD = {"add", "update", "remove", "rename"}
SUPPORTED_OPS: dict[str, set[str]] = {
    "system_name": {"add", "update", "rename"},
    "summary": {"add", "update"},
    "components": _CRUD,
    "actors": _CRUD,
    "external_systems": _CRUD,
    "data_entities": _CRUD,
    "relations": {"add", "update", "remove"},
    "data_relations": {"add", "update", "remove"},
    "scenarios": _CRUD,
    "containers": _CRUD,
    "deployment": _CRUD,
    "hosts": {"add", "remove"},
    "networks": {"add", "remove"},
    "volumes": {"add", "remove"},
}


def _record_rename(mapping: dict[str, str], old: str, new: str) -> None:
    """Keep mapping old-name -> current name, collapsing chains (A->B, B->C gives A->C)."""
    if not old or old == new:
        return
    for k, v in list(mapping.items()):
        if v == old:
            mapping[k] = new
    mapping.pop(new, None)
    mapping[old] = new


def _find(items: list[Any], name: str, mapping: dict[str, str], key: str = "name") -> Any | None:
    """Look an item up by its current name, falling back to a name it had earlier in this patch."""
    for cand in (name, mapping.get(name)):
        if cand:
            hit = next((x for x in items if getattr(x, key) == cand), None)
            if hit is not None:
                return hit
    return None


def _missing(sec: str, target: str, names: list[str]) -> PatchError:
    shown = ", ".join(f"'{n}'" for n in names[:40]) or "none"
    return PatchError(f"{sec}: target '{target}' not found. Existing: {shown}.")


def _split_pair(target: str) -> tuple[str, str] | None:
    if target.startswith("{"):  # the model sometimes pastes the whole relation as the target
        try:
            obj = json.loads(target)
            target = f"{obj['source']} -> {obj['target']}"
        except (ValueError, KeyError, TypeError):
            pass
    if "->" not in target:
        return None
    s, t = (p.strip() for p in target.split("->", 1))
    return s, t


def _pair_label(items: list[Any]) -> list[str]:
    return [f"{x.source} -> {x.target}" for x in items]


def _match_pairs(items: list[Any], src: str, tgt: str, mapping: dict[str, str]) -> list[Any]:
    srcs, tgts = {src, mapping.get(src, src)}, {tgt, mapping.get(tgt, tgt)}
    return [x for x in items if x.source in srcs and (not tgt or x.target in tgts)]


def _resolve_steps(steps: list[Any], mapping: dict[str, str]) -> list[Any]:
    out = []
    for st in steps:
        st = dict(st) if isinstance(st, dict) else st.model_dump()
        st["sender"] = mapping.get(st.get("sender", ""), st.get("sender", ""))
        st["receiver"] = mapping.get(st.get("receiver", ""), st.get("receiver", ""))
        out.append(st)
    return out


def _edge_payload(payload: dict[str, Any], target: str, mapping: dict[str, str]) -> dict[str, Any]:
    """Source/target of an edge come from the payload or from a 'A -> B' target; old names are resolved."""
    pair = _split_pair(target)
    p = dict(payload)
    if pair:
        p.setdefault("source", pair[0])
        p.setdefault("target", pair[1])
    for k in ("source", "target"):
        if k in p:
            p[k] = mapping.get(p[k], p[k])
    return p


def apply_entities_patch(entities: Entities, patch: EntitiesPatch) -> tuple[Entities, set[str]]:
    """Apply atomic patch operations to entities and return (updated_entities, touched_sections).

    Raises PatchError for an operation that cannot be applied (unknown target, unsupported op/section pair),
    so the caller can feed the message back to the LLM. Names renamed earlier in the same patch still resolve.
    """
    ent = copy.deepcopy(entities)
    touched: set[str] = set()
    replaced: list[tuple[str, str, str]] = []  # (old name, old tech, new name) of technology replacements
    names: dict[str, str] = {}  # components / actors / external systems: old name -> current name
    tables: dict[str, str] = {}
    cnts: dict[str, str] = {}
    scens: dict[str, str] = {}
    removed: set[str] = set()  # entities / tables removed earlier in this patch: their edges went with them

    for op in patch.operations:
        action = op.op.lower()
        sec = op.section.lower()
        target = op.target.strip()
        new_name = op.new_name.strip()
        payload = dict(op.payload or {})
        if action not in SUPPORTED_OPS.get(sec, set()):
            raise PatchError(
                f"Operation '{action}' is not supported for section '{sec}'. "
                f"Supported: {', '.join(sorted(SUPPORTED_OPS.get(sec, set()))) or 'none'}."
            )

        if sec == "system_name":
            value = new_name or payload.get("name") or target
            if not value:
                raise PatchError("system_name: new name is empty.")
            ent.system_name = value
            touched.add("system_name")

        elif sec == "summary":
            value = payload.get("summary") or target
            if not value:
                raise PatchError("summary: text is empty.")
            ent.summary = value
            touched.add("summary")

        elif sec in ("components", "actors", "external_systems"):
            touched.add(sec)
            items: list[Any] = getattr(ent, sec)
            model = {"components": Component, "actors": Actor, "external_systems": ExternalSystem}[sec]
            cascade = {
                "components": cascade_rename_component,
                "actors": cascade_rename_actor,
                "external_systems": cascade_rename_external_system,
            }[sec]
            if action == "add":
                payload.setdefault("name", target)
                new_item = model.model_validate(payload)
                idx = next((i for i, x in enumerate(items) if x.name == new_item.name), None)
                if idx is not None:
                    items[idx] = new_item
                else:
                    items.append(new_item)
                continue

            item = _find(items, target, names)
            if item is None:
                raise _missing(sec, target, [x.name for x in items])
            cur = item.name
            if action == "remove":
                removed.add(cur)
                removed.update(c.name for c in ent.deployment.containers if sec == "components" and cur in (c.component, c.name))
                setattr(ent, sec, [x for x in items if x is not item])
                ent.relations = [r for r in ent.relations if cur not in (r.source, r.target)]
                for s in ent.scenarios:
                    s.steps = [st for st in s.steps if cur not in (st.sender, st.receiver)]
                if sec == "components":
                    ent.deployment.containers = [c for c in ent.deployment.containers if c.component != cur and c.name != cur]
                touched.update(["relations", "scenarios"] + (["deployment"] if sec == "components" else []))
                continue

            rename_to = new_name or payload.get("name", "")
            if action == "rename" and not rename_to:
                raise PatchError(f"{sec}: rename of '{target}' needs new_name.")
            old_tech = getattr(item, "tech", "")
            if rename_to and rename_to != cur:
                if any(x.name == rename_to for x in items if x is not item):
                    raise PatchError(f"{sec}: cannot rename '{cur}' to '{rename_to}': that name already exists.")
                before = {id(c): c.name for c in ent.deployment.containers}
                item.name = rename_to
                cascade(ent, cur, rename_to)
                _record_rename(names, cur, rename_to)
                for c in ent.deployment.containers:
                    _record_rename(cnts, before[id(c)], c.name)
                touched.update(["relations", "scenarios"] + (["deployment"] if sec == "components" else []))
            _apply_fields(item, payload)
            if sec == "components" and "tech" in payload and item.tech != old_tech:
                replaced.append((cur, old_tech, item.name))

        elif sec in ("relations", "data_relations"):
            touched.add(sec)
            is_data = sec == "data_relations"
            items = ent.data_relations if is_data else ent.relations
            mapping = tables if is_data else names
            if action == "add":
                p = _edge_payload(payload, target, mapping)
                items.append((DataRelation if is_data else Relation).model_validate(p))
                continue
            pair = _split_pair(target)
            if action == "remove" and pair is None:
                cs = {target, mapping.get(target, target)}
                hits = [x for x in items if x.source in cs or x.target in cs]
            else:
                hits = _match_pairs(items, *(pair or (target, "")), mapping)
                if action == "update":
                    hits = hits[:1]
            if not hits and action == "remove" and {*(pair or (target, "")), *(mapping.get(n, n) for n in (pair or (target, "")))} & removed:
                continue  # already gone together with a removed endpoint
            if not hits:
                raise PatchError(
                    f"{sec}: relation '{target}' not found (use the form 'Source -> Target'). "
                    f"Existing: {', '.join(_pair_label(items)[:40]) or 'none'}."
                )
            if action == "remove":
                setattr(ent, sec, [x for x in items if not any(x is h for h in hits)])
            else:
                _apply_fields(hits[0], _edge_payload(payload, "", mapping), skip=())

        elif sec == "data_entities":
            touched.add(sec)
            if action == "add":
                payload.setdefault("name", target)
                new_tbl = DataEntity.model_validate(payload)
                ent.data_entities = [t for t in ent.data_entities if t.name != new_tbl.name] + [new_tbl]
                continue
            tbl = _find(ent.data_entities, target, tables)
            if tbl is None:
                raise _missing(sec, target, [t.name for t in ent.data_entities])
            cur = tbl.name
            if action == "remove":
                removed.add(cur)
                ent.data_entities = [t for t in ent.data_entities if t is not tbl]
                ent.data_relations = [dr for dr in ent.data_relations if cur not in (dr.source, dr.target)]
                touched.add("data_relations")
                continue
            rename_to = new_name or payload.get("name", "")
            if action == "rename" and not rename_to:
                raise PatchError(f"{sec}: rename of '{target}' needs new_name.")
            if rename_to and rename_to != cur:
                if any(t.name == rename_to for t in ent.data_entities if t is not tbl):
                    raise PatchError(f"{sec}: cannot rename '{cur}' to '{rename_to}': that name already exists.")
                tbl.name = rename_to
                cascade_rename_table(ent, cur, rename_to)
                _record_rename(tables, cur, rename_to)
                touched.add("data_relations")
            if "fields" in payload:
                tbl.fields = [DataField.model_validate(f) for f in payload["fields"]]

        elif sec == "scenarios":
            touched.add(sec)
            if action == "add":
                payload.setdefault("name", target)
                if "steps" in payload:
                    payload["steps"] = _resolve_steps(payload["steps"], names)
                new_s = Scenario.model_validate(payload)
                ent.scenarios = [s for s in ent.scenarios if s.name != new_s.name] + [new_s]
                continue
            scen = _find(ent.scenarios, target, scens)
            if scen is None:
                raise _missing(sec, target, [s.name for s in ent.scenarios])
            if action == "remove":
                ent.scenarios = [s for s in ent.scenarios if s is not scen]
                continue
            if "steps" in payload:
                scen.steps = [Step.model_validate(st) for st in _resolve_steps(payload["steps"], names)]
            rename_to = new_name or payload.get("name", "")
            if action == "rename" and not rename_to:
                raise PatchError(f"{sec}: rename of '{target}' needs new_name.")
            if rename_to and rename_to != scen.name:
                _record_rename(scens, scen.name, rename_to)
                scen.name = rename_to

        elif sec in ("deployment", "containers"):
            touched.add("deployment")
            if action == "add":
                payload.setdefault("name", target)
                if payload.get("component"):
                    payload["component"] = names.get(payload["component"], payload["component"])
                new_cnt = Container.model_validate(payload)
                _check_container_ascii(new_cnt)
                ent.deployment.containers = [c for c in ent.deployment.containers if c.name != new_cnt.name] + [new_cnt]
                continue
            cands = {target, cnts.get(target, ""), names.get(target, "")} - {""}
            hits = [c for c in ent.deployment.containers if c.name in cands or c.component in cands]
            if not hits and action == "remove" and cands & removed:
                continue  # the container went away together with its component
            if not hits:
                raise _missing(sec, target, [c.name for c in ent.deployment.containers])
            if action == "remove":
                ent.deployment.containers = [c for c in ent.deployment.containers if not any(c is h for h in hits)]
                continue
            c = hits[0]
            rename_to = new_name or payload.get("name", "")
            if action == "rename" and not rename_to:
                raise PatchError(f"{sec}: rename of '{target}' needs new_name.")
            if rename_to and rename_to != c.name:
                _record_rename(cnts, c.name, rename_to)
                c.name = rename_to
            if payload.get("component"):
                payload["component"] = names.get(payload["component"], payload["component"])
            _apply_fields(c, payload)
            _check_container_ascii(c)

        else:  # hosts, networks, volumes
            touched.add("deployment")
            lst = getattr(ent.deployment, sec)
            if action == "remove":
                if target not in lst:
                    raise _missing(sec, target, lst)
                setattr(ent.deployment, sec, [x for x in lst if x != target])
            else:
                val = new_name or payload.get("name") or target
                if not val:
                    raise PatchError(f"{sec}: name is empty.")
                if sec != "hosts":
                    _check_ascii(f"{sec[:-1]} name", val)
                if val not in lst:
                    lst.append(val)

    _check_stale_containers(ent, replaced)
    return ent, touched
