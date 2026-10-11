from __future__ import annotations

import copy
import logging
from typing import Any, TypeVar

from pydantic import BaseModel

from .config import Settings
from .errors import ExtractionError, LLMError
from .extraction_models import (
    DataExtraction,
    DeploymentExtraction,
    RelationsExtraction,
    ScenariosExtraction,
    SystemExtraction,
)
from .llm import LLMClient
from .models import (
    Actor,
    CallMetric,
    Component,
    Container,
    DataEntity,
    DataField,
    DataRelation,
    Deployment,
    Entities,
    ExternalSystem,
    Relation,
    Scenario,
    Step,
)
from .entities_check import (
    normalize_component_kinds_and_externals,
    repair_entities_deterministic,
    validate_entities,
)
from . import prompts, sanitize

log = logging.getLogger("archon.extract")

T = TypeVar("T", bound=BaseModel)


def clip_text(text: str, limit: int) -> tuple[str, bool]:
    """Keep head and tail of an over-long document (intro and conclusions matter most)."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.65)
    tail = limit - head
    return text[:head] + "\n\n[... middle of the document omitted ...]\n\n" + text[-tail:], True


def make_relations_schema(known_names: list[str]) -> dict[str, Any]:
    schema = copy.deepcopy(RelationsExtraction.model_json_schema())
    if known_names:
        schema["$defs"]["RelationExtraction"]["properties"]["source"]["enum"] = known_names
        schema["$defs"]["RelationExtraction"]["properties"]["target"]["enum"] = known_names
    return schema


def make_system_schema() -> dict[str, Any]:
    return copy.deepcopy(SystemExtraction.model_json_schema())


def make_data_schema() -> dict[str, Any]:
    return copy.deepcopy(DataExtraction.model_json_schema())


def make_scenarios_schema(known_names: list[str]) -> dict[str, Any]:
    schema = copy.deepcopy(ScenariosExtraction.model_json_schema())
    if known_names:
        schema["$defs"]["StepExtraction"]["properties"]["sender"]["enum"] = known_names
        schema["$defs"]["StepExtraction"]["properties"]["receiver"]["enum"] = known_names
    return schema


def make_deployment_schema(component_names: list[str]) -> dict[str, Any]:
    schema = copy.deepcopy(DeploymentExtraction.model_json_schema())
    if component_names:
        schema["$defs"]["ContainerExtraction"]["properties"]["component"]["enum"] = component_names
    return schema


async def _call_stage(
    llm: LLMClient,
    settings: Settings,
    stage_name: str,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model_cls: type[T],
    metrics: list[CallMetric],
    warnings: list[str],
    attempt: int = 1,
) -> T:
    """Execute a single structured extraction stage.

    No redundant inner JSON retry is performed: grammar constraints enforce valid JSON,
    and stage-level semantic repairs are handled by the validation repair loop.
    """
    try:
        res = await llm.generate(system_prompt, user_prompt, schema=schema)
    except LLMError as e:
        if getattr(e, "metric", None):
            metric = e.metric
            metric.stage = stage_name
            metric.attempt = attempt
            metrics.append(metric)
        raise ExtractionError(f"LLM generation failed during {stage_name}: {e}", metrics=metrics, warnings=warnings) from e

    duration_s = getattr(res, "duration_s", 0.0)
    metric = CallMetric(
        stage=stage_name,
        diagram=None,
        attempt=attempt,
        duration_s=duration_s,
        wait_s=getattr(res, "wait_s", 0.0),
        load_s=getattr(res, "load_s", 0.0),
        prompt_tokens=res.prompt_tokens,
        completion_tokens=res.completion_tokens,
        ok=True,
        error=None,
    )
    metrics.append(metric)

    if res.prompt_tokens and res.prompt_tokens >= settings.num_ctx - 64:
        warn = f"prompt for {stage_name} reached context limit (num_ctx={settings.num_ctx})"
        if warn not in warnings:
            warnings.append(warn)

    try:
        raw_json = sanitize.extract_json(res.text)
        return model_cls.model_validate_json(raw_json)
    except Exception as e:
        raise ExtractionError(f"Failed to parse {stage_name} JSON: {e}", metrics=metrics, warnings=warnings) from e


async def extract_entities(
    llm: LLMClient,
    settings: Settings,
    prompt: str,
    research: str,
) -> tuple[Entities, list[str], list[CallMetric]]:
    """Extract architectural entities in 5 targeted stages.

    Stages:
    1. System boundaries, actors, external systems, and components.
    2. Inter-entity relations (endpoints constrained to known entities).
    3. Data model (entities and foreign key relations).
    4. End-to-end scenarios (senders and receivers constrained to known entities).
    5. Deployment topology and containers (components constrained to known components).

    Returns (entities, warnings, metrics).
    """
    warnings: list[str] = []
    metrics: list[CallMetric] = []

    text, clipped = clip_text(research, settings.max_research_chars)
    if clipped:
        warnings.append(f"research.md was shortened to {settings.max_research_chars} chars to fit the context window")

    # Stage 1: System, actors, external systems, components
    sys_prompt = f"USER REQUEST:\n{prompt}\n\nRESEARCH DOCUMENT (markdown):\n{text}"
    sys_res = await _call_stage(
        llm,
        settings,
        "extract_system",
        prompts.STAGE1_SYSTEM,
        sys_prompt,
        SystemExtraction.model_json_schema(),
        SystemExtraction,
        metrics,
        warnings,
    )

    known_names = [a.name for a in sys_res.actors] + [x.name for x in sys_res.external_systems] + [c.name for c in sys_res.components]
    names_summary = (
        f"Actors: {', '.join(a.name for a in sys_res.actors) or 'None'}\n"
        f"External Systems: {', '.join(x.name for x in sys_res.external_systems) or 'None'}\n"
        f"Internal Components: {', '.join(c.name for c in sys_res.components)}"
    )

    # Stage 2: Relations
    rel_prompt = (
        f"SYSTEM: {sys_res.system_name}\n"
        f"KNOWN ENTITIES (source/target must be from this list):\n{names_summary}\n\n"
        f"USER REQUEST:\n{prompt}\n\n"
        f"RESEARCH DOCUMENT (markdown):\n{text}"
    )
    rel_res = await _call_stage(
        llm,
        settings,
        "extract_relations",
        prompts.STAGE2_RELATIONS,
        rel_prompt,
        make_relations_schema(known_names),
        RelationsExtraction,
        metrics,
        warnings,
    )

    # Stage 3: Data entities and relations
    data_prompt = (
        f"SYSTEM: {sys_res.system_name}\n"
        f"COMPONENTS:\n{', '.join(c.name for c in sys_res.components)}\n\n"
        f"USER REQUEST:\n{prompt}\n\n"
        f"RESEARCH DOCUMENT (markdown):\n{text}"
    )
    try:
        data_res = await _call_stage(
            llm,
            settings,
            "extract_data",
            prompts.STAGE3_DATA,
            data_prompt,
            DataExtraction.model_json_schema(),
            DataExtraction,
            metrics,
            warnings,
        )
    except Exception as e:
        log.warning("Stage extract_data failed: %s; falling back to empty data model", e)
        warnings.append(f"entities: data extraction skipped due to error: {e}")
        data_res = DataExtraction(data_entities=[], data_relations=[])

    # Stage 4: Scenarios
    scn_prompt = (
        f"SYSTEM: {sys_res.system_name}\n"
        f"KNOWN ENTITIES:\n{names_summary}\n\n"
        f"USER REQUEST:\n{prompt}\n\n"
        f"RESEARCH DOCUMENT (markdown):\n{text}"
    )
    try:
        scn_res = await _call_stage(
            llm,
            settings,
            "extract_scenarios",
            prompts.STAGE4_SCENARIOS,
            scn_prompt,
            make_scenarios_schema(known_names),
            ScenariosExtraction,
            metrics,
            warnings,
        )
    except (ExtractionError, LLMError) as e:
        log.warning("Stage extract_scenarios failed: %s; falling back to empty scenarios", e)
        warnings.append(f"entities: scenarios extraction skipped due to error: {e}")
        scn_res = ScenariosExtraction(scenarios=[])

    # Stage 5: Deployment
    comp_names = [c.name for c in sys_res.components]
    dep_prompt = (
        f"SYSTEM: {sys_res.system_name}\n"
        f"KNOWN COMPONENTS:\n{', '.join(comp_names)}\n\n"
        f"USER REQUEST:\n{prompt}\n\n"
        f"RESEARCH DOCUMENT (markdown):\n{text}"
    )
    try:
        dep_res = await _call_stage(
            llm,
            settings,
            "extract_deployment",
            prompts.STAGE5_DEPLOYMENT,
            dep_prompt,
            make_deployment_schema(comp_names),
            DeploymentExtraction,
            metrics,
            warnings,
        )
    except (ExtractionError, LLMError) as e:
        log.warning("Stage extract_deployment failed: %s; falling back to empty deployment", e)
        warnings.append(f"entities: deployment extraction skipped due to error: {e}")
        dep_res = DeploymentExtraction(hosts=[], containers=[], networks=[], volumes=[])

    entities = Entities(
        system_name=sys_res.system_name,
        summary=sys_res.summary,
        actors=[Actor(name=a.name, description=a.description) for a in sys_res.actors],
        external_systems=[ExternalSystem(name=x.name, description=x.description, protocol=x.protocol) for x in sys_res.external_systems],
        components=[Component(name=c.name, kind=c.kind, tech=c.tech, description=c.description) for c in sys_res.components],
        relations=[Relation(source=r.source, target=r.target, protocol=r.protocol, description=r.description, is_async=r.is_async, interaction=getattr(r, "interaction", "")) for r in rel_res.relations],
        data_entities=[
            DataEntity(
                name=de.name,
                fields=[DataField(name=f.name, type=f.type, key=f.key) for f in de.fields],
            )
            for de in data_res.data_entities
        ],
        data_relations=[
            DataRelation(source=dr.source, target=dr.target, cardinality=dr.cardinality, label=dr.label)
            for dr in data_res.data_relations
        ],
        scenarios=[
            Scenario(
                name=sc.name,
                steps=[Step(sender=st.sender, receiver=st.receiver, message=st.message, kind=st.kind) for st in sc.steps],
            )
            for sc in scn_res.scenarios
        ],
        deployment=Deployment(
            hosts=dep_res.hosts,
            containers=[
                Container(
                    name=cnt.name,
                    component=cnt.component,
                    image=cnt.image,
                    host=cnt.host,
                    ports=cnt.ports,
                    volumes=cnt.volumes,
                    networks=cnt.networks,
                    env_vars=cnt.env_vars,
                )
                for cnt in dep_res.containers
            ],
            networks=dep_res.networks,
            volumes=dep_res.volumes,
        ),
        assumptions=sys_res.assumptions,
    )

    # Deterministic normalization and integrity validation loop (Phase 1.5/1b)
    entities = normalize_component_kinds_and_externals(entities)
    val_res = validate_entities(entities)

    if not val_res.is_valid and settings.max_repair_attempts > 0:
        for repair_attempt in range(1, settings.max_repair_attempts + 1):
            stage_errors: dict[str, list[str]] = {}
            for err in val_res.errors:
                stage_errors.setdefault(err.stage, []).append(err.message)

            if "extract_system" in stage_errors:
                err_text = "\n".join(f"- {msg}" for msg in stage_errors["extract_system"])
                rep_sys_prompt = f"{sys_prompt}\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
                try:
                    sys_res = await _call_stage(
                        llm,
                        settings,
                        "extract_system",
                        prompts.STAGE1_SYSTEM,
                        rep_sys_prompt,
                        make_system_schema(),
                        SystemExtraction,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                    )
                    entities.system_name = sys_res.system_name
                    entities.summary = sys_res.summary
                    entities.actors = [Actor(name=a.name, description=a.description) for a in sys_res.actors]
                    entities.external_systems = [ExternalSystem(name=x.name, description=x.description, protocol=x.protocol) for x in sys_res.external_systems]
                    entities.components = [Component(name=c.name, kind=c.kind, tech=c.tech, description=c.description) for c in sys_res.components]
                    entities.assumptions = sys_res.assumptions
                except (ExtractionError, LLMError) as e:
                    log.warning("Repair extract_system attempt %d failed: %s", repair_attempt, e)

            if "extract_relations" in stage_errors:
                known_names = [a.name for a in entities.actors] + [x.name for x in entities.external_systems] + [c.name for c in entities.components]
                err_text = "\n".join(f"- {msg}" for msg in stage_errors["extract_relations"])
                rep_rel_prompt = f"{rel_prompt}\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
                try:
                    rel_res = await _call_stage(
                        llm,
                        settings,
                        "extract_relations",
                        prompts.STAGE2_RELATIONS,
                        rep_rel_prompt,
                        make_relations_schema(known_names),
                        RelationsExtraction,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                    )
                    entities.relations = [Relation(source=r.source, target=r.target, protocol=r.protocol, description=r.description, is_async=r.is_async, interaction=getattr(r, "interaction", "")) for r in rel_res.relations]
                except (ExtractionError, LLMError) as e:
                    log.warning("Repair extract_relations attempt %d failed: %s", repair_attempt, e)

            if "extract_data" in stage_errors:
                err_text = "\n".join(f"- {msg}" for msg in stage_errors["extract_data"])
                rep_data_prompt = f"{data_prompt}\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
                try:
                    data_res = await _call_stage(
                        llm,
                        settings,
                        "extract_data",
                        prompts.STAGE3_DATA,
                        rep_data_prompt,
                        make_data_schema(),
                        DataExtraction,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                    )
                    entities.data_entities = [
                        DataEntity(name=de.name, fields=[DataField(name=f.name, type=f.type, key=f.key) for f in de.fields])
                        for de in data_res.data_entities
                    ]
                    entities.data_relations = [
                        DataRelation(source=dr.source, target=dr.target, cardinality=dr.cardinality, label=dr.label)
                        for dr in data_res.data_relations
                    ]
                except (ExtractionError, LLMError) as e:
                    log.warning("Repair extract_data attempt %d failed: %s", repair_attempt, e)

            if "extract_scenarios" in stage_errors:
                known_names = [a.name for a in entities.actors] + [x.name for x in entities.external_systems] + [c.name for c in entities.components]
                err_text = "\n".join(f"- {msg}" for msg in stage_errors["extract_scenarios"])
                rep_scn_prompt = f"{scn_prompt}\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
                try:
                    scn_res = await _call_stage(
                        llm,
                        settings,
                        "extract_scenarios",
                        prompts.STAGE4_SCENARIOS,
                        rep_scn_prompt,
                        make_scenarios_schema(known_names),
                        ScenariosExtraction,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                    )
                    entities.scenarios = [
                        Scenario(name=sc.name, steps=[Step(sender=st.sender, receiver=st.receiver, message=st.message, kind=st.kind) for st in sc.steps])
                        for sc in scn_res.scenarios
                    ]
                except (ExtractionError, LLMError) as e:
                    log.warning("Repair extract_scenarios attempt %d failed: %s", repair_attempt, e)

            if "extract_deployment" in stage_errors:
                comp_names = [c.name for c in entities.components]
                err_text = "\n".join(f"- {msg}" for msg in stage_errors["extract_deployment"])
                rep_dep_prompt = f"{dep_prompt}\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
                try:
                    dep_res = await _call_stage(
                        llm,
                        settings,
                        "extract_deployment",
                        prompts.STAGE5_DEPLOYMENT,
                        rep_dep_prompt,
                        make_deployment_schema(comp_names),
                        DeploymentExtraction,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                    )
                    entities.deployment = Deployment(
                        hosts=dep_res.hosts,
                        containers=[
                            Container(
                                name=cnt.name,
                                component=cnt.component,
                                image=cnt.image,
                                host=cnt.host,
                                ports=cnt.ports,
                                volumes=cnt.volumes,
                                networks=cnt.networks,
                                env_vars=cnt.env_vars,
                            )
                            for cnt in dep_res.containers
                        ],
                        networks=dep_res.networks,
                        volumes=dep_res.volumes,
                    )
                except (ExtractionError, LLMError) as e:
                    log.warning("Repair extract_deployment attempt %d failed: %s", repair_attempt, e)

            entities = repair_entities_deterministic(entities)
            val_res = validate_entities(entities)
            if val_res.is_valid:
                break

    entities = repair_entities_deterministic(entities)
    val_res = validate_entities(entities)

    for err in val_res.errors:
        warnings.append(f"entities: {err.message}")
    for warn in val_res.warnings:
        warnings.append(f"entities: {warn.message}")

    return entities, warnings, metrics
