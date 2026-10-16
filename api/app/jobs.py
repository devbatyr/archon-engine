from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from typing import Any

from fastapi.encoders import jsonable_encoder

from .config import Settings
from .events import EventLog, current_job
from .errors import DiagramBusy, EngineError, TooManyJobs
from .models import ACTIVE_JOB_STATUSES, DiagramType, Job, JobKind, JobStatus, utcnow
from .pipeline import Engine
from .storage import ProjectStore

log = logging.getLogger("archon.jobs")


class JobQueue:
    """One FIFO queue and one worker for every long operation: the GPU is shared, so nothing runs in parallel.

    A project has at most one active (queued or running) job, an owner at most `max_jobs_per_owner`.
    """

    def __init__(self, settings: Settings, store: ProjectStore, engine: Engine):
        self.events = engine.events
        self.s = settings
        self.store = store
        self.engine = engine
        self._jobs: dict[str, Job] = {}
        self._pending: deque[str] = deque()
        self._waiters: dict[str, asyncio.Future] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._task = asyncio.create_task(self._worker())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # ------------------------------------------------------------ queries
    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def position(self, job: Job) -> int | None:
        """1 = next to start; 0 = running now; None = finished."""
        if job.status == JobStatus.running:
            return 0
        return list(self._pending).index(job.id) + 1 if job.status == JobStatus.queued else None

    def for_project(self, pid: str) -> list[Job]:
        return sorted((j for j in self._jobs.values() if j.project_id == pid), key=lambda j: j.created_at, reverse=True)

    def active_for_project(self, pid: str) -> Job | None:
        return next((j for j in self._jobs.values() if j.project_id == pid and j.status in ACTIVE_JOB_STATUSES), None)

    def check_owner_limit(self, owner: str | None) -> None:
        if owner is None:
            return  # admin / CLI is not limited
        active = sum(1 for j in self._jobs.values() if j.owner == owner and j.status in ACTIVE_JOB_STATUSES)
        if active >= self.s.max_jobs_per_owner:
            raise TooManyJobs(f"limit of {self.s.max_jobs_per_owner} active jobs per owner reached; wait for one to finish")

    def forget(self, pid: str) -> None:
        for j in [j for j in self._jobs.values() if j.project_id == pid]:
            self._jobs.pop(j.id, None)

    # ------------------------------------------------------------ submit
    async def submit(
        self, pid: str, owner: str | None, kind: JobKind, params: dict[str, Any] | None = None, callback_url: str | None = None
    ) -> Job:
        if self.active_for_project(pid):
            raise DiagramBusy("project already has an active job; wait for it to finish")
        self.check_owner_limit(owner)
        job = Job(id=uuid.uuid4().hex[:12], project_id=pid, owner=owner, kind=kind, params=params or {}, callback_url=callback_url)
        self._jobs[job.id] = job  # registered before any await: concurrent submits see it
        try:
            if kind == JobKind.generate:
                await self.engine.begin_generation(
                    pid, [DiagramType(t) for t in job.params["types"]] if job.params.get("types") else None,
                    bool(job.params.get("reextract")),
                )
            self.store.save_job(job)
        except BaseException:
            self._jobs.pop(job.id, None)
            raise
        self.events.register_callback(job.id, callback_url)
        self._pending.append(job.id)
        self._wake.set()
        return job

    async def wait(self, job: Job) -> Any:
        """Result of the underlying engine call; re-raises its exception (so HTTP error mapping stays the same)."""
        if job.status == JobStatus.failed:
            raise EngineError(job.error or "job failed")
        if job.status == JobStatus.done:
            return job.result
        fut = self._waiters.setdefault(job.id, asyncio.get_running_loop().create_future())
        try:
            return await asyncio.shield(fut)
        finally:
            self._waiters.pop(job.id, None)

    # ------------------------------------------------------------ worker
    async def _worker(self) -> None:
        while True:
            if not self._pending:
                self._wake.clear()
                await self._wake.wait()
                continue
            job = self._jobs.get(self._pending.popleft())
            if job is not None:  # None: the project was deleted while the job waited
                await self._run(job)

    async def _run(self, job: Job) -> None:
        job.status, job.started_at = JobStatus.running, utcnow()
        self._persist(job)
        raw: Any = None
        exc: BaseException | None = None
        token = current_job.set(job.id)
        try:
            raw = await self._dispatch(job)
            job.result = jsonable_encoder(raw) if isinstance(raw, dict) else None
            job.status = JobStatus.done
            if job.kind == JobKind.generate and job.result and job.result.get("error"):
                job.status, job.error = JobStatus.failed, job.result["error"]
        except asyncio.CancelledError:
            raise  # service shutdown: the job stays "running" on disk and is settled by recovery
        except Exception as e:
            exc = e
            job.status, job.error = JobStatus.failed, str(e) or type(e).__name__
            if not isinstance(e, EngineError):
                log.exception("job %s crashed", job.id)
        current_job.reset(token)
        job.finished_at = utcnow()
        self._persist(job)
        self.events.emit(job.project_id, "job_done", job_id=job.id, kind=job.kind.value, status=job.status.value, error=job.error)
        fut = self._waiters.get(job.id)
        if fut and not fut.done():
            fut.set_exception(exc) if exc else fut.set_result(raw)
            if exc:
                fut.exception()  # mark retrieved when nobody awaits any more

    def _persist(self, job: Job) -> None:
        try:
            self.store.save_job(job)
        except Exception:  # the project may have been deleted
            log.warning("cannot persist job %s", job.id)

    async def _dispatch(self, job: Job) -> Any:
        pid, p = job.project_id, job.params
        if job.kind == JobKind.generate:
            await self.engine.run_generation(pid, [DiagramType(t) for t in p["types"]] if p.get("types") else None, bool(p.get("reextract")))
            project = self.store.load(pid)
            return {"project_status": project.status.value, "error": project.error}
        if job.kind == JobKind.refine_project:
            return await self.engine.refine_project(pid, p["instruction"])
        if job.kind == JobKind.refine_diagram:
            rec = await self.engine.refine(pid, DiagramType(p["diagram"]), p["instruction"])
            return {"version": rec.version, "attempts": rec.attempts, "record": rec}
        if job.kind == JobKind.revert_entities:
            return await self.engine.revert_entities(pid, int(p["version"]))
        raise EngineError(f"unknown job kind {job.kind}")
