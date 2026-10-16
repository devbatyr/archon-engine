from __future__ import annotations

import copy
from dataclasses import dataclass, field
import logging
from typing import Any, Callable, TypeVar

from pydantic import BaseModel

from .config import Settings
from .errors import ExtractionError, LLMError
from .extraction_models import (
    DataExtraction,
    DeploymentExtraction,
    LocalizedDescriptions,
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
from .chunking import MERGERS, filter_relations_by_text, reset_stage_fields, select_chunks, split_chunks

log = logging.getLogger("archon.extract")

T = TypeVar("T", bound=BaseModel)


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
        prompt_eval_s=getattr(res, "prompt_eval_s", 0.0),
        eval_s=getattr(res, "eval_s", 0.0),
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


@dataclass
class StageSpec:
    name: str
    system_prompt: str
    build_user_prompt: Callable[..., str]  # (prompt, text, entities, lang=None, known=None)
    build_schema: Callable[[Entities], dict[str, Any]]
    model_cls: type[BaseModel]
    apply_to_entities: Callable[[Entities, Any], None]
    depends_on: list[str] = field(default_factory=list)


def _apply_system(ent: Entities, res: SystemExtraction) -> None:
    ent.system_name = res.system_name
    ent.summary = res.summary
    ent.actors = [Actor(name=a.name, description=a.description) for a in res.actors]
    ent.external_systems = [ExternalSystem(name=x.name, description=x.description, protocol=x.protocol) for x in res.external_systems]
    ent.components = [Component(name=c.name, kind=c.kind, tech=c.tech, description=c.description) for c in res.components]
    ent.assumptions = res.assumptions


def _apply_relations(ent: Entities, res: RelationsExtraction) -> None:
    ent.relations = [
        Relation(
            source=r.source,
            target=r.target,
            protocol=r.protocol,
            description=r.description,
            is_async=r.is_async,
            interaction=getattr(r, "interaction", ""),
        )
        for r in res.relations
    ]


def _apply_data(ent: Entities, res: DataExtraction) -> None:
    ent.data_entities = [
        DataEntity(
            name=de.name,
            fields=[
                DataField(
                    name=f.name,
                    type=f.type,
                    key=f.key,
                    references=getattr(f, "references", ""),
                )
                for f in de.fields
            ],
        )
        for de in res.data_entities
    ]
    ent.data_relations = [
        DataRelation(source=dr.source, target=dr.target, cardinality=dr.cardinality, label=dr.label)
        for dr in res.data_relations
    ]


def _apply_scenarios(ent: Entities, res: ScenariosExtraction) -> None:
    ent.scenarios = [
        Scenario(
            name=sc.name,
            steps=[Step(sender=st.sender, receiver=st.receiver, message=st.message, kind=st.kind) for st in sc.steps],
        )
        for sc in res.scenarios
    ]


def _apply_deployment(ent: Entities, res: DeploymentExtraction) -> None:
    ent.deployment = Deployment(
        hosts=res.hosts,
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
            for cnt in res.containers
        ],
        networks=res.networks,
        volumes=res.volumes,
    )


def _base_user_prefix(prompt: str, text: str) -> str:
    return f"RESEARCH DOCUMENT (markdown):\n{text}\n\nUSER REQUEST:\n{prompt}"


def _build_system_prompt(prompt: str, text: str, ent: Entities, lang: str | None = None, known: Entities | None = None) -> str:
    lang_inst = prompts.language_instruction(lang or prompts.detect_document_language(text))
    return (
        f"{_base_user_prefix(prompt, text)}\n\n"
        f"INSTRUCTION:\n{prompts.STAGE1_INSTRUCTION}\n\n"
        f"{lang_inst}"
        f"{prompts.known_entities_block(known)}"
    )


def _build_relations_prompt(prompt: str, text: str, ent: Entities, lang: str | None = None, known: Entities | None = None) -> str:
    known_summary = (
        f"Actors: {', '.join(a.name for a in ent.actors) or 'None'}\n"
        f"External Systems: {', '.join(x.name for x in ent.external_systems) or 'None'}\n"
        f"Internal Components: {', '.join(c.name for c in ent.components)}"
    )
    return (
        f"{_base_user_prefix(prompt, text)}\n\n"
        f"INSTRUCTION:\n{prompts.STAGE2_INSTRUCTION}\n\n"
        f"SYSTEM: {ent.system_name}\n"
        f"KNOWN ENTITIES (source/target must be from this list):\n{known_summary}"
    )


def _build_data_prompt(prompt: str, text: str, ent: Entities, lang: str | None = None, known: Entities | None = None) -> str:
    return (
        f"{_base_user_prefix(prompt, text)}\n\n"
        f"INSTRUCTION:\n{prompts.STAGE3_INSTRUCTION}\n\n"
        f"SYSTEM: {ent.system_name}\n"
        f"COMPONENTS:\n{', '.join(c.name for c in ent.components)}"
    )


def _build_scenarios_prompt(prompt: str, text: str, ent: Entities, lang: str | None = None, known: Entities | None = None) -> str:
    lang_inst = prompts.language_instruction(lang or prompts.detect_document_language(text))
    known_summary = (
        f"Actors: {', '.join(a.name for a in ent.actors) or 'None'}\n"
        f"External Systems: {', '.join(x.name for x in ent.external_systems) or 'None'}\n"
        f"Internal Components: {', '.join(c.name for c in ent.components)}"
    )
    return (
        f"{_base_user_prefix(prompt, text)}\n\n"
        f"INSTRUCTION:\n{prompts.STAGE4_INSTRUCTION}\n\n"
        f"{lang_inst}\n\n"
        f"SYSTEM: {ent.system_name}\n"
        f"KNOWN ENTITIES:\n{known_summary}"
    )


def _build_deployment_prompt(prompt: str, text: str, ent: Entities, lang: str | None = None, known: Entities | None = None) -> str:
    comp_names = [c.name for c in ent.components]
    return (
        f"{_base_user_prefix(prompt, text)}\n\n"
        f"INSTRUCTION:\n{prompts.STAGE5_INSTRUCTION}\n\n"
        f"SYSTEM: {ent.system_name}\n"
        f"KNOWN COMPONENTS:\n{', '.join(comp_names)}"
    )


STAGES: list[StageSpec] = [
    StageSpec(
        name="extract_system",
        system_prompt=prompts.EXTRACTION_COMMON_SYSTEM,
        build_user_prompt=_build_system_prompt,
        build_schema=lambda ent: make_system_schema(),
        model_cls=SystemExtraction,
        apply_to_entities=_apply_system,
        depends_on=[],
    ),
    StageSpec(
        name="extract_relations",
        system_prompt=prompts.EXTRACTION_COMMON_SYSTEM,
        build_user_prompt=_build_relations_prompt,
        build_schema=lambda ent: make_relations_schema([a.name for a in ent.actors] + [x.name for x in ent.external_systems] + [c.name for c in ent.components]),
        model_cls=RelationsExtraction,
        apply_to_entities=_apply_relations,
        depends_on=["extract_system"],
    ),
    StageSpec(
        name="extract_data",
        system_prompt=prompts.EXTRACTION_COMMON_SYSTEM,
        build_user_prompt=_build_data_prompt,
        build_schema=lambda ent: make_data_schema(),
        model_cls=DataExtraction,
        apply_to_entities=_apply_data,
        depends_on=[],
    ),
    StageSpec(
        name="extract_scenarios",
        system_prompt=prompts.EXTRACTION_COMMON_SYSTEM,
        build_user_prompt=_build_scenarios_prompt,
        build_schema=lambda ent: make_scenarios_schema([a.name for a in ent.actors] + [x.name for x in ent.external_systems] + [c.name for c in ent.components]),
        model_cls=ScenariosExtraction,
        apply_to_entities=_apply_scenarios,
        depends_on=["extract_system"],
    ),
    StageSpec(
        name="extract_deployment",
        system_prompt=prompts.EXTRACTION_COMMON_SYSTEM,
        build_user_prompt=_build_deployment_prompt,
        build_schema=lambda ent: make_deployment_schema([c.name for c in ent.components]),
        model_cls=DeploymentExtraction,
        apply_to_entities=_apply_deployment,
        depends_on=["extract_system"],
    ),
]

STAGE_MAP: dict[str, StageSpec] = {s.name: s for s in STAGES}


def _known_names(ent: Entities) -> list[str]:
    return [a.name for a in ent.actors] + [x.name for x in ent.external_systems] + [c.name for c in ent.components]


async def _execute_stage(
    stage: StageSpec,
    llm: LLMClient,
    settings: Settings,
    prompt: str,
    text: str,
    entities: Entities,
    metrics: list[CallMetric],
    warnings: list[str],
    attempt: int = 1,
    error_messages: list[str] | None = None,
) -> bool:
    """Run one stage over the whole document.

    A document that fits `max_research_chars` is one chunk and one call. A longer one is split along its
    headings: the stage reads every chunk (stage 1) or the relevant ones (the rest), and the results are
    merged by code with deduplication by normalized name.
    """
    all_chunks = split_chunks(text, settings.max_research_chars)
    chunks = select_chunks(all_chunks, stage.name, _known_names(entities))
    lang = prompts.detect_document_language(text) if len(all_chunks) > 1 else None  # one language for all chunks
    suffix = ""
    if error_messages:
        err_text = "\n".join(f"- {msg}" for msg in error_messages)
        suffix = f"\n\nPREVIOUS EXTRACTION HAD ERRORS:\n{err_text}\nPlease fix these errors and re-extract:"
    schema = stage.build_schema(entities)
    parts: list[Entities] = []
    failure: Exception | None = None
    seen = Entities()  # stage 1 reads the chunks one after another and tells each one what the earlier ones found
    for i, chunk in enumerate(chunks, 1):
        known = seen if stage.name == "extract_system" and len(chunks) > 1 and (seen.actors or seen.external_systems or seen.components) else None
        user_prompt = stage.build_user_prompt(prompt, chunk, entities, lang=lang, known=known) + suffix
        try:
            res = await _call_stage(
                llm, settings, stage.name, stage.system_prompt, user_prompt, schema, stage.model_cls, metrics, warnings, attempt=attempt,
            )
        except (ExtractionError, LLMError) as e:
            failure = failure or e
            log.warning("Stage %s attempt %d failed on chunk %d/%d: %s", stage.name, attempt, i, len(chunks), e)
            if len(chunks) > 1 and attempt == 1:
                warnings.append(f"entities: {stage.name} skipped chunk {i}/{len(chunks)} due to error: {e}")
            continue
        if len(chunks) == 1:
            stage.apply_to_entities(entities, res)
            return True
        part = Entities()
        stage.apply_to_entities(part, res)
        parts.append(part)
        if stage.name == "extract_system":
            MERGERS[stage.name](seen, part, text)
    if not parts:
        if stage.name == "extract_system" and attempt == 1 and failure is not None:
            raise failure
        if attempt == 1 and len(chunks) == 1:
            warnings.append(f"entities: {stage.name} extraction skipped due to error: {failure}")
        return False
    reset_stage_fields(entities, stage.name)
    for part in parts:
        MERGERS[stage.name](entities, part, text)
    return True


def _has_cyrillic(text: str) -> bool:
    return any("\u0400" <= ch <= "\u04ff" for ch in text)


async def localize_labels(
    llm: LLMClient,
    settings: Settings,
    entities: Entities,
    metrics: list[CallMetric],
    warnings: list[str],
    rounds: int = 2,
) -> None:
    """Translate relation descriptions and scenario messages of a Russian document in separate calls.

    Asking for Russian inside the relations stage made the model drop edges (REVIEW 3b.6), so the extraction
    stages stay language-free and the labels are localized afterwards. Items the model skipped are asked again;
    a failure only leaves the original labels.
    """
    refs: list[tuple[Any, str, str]] = [(r, "description", f"{r.source} -> {r.target}") for r in entities.relations]
    refs += [(st, "message", f"{st.sender} -> {st.receiver}") for sc in entities.scenarios for st in sc.steps]
    for _ in range(rounds):
        todo = [(o, f, ctx) for o, f, ctx in refs if getattr(o, f).strip() and not _has_cyrillic(getattr(o, f))]
        if not todo:
            return
        user = prompts.localize_prompt([(i, ctx, getattr(o, f)) for i, (o, f, ctx) in enumerate(todo)])
        try:
            res = await _call_stage(
                llm, settings, "localize_labels", prompts.EXTRACTION_COMMON_SYSTEM, user,
                copy.deepcopy(LocalizedDescriptions.model_json_schema()), LocalizedDescriptions, metrics, warnings,
            )
        except (ExtractionError, LLMError) as e:
            warnings.append(f"entities: labels were not translated: {e}")
            return
        for it in res.items:
            if 0 <= it.index < len(todo) and _has_cyrillic(it.description):
                o, f, _ = todo[it.index]
                setattr(o, f, it.description.strip())


async def extract_entities(
    llm: LLMClient,
    settings: Settings,
    prompt: str,
    research: str,
    progress: Callable[[str, str], Any] | None = None,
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

    text = research  # long documents are chunked inside _execute_stage; nothing is cut off

    async def note(kind: str, name: str) -> None:
        if progress:
            await progress(kind, name)

    entities = Entities()
    for stage in STAGES:
        await note("started", stage.name)
        await _execute_stage(
            stage,
            llm,
            settings,
            prompt,
            text,
            entities,
            metrics,
            warnings,
            attempt=1,
        )
        await note("done", stage.name)

    # Deterministic normalization and integrity validation loop (Phase 1.5/1b)
    entities = normalize_component_kinds_and_externals(entities)
    val_res = validate_entities(entities)

    if not val_res.is_valid and settings.max_repair_attempts > 0:
        for repair_attempt in range(1, settings.max_repair_attempts + 1):
            stage_errors: dict[str, list[str]] = {}
            for err in val_res.errors:
                stage_errors.setdefault(err.stage, []).append(err.message)

            repaired_stages: set[str] = set()

            # REVIEW-1.4 / REVIEW-1d.2: If extract_system has errors, repair it first and cascade dependent stages only if names changed or stage has errors
            if "extract_system" in stage_errors:
                old_actor_names = {a.name for a in entities.actors}
                old_ext_names = {x.name for x in entities.external_systems}
                old_comp_names = {c.name for c in entities.components}

                sys_stage = STAGE_MAP["extract_system"]
                ok = await _execute_stage(
                    sys_stage,
                    llm,
                    settings,
                    prompt,
                    text,
                    entities,
                    metrics,
                    warnings,
                    attempt=1 + repair_attempt,
                    error_messages=stage_errors["extract_system"],
                )
                if ok:
                    repaired_stages.add("extract_system")
                    new_actor_names = {a.name for a in entities.actors}
                    new_ext_names = {x.name for x in entities.external_systems}
                    new_comp_names = {c.name for c in entities.components}
                    names_changed = (
                        new_actor_names != old_actor_names
                        or new_ext_names != old_ext_names
                        or new_comp_names != old_comp_names
                    )

                    for dep_stage in STAGES:
                        if "extract_system" in dep_stage.depends_on:
                            # REVIEW-1d.2: Cascade only if entity names changed or the stage had its own errors
                            should_rerun = names_changed or (dep_stage.name in stage_errors)
                            if should_rerun:
                                log.info(
                                    "Cascading re-extraction for %s after extract_system repair (names_changed=%s, has_errors=%s)",
                                    dep_stage.name,
                                    names_changed,
                                    dep_stage.name in stage_errors,
                                )
                                await _execute_stage(
                                    dep_stage,
                                    llm,
                                    settings,
                                    prompt,
                                    text,
                                    entities,
                                    metrics,
                                    warnings,
                                    attempt=1 + repair_attempt,
                                    error_messages=stage_errors.get(dep_stage.name),
                                )
                                repaired_stages.add(dep_stage.name)
                            else:
                                log.info(
                                    "Skipping cascade for %s after extract_system repair: entity names did not change and stage has no errors",
                                    dep_stage.name,
                                )

            # Repair remaining stages with errors that were not re-extracted
            for stage in STAGES:
                if stage.name in stage_errors and stage.name not in repaired_stages:
                    ok = await _execute_stage(
                        stage,
                        llm,
                        settings,
                        prompt,
                        text,
                        entities,
                        metrics,
                        warnings,
                        attempt=1 + repair_attempt,
                        error_messages=stage_errors[stage.name],
                    )
                    if ok:
                        repaired_stages.add(stage.name)

            entities = repair_entities_deterministic(entities, warnings, research_text=text)
            val_res = validate_entities(entities)
            if val_res.is_valid:
                break

    entities = repair_entities_deterministic(entities, warnings, research_text=text)
    if len(split_chunks(text, settings.max_research_chars)) > 1:  # a document read in one piece is left exactly as it was
        dropped = filter_relations_by_text(entities, text)
        if dropped:
            warnings.append(f"entities: dropped {dropped} relations that no paragraph, list item or table row of the document supports")
    val_res = validate_entities(entities)

    for err in val_res.errors:
        warnings.append(f"entities: {err.message}")
    for warn in val_res.warnings:
        warnings.append(f"entities: {warn.message}")

    if prompts.detect_document_language(text) == "ru":
        await note("started", "localize_labels")
        await localize_labels(llm, settings, entities, metrics, warnings)
        await note("done", "localize_labels")

    return entities, warnings, metrics
