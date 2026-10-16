from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import uuid
from pathlib import Path

from . import prompts, sanitize
from .config import Settings
from .render import render_diagram
from .entities_check import repair_entities_deterministic, validate_entities
from .patch import apply_entities_patch, get_affected_diagrams
from .errors import (
    BuildFailed,
    DiagramBusy,
    EngineError,
    ExtractionError,
    LLMError,
    NoVersion,
    ProjectNotFound,
)
from .events import EventLog
from .extract import extract_entities
from .llm import LLMClient, LLMResult
from .models import (
    CallMetric,
    DiagramState,
    DiagramStatus,
    DiagramType,
    Entities,
    EntitiesPatch,
    EntitiesVersionRecord,
    Project,
    ProjectStatus,
    VersionKind,
    VersionRecord,
    utcnow,
)
from .renderer_client import Renderer
from .storage import ProjectStore

log = logging.getLogger("archon.engine")



def entities_sha(e: Entities) -> str:
    return hashlib.sha256(e.model_dump_json().encode()).hexdigest()[:16]


def recompute_status(p: Project) -> None:
    ready = sum(1 for s in p.diagrams.values() if s.current_version is not None)
    if ready == len(p.diagrams):
        p.status = ProjectStatus.ready
    elif ready:
        p.status = ProjectStatus.partial
    else:
        p.status = ProjectStatus.failed


class Engine:
    def __init__(self, settings: Settings, store: ProjectStore, llm: LLMClient, renderer: Renderer, events: EventLog | None = None):
        self.events = events or EventLog(store)
        self.s = settings
        self.store = store
        self.llm = llm
        self.renderer = renderer

    # ------------------------------------------------------------ lifecycle
    async def create_project(self, prompt: str, research_md: str, name: str | None = None, owner: str | None = None) -> Project:
        now = utcnow()
        title = (name or prompt.strip().splitlines()[0])[:80]
        project = Project(
            id=uuid.uuid4().hex[:12],
            name=title,
            owner=owner,
            prompt=prompt,
            created_at=now,
            updated_at=now,
            research_chars=len(research_md),
            diagrams={t: DiagramState(type=t) for t in DiagramType},
        )
        self.store.create(project, research_md)
        return project

    async def recover(self, skip: set[str] = frozenset()) -> None:
        """After a restart nothing is running: settle any in-flight state left on disk (except projects with a queued job)."""
        for pid in self.store.list_ids():
            if pid in skip:
                continue
            def fix(p: Project) -> None:
                if p.status not in (ProjectStatus.extracting, ProjectStatus.generating):
                    return
                for st in p.diagrams.values():
                    if st.status in (DiagramStatus.running, DiagramStatus.pending):
                        st.status = DiagramStatus.ready if st.current_version else DiagramStatus.failed
                        st.last_error = st.last_error or "interrupted by service restart"
                p.error = "generation interrupted by service restart; call POST /projects/{id}/generate"
                recompute_status(p)

            try:
                await self.store.mutate(pid, fix)
            except Exception:
                log.exception("recovery failed for %s", pid)

    # ------------------------------------------------------------ generation
    async def run_generation(self, pid: str, types: list[DiagramType] | None = None, reextract: bool = False) -> None:
        async with self.store.op_lock(pid):
            await self._run_generation(pid, types, reextract)

    async def begin_generation(self, pid: str, types: list[DiagramType] | None, reextract: bool) -> None:
        """Mark the project as being (re)generated; idempotent, also called when the job is queued."""
        def begin(p: Project) -> None:
            p.error = None
            p.status = ProjectStatus.extracting if (reextract or not p.entities_extracted) else ProjectStatus.generating
            for t in types or list(DiagramType):
                st = p.diagrams[t]
                st.status = DiagramStatus.pending
                st.last_error = None

        await self.store.mutate(pid, begin)

    async def _run_generation(self, pid: str, types: list[DiagramType] | None, reextract: bool) -> None:
        try:
            await self.begin_generation(pid, types, reextract)
            targets = types or list(DiagramType)
            project = self.store.load(pid)
            if reextract or not project.entities_extracted:
                entities = await self._extract(pid)
                await self.store.mutate(pid, lambda p: (setattr(p, "entities_extracted", True), setattr(p, "status", ProjectStatus.generating)))
                project = self.store.load(pid)  # entities_version moved on during extraction
            else:
                entities = self.store.load_entities(pid)
                assert entities is not None
            self.events.emit(pid, "stage_started", stage="render")
            for t in targets:
                await self._generate_one(pid, t, entities, entities_version=project.entities_version)
            self.events.emit(pid, "stage_done", stage="render")
        except EngineError as e:
            log.warning("generation failed for %s: %s", pid, e)
            await self._finish(pid, error=str(e))
        except Exception as e:  # never leave a project stuck in "generating"
            log.exception("unexpected generation error for %s", pid)
            await self._finish(pid, error=f"internal error: {e!r}")
        else:
            await self._finish(pid)

    async def _finish(self, pid: str, error: str | None = None) -> None:
        def fn(p: Project) -> None:
            for st in p.diagrams.values():
                if st.status in (DiagramStatus.pending, DiagramStatus.running):
                    st.status = DiagramStatus.ready if st.current_version else DiagramStatus.failed
            recompute_status(p)
            p.error = error

        try:
            await self.store.mutate(pid, fn)
        except ProjectNotFound:
            pass  # deleted while running

    async def _extract(self, pid: str) -> Entities:
        project = self.store.load(pid)
        research_text = self.store.research_text(pid)
        try:
            async def progress(kind: str, name: str) -> None:
                self.events.emit(pid, f"stage_{kind}", stage=name)

            entities, warnings, metrics = await extract_entities(self.llm, self.s, project.prompt, research_text, progress)
            for w in warnings:
                await self._warn(pid, w)
            for m in metrics:
                await self.store.mutate(pid, lambda p: p.metrics.append(m))
            prev = project.entities_version if project.entities_extracted else None
            new_ver = prev + 1 if prev else 1
            if prev and not (self.store.entities_dir(pid) / f"v{prev:04d}.json").is_file():
                # legacy project: only entities.json exists; keep it as an immutable version before overwriting
                self.store.save_entities_version(pid, self.store.load_entities_version(pid, prev), prev)
            self.store.save_entities_version(pid, entities, new_ver)
            rec = EntitiesVersionRecord(
                version=new_ver,
                created_at=utcnow(),
                instruction="re-extract from research document" if prev else None,
                parent_version=prev,
                sha256=entities_sha(entities),
                affected_diagrams=list(DiagramType),
            )

            def _update_ent(p: Project) -> None:
                p.entities_version = new_ver
                p.entities_versions.append(rec)

            await self.store.mutate(pid, _update_ent)
            return entities
        except ExtractionError as e:
            for w in getattr(e, "warnings", []) or []:
                await self._warn(pid, w)
            for m in getattr(e, "metrics", []) or []:
                await self.store.mutate(pid, lambda p: p.metrics.append(m))
            raise

    async def _record_call(
        self,
        pid: str,
        stage: str,
        diagram: DiagramType | None,
        attempt: int,
        res: LLMResult,
    ) -> None:
        metric = CallMetric(
            stage=stage,
            diagram=diagram.value if diagram else None,
            attempt=attempt,
            duration_s=res.duration_s,
            wait_s=getattr(res, "wait_s", 0.0),
            load_s=getattr(res, "load_s", 0.0),
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            ok=True,
            error=None,
        )
        await self.store.mutate(pid, lambda p: p.metrics.append(metric))

    async def _check_ctx(self, pid: str, res: LLMResult) -> None:
        if res.prompt_tokens and res.prompt_tokens >= self.s.num_ctx - 64:
            await self._warn(pid, f"prompt reached the context limit (num_ctx={self.s.num_ctx}); Ollama may have truncated it")

    async def _warn(self, pid: str, msg: str) -> None:
        await self.store.mutate(pid, lambda p: p.warnings.append(msg) if msg not in p.warnings else None)

    async def _generate_one(
        self,
        pid: str,
        dtype: DiagramType,
        entities: Entities,
        kind: VersionKind = VersionKind.generate,
        instruction: str | None = None,
        entities_version: int | None = None,
    ) -> bool:
        """Render one diagram from entities. Returns True if a new version was committed."""
        async with self.store.diagram_lock(pid, dtype):
            await self.store.mutate(pid, lambda p: setattr(p.diagrams[dtype], "status", DiagramStatus.running))
            cand_mmd, cand_png = self.store.candidate_paths(pid)

            # Phase 2.1 / 2.3: Deterministic generation directly from Entities without LLM
            try:
                code = render_diagram(dtype, entities)
                code = sanitize.clean(code, dtype)
                problem = sanitize.validate(code, dtype)
                if problem:
                    raise BuildFailed(problem, 1, code)
                cand_mmd.write_text(code, encoding="utf-8")
                res = await self.renderer.render(self.store.rel(cand_mmd), self.store.rel(cand_png))
                if not res.ok:
                    raise BuildFailed(res.error, 1, code)

                try:
                    await self._commit(
                        pid, dtype, code, cand_png, kind=kind, instruction=instruction,
                        attempts=1, source="deterministic", entities_version=entities_version
                    )
                    return True
                finally:
                    cand_png.unlink(missing_ok=True)
            except ValueError as ve:
                # Missing mandatory entity sections (e.g. no data entities or scenarios)
                log.warning("Deterministic generator skipped %s: %s", dtype.value, ve)
                await self._record_failure(pid, dtype, BuildFailed(str(ve), 1, ""))
                return False
            except Exception as ex:
                log.warning("Deterministic generator failed for %s, falling back to LLM: %s", dtype.value, ex)
                await self._warn(pid, f"diagram:{dtype.value}: deterministic generation failed, fell back to LLM ({ex})")
            finally:
                cand_mmd.unlink(missing_ok=True)
                cand_png.unlink(missing_ok=True)

            # Fallback to LLM-based generation with repair loop
            project = self.store.load(pid)
            system, user = prompts.generation_prompt(dtype, project.prompt, entities)
            try:
                code, attempts, png = await self._build(pid, dtype, system, user)
            except (BuildFailed, LLMError, EngineError) as e:
                await self._record_failure(pid, dtype, e)
                return False
            try:
                await self._commit(
                    pid, dtype, code, png, kind=kind, instruction=instruction,
                    attempts=attempts, source="llm_fallback", entities_version=entities_version
                )
            finally:
                png.unlink(missing_ok=True)
            return True

    async def _record_failure(self, pid: str, dtype: DiagramType, e: EngineError) -> None:
        msg = e.message if isinstance(e, BuildFailed) else str(e)
        last = e.last_code if isinstance(e, BuildFailed) else None

        def fn(p: Project) -> None:
            st = p.diagrams[dtype]
            st.last_error, st.last_attempt_mmd, st.updated_at = msg, last, utcnow()
            st.status = DiagramStatus.ready if st.current_version else DiagramStatus.failed

        await self.store.mutate(pid, fn)
        self.events.emit(pid, "diagram_failed", diagram=dtype.value, error=msg)

    # ------------------------------------------------------------ core loop
    async def _build(
        self, pid: str, dtype: DiagramType, system: str, first_prompt: str, stage: str = "generation"
    ) -> tuple[str, int, Path]:
        """LLM -> sanitize -> validate -> render, feeding errors back to the LLM. Returns (code, attempts, candidate png)."""
        cand_mmd, cand_png = self.store.candidate_paths(pid)
        code, error = "", "no output"
        attempts = self.s.max_repair_attempts + 1
        try:
            for attempt in range(1, attempts + 1):
                prompt = first_prompt if attempt == 1 else prompts.repair_prompt(dtype, code, error)
                call_stage = stage if attempt == 1 else "repair"
                try:
                    res = await self.llm.generate(system, prompt)
                except LLMError as e:
                    if getattr(e, "metric", None):
                        metric = e.metric
                        metric.stage = call_stage
                        metric.diagram = dtype.value
                        metric.attempt = attempt
                        await self.store.mutate(pid, lambda p: p.metrics.append(metric))
                    raise
                await self._record_call(pid, call_stage, dtype, attempt, res)
                await self._check_ctx(pid, res)
                code = sanitize.clean(res.text, dtype)
                problem = sanitize.validate(code, dtype)
                if problem:
                    error = problem
                    log.info("%s attempt %d invalid: %s", dtype.value, attempt, problem)
                    continue
                cand_mmd.write_text(code, encoding="utf-8")
                result = await self.renderer.render(self.store.rel(cand_mmd), self.store.rel(cand_png))
                if result.ok:
                    return code, attempt, cand_png
                error = result.error
                log.info("%s attempt %d render error: %s", dtype.value, attempt, error.splitlines()[0] if error else "")
            raise BuildFailed(error, attempts, code)
        except BaseException:
            cand_png.unlink(missing_ok=True)
            raise
        finally:
            cand_mmd.unlink(missing_ok=True)

    async def _commit(
        self,
        pid: str,
        dtype: DiagramType,
        code: str,
        png_src: Path,
        kind: VersionKind,
        instruction: str | None = None,
        parent: int | None = None,
        attempts: int = 1,
        copy: bool = False,
        source: str = "deterministic",
        entities_version: int | None = None,
    ) -> VersionRecord:
        def fn(p: Project) -> VersionRecord:
            st = p.diagrams[dtype]
            version = max((r.version for r in st.versions), default=0) + 1
            mmd, png = self.store.version_paths(pid, dtype, version)
            mmd.parent.mkdir(parents=True, exist_ok=True)
            mmd.write_text(code, encoding="utf-8")
            (shutil.copy2 if copy else os.replace)(png_src, png)
            rec = VersionRecord(
                version=version,
                kind=kind,
                created_at=utcnow(),
                instruction=instruction,
                parent_version=parent,
                attempts=attempts,
                sha256=hashlib.sha256(code.encode()).hexdigest()[:16],
                source=source,
                entities_version=entities_version,
            )
            st.versions.append(rec)
            st.current_version = version
            st.status = DiagramStatus.ready
            if kind == VersionKind.manual:
                st.detached = True
            st.last_error = None
            st.last_attempt_mmd = None
            st.updated_at = utcnow()
            return rec

        rec = await self.store.mutate(pid, fn)
        self.events.emit(pid, "diagram_ready", diagram=dtype.value, version=rec.version, kind=kind.value, entities_version=entities_version)
        return rec

    # ------------------------------------------------------------ iteration
    def _require_version(self, pid: str, dtype: DiagramType) -> tuple[Project, int]:
        project = self.store.load(pid)
        cur = project.diagrams[dtype].current_version
        if cur is None:
            raise NoVersion(f"diagram {dtype.value} has no version yet (status={project.diagrams[dtype].status.value})")
        return project, cur

    async def refine(self, pid: str, dtype: DiagramType, instruction: str) -> VersionRecord:
        project, cur = self._require_version(pid, dtype)
        lock = self.store.diagram_lock(pid, dtype)
        if lock.locked():
            raise DiagramBusy(f"{dtype.value} is being modified right now")
        async with lock:
            entities = self.store.load_entities(pid) or Entities()
            current = self.store.read_mmd(pid, dtype, cur)
            system, user = prompts.refine_prompt(dtype, current, instruction, project.prompt, entities)
            self.events.emit(pid, "stage_started", stage="refine")
            try:
                code, attempts, png = await self._build(pid, dtype, system, user, stage="refine")
            except EngineError as e:
                await self._record_failure(pid, dtype, e)  # current version stays untouched
                raise
            self.events.emit(pid, "stage_done", stage="refine")
            try:
                return await self._commit(
                    pid, dtype, code, png, VersionKind.manual, instruction, cur, attempts,
                    entities_version=project.entities_version,
                )
            finally:
                png.unlink(missing_ok=True)

    async def reattach(self, pid: str, dtype: DiagramType) -> DiagramState:
        project = self.store.load(pid)
        if not project.entities_extracted:
            raise EngineError("cannot reattach diagram before entities are extracted")
        lock = self.store.diagram_lock(pid, dtype)
        if lock.locked():
            raise DiagramBusy(f"{dtype.value} is being modified right now")
        await self.store.mutate(pid, lambda p: setattr(p.diagrams[dtype], "detached", False))
        entities = self.store.load_entities(pid)
        assert entities is not None
        await self._generate_one(
            pid, dtype, entities, kind=VersionKind.refine,
            instruction="reattached to entities", entities_version=project.entities_version,
        )
        return self.store.load(pid).diagrams[dtype]

    async def revert(self, pid: str, dtype: DiagramType, version: int) -> VersionRecord:
        project, cur = self._require_version(pid, dtype)
        if version not in {r.version for r in project.diagrams[dtype].versions}:
            raise NoVersion(f"version {version} does not exist for {dtype.value}")
        lock = self.store.diagram_lock(pid, dtype)
        if lock.locked():
            raise DiagramBusy(f"{dtype.value} is being modified right now")
        async with lock:
            mmd, png = self.store.version_paths(pid, dtype, version)
            # history is append-only: reverting creates a NEW version that copies the old one
            return await self._commit(
                pid, dtype, mmd.read_text(encoding="utf-8"), png, VersionKind.revert,
                instruction=f"revert to v{version}", parent=version, copy=True,
                entities_version=project.entities_version,
            )

    def is_busy(self, pid: str) -> bool:
        return self.store.op_lock(pid).locked() or any(self.store.diagram_lock(pid, t).locked() for t in DiagramType)

    def _exclusive(self, pid: str) -> asyncio.Lock:
        """Project-wide lock for a refine/revert: fail fast instead of racing on the next entities version."""
        lock = self.store.op_lock(pid)
        if lock.locked():
            raise DiagramBusy("project is being generated or refined right now; try again later")
        return lock

    async def refine_project(self, pid: str, instruction: str) -> dict[str, Any]:
        async with self._exclusive(pid):
            return await self._refine_project(pid, instruction)

    async def _refine_project(self, pid: str, instruction: str) -> dict[str, Any]:
        project = self.store.load(pid)
        if not project.entities_extracted:
            raise EngineError("entities have not been extracted yet")
        if any(self.store.diagram_lock(pid, t).locked() for t in DiagramType):
            raise DiagramBusy("project or diagram is currently busy")

        entities = self.store.load_entities(pid)
        if entities is None:
            raise EngineError("entities not found")

        research_text = self.store.research_text(pid)
        lang = prompts.detect_document_language(research_text or project.prompt)

        system, user_base = prompts.entities_refine_prompt(entities, instruction, project.prompt, lang=lang)
        schema = EntitiesPatch.model_json_schema()

        patch: EntitiesPatch | None = None
        patched_entities: Entities | None = None
        touched_sections: set[str] = set()
        attempts = self.s.max_repair_attempts + 1
        user_prompt = user_base

        self.events.emit(pid, "stage_started", stage="patch")
        for attempt in range(1, attempts + 1):
            try:
                res = await self.llm.generate(system, user_prompt, schema=schema)
            except LLMError as e:
                if getattr(e, "metric", None):
                    m = e.metric
                    m.stage = "refine_project"
                    m.attempt = attempt
                    await self.store.mutate(pid, lambda p: p.metrics.append(m))
                raise
            await self._record_call(pid, "refine_project", None, attempt, res)
            await self._check_ctx(pid, res)

            try:
                raw_json = sanitize.extract_json(res.text)
                patch = EntitiesPatch.model_validate_json(raw_json)
                cand_entities, touched = apply_entities_patch(entities, patch)
                cand_entities = repair_entities_deterministic(cand_entities, research_text=research_text)
                validation_res = validate_entities(cand_entities)
                warns = validation_res.warning_messages()
                for w in warns:
                    await self._warn(pid, w)
                errs = validation_res.error_messages()
                if errs:
                    log.info("refine_project attempt %d validation errors: %s", attempt, errs)
                    user_prompt = (
                        f"{user_base}\n\n"
                        f"PREVIOUS ATTEMPT HAD THE FOLLOWING VALIDATION ERRORS:\n"
                        + "\n".join(f"- {e}" for e in errs)
                        + "\nPlease return a corrected patch resolving these issues."
                    )
                    continue
                patched_entities = cand_entities
                touched_sections = touched
                break
            except Exception as ex:
                log.info("refine_project attempt %d failed: %s", attempt, ex)
                user_prompt = (
                    f"{user_base}\n\n"
                    f"PREVIOUS ATTEMPT FAILED WITH ERROR: {ex}\n"
                    f"Please produce a valid patch conforming strictly to the schema."
                )

        if patched_entities is None or patch is None:
            raise EngineError("Failed to apply project refinement: could not produce valid patch")

        self.events.emit(pid, "stage_done", stage="patch")
        sha = entities_sha(patched_entities)
        if sha == entities_sha(entities):
            log.info("refine_project for %s changed nothing (sha %s); no new entities version", pid, sha)
            return {
                "entities_version": project.entities_version,
                "changed": False,
                "summary": patch.summary_of_changes,
                "affected_diagrams": [],
                "rendered_diagrams": [],
                "unrendered_diagrams": [],
                "record": None,
            }

        affected = get_affected_diagrams(touched_sections)
        new_ver = project.entities_version + 1
        self.store.save_entities_version(pid, patched_entities, new_ver)
        rec = EntitiesVersionRecord(
            version=new_ver,
            created_at=utcnow(),
            instruction=instruction,
            parent_version=project.entities_version,
            sha256=sha,
            affected_diagrams=list(affected),
        )

        def update_proj(p: Project) -> None:
            p.entities_version = new_ver
            p.entities_versions.append(rec)
            p.updated_at = utcnow()

        await self.store.mutate(pid, update_proj)

        rendered_diagrams, unrendered = await self._rerender(
            pid, [d for d in DiagramType if d in affected], patched_entities, VersionKind.refine, instruction, new_ver
        )

        return {
            "entities_version": new_ver,
            "changed": True,
            "summary": patch.summary_of_changes,
            "affected_diagrams": [d.value for d in affected],
            "rendered_diagrams": rendered_diagrams,
            "unrendered_diagrams": unrendered,
            "record": rec,
        }

    async def _rerender(
        self, pid: str, dtypes: list[DiagramType], entities: Entities, kind: VersionKind, instruction: str, entities_version: int
    ) -> tuple[list[str], list[dict[str, str | None]]]:
        """Regenerate diagrams from entities; returns (rendered names, [{diagram, reason, error}] for the rest)."""
        project = self.store.load(pid)
        rendered: list[str] = []
        unrendered: list[dict[str, str | None]] = []
        self.events.emit(pid, "stage_started", stage="render")
        for dtype in dtypes:
            if project.diagrams[dtype].detached:
                log.info("skipping detached diagram %s", dtype.value)
                unrendered.append({"diagram": dtype.value, "reason": "detached", "error": None})
            elif await self._generate_one(pid, dtype, entities, kind=kind, instruction=instruction, entities_version=entities_version):
                rendered.append(dtype.value)
            else:
                err = self.store.load(pid).diagrams[dtype].last_error
                unrendered.append({"diagram": dtype.value, "reason": "failed", "error": err})
        self.events.emit(pid, "stage_done", stage="render")
        return rendered, unrendered

    async def revert_entities(self, pid: str, target_version: int) -> dict[str, Any]:
        async with self._exclusive(pid):
            return await self._revert_entities(pid, target_version)

    async def _revert_entities(self, pid: str, target_version: int) -> dict[str, Any]:
        project = self.store.load(pid)
        if not project.entities_extracted:
            raise EngineError("entities have not been extracted yet")
        if any(self.store.diagram_lock(pid, t).locked() for t in DiagramType):
            raise DiagramBusy("project or diagram is currently busy")

        try:
            target_entities = self.store.load_entities_version(pid, target_version)
        except FileNotFoundError:
            raise NoVersion(f"entities version {target_version} not found")

        new_ver = project.entities_version + 1
        self.store.save_entities_version(pid, target_entities, new_ver)
        sha = hashlib.sha256(target_entities.model_dump_json().encode()).hexdigest()[:16]
        affected = list(DiagramType)
        rec = EntitiesVersionRecord(
            version=new_ver,
            created_at=utcnow(),
            instruction=f"revert to entities v{target_version}",
            parent_version=project.entities_version,
            sha256=sha,
            affected_diagrams=affected,
        )

        def update_proj(p: Project) -> None:
            p.entities_version = new_ver
            p.entities_versions.append(rec)
            p.updated_at = utcnow()

        await self.store.mutate(pid, update_proj)

        rendered_diagrams, unrendered = await self._rerender(
            pid, affected, target_entities, VersionKind.revert, f"revert to entities v{target_version}", new_ver
        )

        return {
            "entities_version": new_ver,
            "reverted_to": target_version,
            "rendered_diagrams": rendered_diagrams,
            "unrendered_diagrams": unrendered,
            "record": rec,
        }
