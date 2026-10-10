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
from .errors import (
    BuildFailed,
    DiagramBusy,
    EngineError,
    ExtractionError,
    LLMError,
    NoVersion,
    ProjectNotFound,
)
from .llm import LLMClient, LLMResult
from .models import (
    CallMetric,
    DiagramState,
    DiagramStatus,
    DiagramType,
    Entities,
    Project,
    ProjectStatus,
    VersionKind,
    VersionRecord,
    utcnow,
)
from .renderer_client import Renderer
from .storage import ProjectStore

log = logging.getLogger("archon.engine")


def clip_text(text: str, limit: int) -> tuple[str, bool]:
    """Keep head and tail of an over-long document (intro and conclusions matter most)."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.65)
    tail = limit - head
    return text[:head] + "\n\n[... middle of the document omitted ...]\n\n" + text[-tail:], True


def recompute_status(p: Project) -> None:
    ready = sum(1 for s in p.diagrams.values() if s.current_version is not None)
    if ready == len(p.diagrams):
        p.status = ProjectStatus.ready
    elif ready:
        p.status = ProjectStatus.partial
    else:
        p.status = ProjectStatus.failed


class Engine:
    def __init__(self, settings: Settings, store: ProjectStore, llm: LLMClient, renderer: Renderer):
        self.s = settings
        self.store = store
        self.llm = llm
        self.renderer = renderer

    # ------------------------------------------------------------ lifecycle
    async def create_project(self, prompt: str, research_md: str, name: str | None = None) -> Project:
        now = utcnow()
        title = (name or prompt.strip().splitlines()[0])[:80]
        project = Project(
            id=uuid.uuid4().hex[:12],
            name=title,
            prompt=prompt,
            created_at=now,
            updated_at=now,
            research_chars=len(research_md),
            diagrams={t: DiagramState(type=t) for t in DiagramType},
        )
        self.store.create(project, research_md)
        return project

    async def recover(self) -> None:
        """After a restart nothing is running: settle any in-flight state left on disk."""
        for pid in self.store.list_ids():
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
        targets = types or list(DiagramType)
        try:
            def begin(p: Project) -> None:
                p.error = None
                p.status = ProjectStatus.extracting if (reextract or not p.entities_extracted) else ProjectStatus.generating
                for t in targets:
                    st = p.diagrams[t]
                    st.status = DiagramStatus.pending
                    st.last_error = None

            await self.store.mutate(pid, begin)
            project = self.store.load(pid)
            if reextract or not project.entities_extracted:
                entities = await self._extract(pid)
                await self.store.mutate(pid, lambda p: (setattr(p, "entities_extracted", True), setattr(p, "status", ProjectStatus.generating)))
            else:
                entities = self.store.load_entities(pid)
                assert entities is not None
            for t in targets:
                await self._generate_one(pid, t, entities)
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
        text, clipped = clip_text(self.store.research_text(pid), self.s.max_research_chars)
        if clipped:
            await self._warn(pid, f"research.md was shortened to {self.s.max_research_chars} chars to fit the context window")
        system, user = prompts.extraction_prompts(project.prompt, text)
        schema = Entities.model_json_schema()
        last_err = ""
        for attempt in range(2):
            u = user if attempt == 0 else f"{user}\n\nYour previous output was invalid: {last_err}\nReturn valid JSON only."
            res = await self.llm.generate(system, u, schema=schema)
            await self._record_call(pid, "extraction", None, attempt + 1, res)
            await self._check_ctx(pid, res)
            try:
                entities = Entities.model_validate_json(sanitize.extract_json(res.text))
                self.store.save_entities(pid, entities)
                return entities
            except ValueError as e:  # includes pydantic.ValidationError
                last_err = str(e)[:500]
        raise ExtractionError(f"could not extract entities: {last_err}")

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
            duration=res.duration_s,
            duration_s=res.duration_s,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            tokens=res.prompt_tokens + res.completion_tokens,
        )
        await self.store.mutate(pid, lambda p: p.metrics.append(metric))

    async def _check_ctx(self, pid: str, res: LLMResult) -> None:
        if res.prompt_tokens and res.prompt_tokens >= self.s.num_ctx - 64:
            await self._warn(pid, f"prompt reached the context limit (num_ctx={self.s.num_ctx}); Ollama may have truncated it")

    async def _warn(self, pid: str, msg: str) -> None:
        await self.store.mutate(pid, lambda p: p.warnings.append(msg) if msg not in p.warnings else None)

    async def _generate_one(self, pid: str, dtype: DiagramType, entities: Entities) -> None:
        async with self.store.diagram_lock(pid, dtype):
            await self.store.mutate(pid, lambda p: setattr(p.diagrams[dtype], "status", DiagramStatus.running))
            project = self.store.load(pid)
            system, user = prompts.generation_prompt(dtype, project.prompt, entities)
            try:
                code, attempts, png = await self._build(pid, dtype, system, user)
            except (BuildFailed, LLMError, EngineError) as e:
                await self._record_failure(pid, dtype, e)
                return
            try:
                await self._commit(pid, dtype, code, png, VersionKind.generate, attempts=attempts)
            finally:
                png.unlink(missing_ok=True)

    async def _record_failure(self, pid: str, dtype: DiagramType, e: EngineError) -> None:
        msg = e.message if isinstance(e, BuildFailed) else str(e)
        last = e.last_code if isinstance(e, BuildFailed) else None

        def fn(p: Project) -> None:
            st = p.diagrams[dtype]
            st.last_error, st.last_attempt_mmd, st.updated_at = msg, last, utcnow()
            st.status = DiagramStatus.ready if st.current_version else DiagramStatus.failed

        await self.store.mutate(pid, fn)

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
                res = await self.llm.generate(system, prompt)
                call_stage = stage if attempt == 1 else "repair"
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
            )
            st.versions.append(rec)
            st.current_version = version
            st.status = DiagramStatus.ready
            st.last_error = None
            st.last_attempt_mmd = None
            st.updated_at = utcnow()
            return rec

        return await self.store.mutate(pid, fn)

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
            try:
                code, attempts, png = await self._build(pid, dtype, system, user, stage="refine")
            except EngineError as e:
                await self._record_failure(pid, dtype, e)  # current version stays untouched
                raise
            try:
                return await self._commit(pid, dtype, code, png, VersionKind.refine, instruction, cur, attempts)
            finally:
                png.unlink(missing_ok=True)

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
            )

    def is_busy(self, pid: str) -> bool:
        return any(self.store.diagram_lock(pid, t).locked() for t in DiagramType)
