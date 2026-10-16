from __future__ import annotations

import hmac
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from .config import Settings
from .errors import BuildFailed, DiagramBusy, EngineError, LLMError, NoVersion, ProjectNotFound, RendererError, TooManyJobs
from .events import EventLog
from .jobs import JobQueue
from .llm import LLMClient, OllamaClient
from .models import (
    CreateProject,
    DiagramType,
    GenerateRequest,
    Job,
    JobKind,
    Project,
    ProjectStatus,
    RefineProjectRequest,
    ReattachRequest,
    RefineRequest,
    RevertEntitiesRequest,
    RevertRequest,
)
from .pipeline import Engine
from .renderer_client import Renderer, RendererClient
from .storage import ProjectStore

log = logging.getLogger("archon.api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

PID = Annotated[str, Path(pattern=r"^[a-f0-9]{12}$", description="project id")]
OwnerHdr = Annotated[
    str | None,
    Header(alias="X-Archon-Owner", pattern=r"^[A-Za-z0-9:_.-]{1,64}$", description="project owner, e.g. tg:<chat_id>; absent = admin"),
]
MAX_UPLOAD = 1_000_000


def create_app(
    settings: Settings | None = None,
    llm: LLMClient | None = None,
    renderer: Renderer | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    store = ProjectStore(settings.data_dir)
    llm = llm or OllamaClient(settings)
    renderer = renderer or RendererClient(settings)
    events = EventLog(store, http_client)
    engine = Engine(settings, store, llm, renderer, events)
    queue = JobQueue(settings, store, engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await engine.recover(skip=queue.recover())
        await queue.start()
        yield
        await queue.stop()
        await events.aclose()
        for c in (llm, renderer):
            aclose = getattr(c, "aclose", None)
            if aclose:
                await aclose()

    app = FastAPI(title="Archon Engine", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine
    app.state.queue = queue
    app.state.events = events

    if settings.api_token:
        token = settings.api_token.encode()

        @app.middleware("http")
        async def _auth(request: Request, call_next):
            if request.url.path != "/health":
                supplied = request.headers.get("authorization", "")
                if not (supplied.startswith("Bearer ") and hmac.compare_digest(supplied[7:].encode(), token)):
                    return JSONResponse({"detail": "invalid or missing API token"}, status_code=401,
                                        headers={"WWW-Authenticate": "Bearer"})
            return await call_next(request)

    # ------------------------------------------------------------ errors
    @app.exception_handler(ProjectNotFound)
    async def _nf(_: Request, e: ProjectNotFound):
        return JSONResponse({"detail": f"project not found: {e}"}, status_code=404)

    @app.exception_handler(DiagramBusy)
    async def _busy(_: Request, e: DiagramBusy):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(TooManyJobs)
    async def _many(_: Request, e: TooManyJobs):
        return JSONResponse({"detail": str(e)}, status_code=429, headers={"Retry-After": "30"})

    @app.exception_handler(NoVersion)
    async def _nv(_: Request, e: NoVersion):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(BuildFailed)
    async def _bf(_: Request, e: BuildFailed):
        return JSONResponse(
            {"detail": "could not produce a valid diagram; the current version is unchanged",
             "last_error": e.message, "attempts": e.attempts},
            status_code=422,
        )

    @app.exception_handler(EngineError)
    async def _ee(_: Request, e: EngineError):
        return JSONResponse({"detail": str(e)}, status_code=422)

    @app.exception_handler(LLMError)
    async def _llm(_: Request, e: LLMError):
        return JSONResponse({"detail": f"LLM error: {e}"}, status_code=502)

    @app.exception_handler(RendererError)
    async def _rend(_: Request, e: RendererError):
        return JSONResponse({"detail": f"renderer error: {e}"}, status_code=502)

    # ------------------------------------------------------------ helpers
    def _job_view(job: Job) -> dict:
        return {"job_id": job.id, **job.model_dump(mode="json"), "position": queue.position(job)}

    async def _accepted(job: Job, wait: bool):
        """202 {job_id, ...} for polling, or (wait=true) the result of the operation itself."""
        if wait:
            return await queue.wait(job)
        return JSONResponse(_job_view(job), status_code=202)

    def _own(pid: str, owner: str | None) -> Project:
        """Load a project; somebody else's project does not exist for the caller. No owner header = admin/CLI."""
        p = store.load(pid)
        if owner is not None and p.owner != owner:
            raise ProjectNotFound(pid)
        return p

    def _summary(p: Project) -> dict:
        return {
            "id": p.id, "name": p.name, "status": p.status, "created_at": p.created_at,
            "diagrams": {k.value: v.status.value for k, v in p.diagrams.items()},
        }

    # ------------------------------------------------------------ system
    @app.get("/health")
    async def health():
        llm_ok, llm_msg = await llm.ping()
        r_ok, r_msg = await renderer.ping()
        body = {"status": "ok" if llm_ok and r_ok else "degraded",
                "ollama": {"ok": llm_ok, "detail": llm_msg}, "renderer": {"ok": r_ok, "detail": r_msg}}
        return JSONResponse(body, status_code=200 if llm_ok and r_ok else 503)

    # ------------------------------------------------------------ projects
    async def _create_and_generate(prompt: str, research: str, name: str | None, owner: str | None, callback_url: str | None = None):
        queue.check_owner_limit(owner)  # before the project exists: a rejected request leaves nothing behind
        project = await engine.create_project(prompt, research, name, owner)
        try:
            job = await queue.submit(project.id, owner, JobKind.generate, callback_url=callback_url)
        except BaseException:
            store.delete(project.id)
            raise
        return JSONResponse({**store.load(project.id).model_dump(mode="json"), "job_id": job.id}, status_code=202)

    @app.post("/projects", status_code=202)
    async def create_project(body: CreateProject, owner: OwnerHdr = None):
        return await _create_and_generate(body.prompt, body.research_md, body.name, owner, body.callback_url)

    @app.post("/projects/upload", status_code=202)
    async def create_project_upload(
        prompt: Annotated[str, Form(min_length=1)],
        research: Annotated[UploadFile, File(description="research.md")],
        name: Annotated[str | None, Form()] = None,
        owner: OwnerHdr = None,
        callback_url: Annotated[str | None, Form(max_length=2000, pattern=r"^https?://")] = None,
    ):
        raw = await research.read(MAX_UPLOAD + 1)
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, "research file is larger than 1 MB")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "research file must be UTF-8 text")
        if not text.strip():
            raise HTTPException(400, "research file is empty")
        return await _create_and_generate(prompt, text, name, owner, callback_url)

    @app.get("/projects")
    async def list_projects(owner: OwnerHdr = None):
        return [_summary(p) for p in store.list() if owner is None or p.owner == owner]

    @app.get("/projects/{pid}", response_model=Project)
    async def get_project(pid: PID, owner: OwnerHdr = None):
        return _own(pid, owner)

    @app.delete("/projects/{pid}", status_code=204)
    async def delete_project(pid: PID, owner: OwnerHdr = None):
        _own(pid, owner)
        if queue.active_for_project(pid) or engine.is_busy(pid):
            raise DiagramBusy("project is being processed; try again later")
        store.delete(pid)
        queue.forget(pid)
        events.forget(pid)

    @app.get("/projects/{pid}/entities")
    async def get_entities(pid: PID, version: Annotated[int | None, Query(ge=1)] = None, owner: OwnerHdr = None):
        _own(pid, owner)
        if version is not None:
            try:
                return store.load_entities_version(pid, version)
            except FileNotFoundError:
                raise HTTPException(404, f"entities version {version} not found")
        ent = store.load_entities(pid)
        if ent is None:
            raise HTTPException(404, "entities have not been extracted yet")
        return ent

    @app.get("/projects/{pid}/entities/history")
    async def get_entities_history(pid: PID, owner: OwnerHdr = None):
        return _own(pid, owner).entities_versions

    @app.post("/projects/{pid}/entities/revert")
    async def revert_entities(pid: PID, body: RevertEntitiesRequest, owner: OwnerHdr = None, wait: bool = False):
        _own(pid, owner)
        return await _accepted(await queue.submit(pid, owner, JobKind.revert_entities, {"version": body.version}, body.callback_url), wait)

    @app.post("/projects/{pid}/refine")
    async def refine_project(pid: PID, body: RefineProjectRequest, owner: OwnerHdr = None, wait: bool = False):
        _own(pid, owner)
        return await _accepted(await queue.submit(pid, owner, JobKind.refine_project, {"instruction": body.instruction}, body.callback_url), wait)

    @app.post("/projects/{pid}/generate", status_code=202)
    async def regenerate(pid: PID, body: GenerateRequest | None = None, owner: OwnerHdr = None):
        project = _own(pid, owner)
        if queue.active_for_project(pid) or engine.is_busy(pid) or project.status in (ProjectStatus.extracting, ProjectStatus.generating):
            raise DiagramBusy("generation is already in progress")
        body = body or GenerateRequest()
        job = await queue.submit(pid, owner, JobKind.generate,
                                 {"types": [t.value for t in body.types] if body.types else None, "reextract": body.reextract}, body.callback_url)
        return JSONResponse({**store.load(pid).model_dump(mode="json"), "job_id": job.id}, status_code=202)

    # ------------------------------------------------------------ jobs
    @app.get("/jobs/{job_id}")
    async def get_job(job_id: Annotated[str, Path(pattern=r"^[a-f0-9]{12}$")], owner: OwnerHdr = None):
        job = queue.get(job_id)
        if job is None or (owner is not None and job.owner != owner):
            raise HTTPException(404, "job not found")
        return _job_view(job)

    @app.get("/projects/{pid}/events")
    async def get_events(
        pid: PID,
        after: Annotated[int, Query(ge=0, description="return events with n > after")] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 500,
        owner: OwnerHdr = None,
    ):
        _own(pid, owner)
        evs = events.read(pid, after, limit)
        return {"events": evs, "last": evs[-1]["n"] if evs else after}

    @app.get("/projects/{pid}/jobs")
    async def list_jobs(pid: PID, owner: OwnerHdr = None):
        _own(pid, owner)
        return [_job_view(j) for j in queue.for_project(pid)]

    # ------------------------------------------------------------ diagrams
    @app.get("/projects/{pid}/diagrams/{dtype}")
    async def get_diagram(pid: PID, dtype: DiagramType, owner: OwnerHdr = None):
        st = _own(pid, owner).diagrams[dtype]
        mmd = store.read_mmd(pid, dtype, st.current_version) if st.current_version else None
        return {"state": st, "mmd": mmd}

    @app.get("/projects/{pid}/diagrams/{dtype}/history")
    async def get_history(pid: PID, dtype: DiagramType, owner: OwnerHdr = None):
        return _own(pid, owner).diagrams[dtype].versions

    def _version(pid: str, dtype: DiagramType, version: int | None) -> int:
        st = store.load(pid).diagrams[dtype]
        v = version if version is not None else st.current_version
        if v is None or v not in {r.version for r in st.versions}:
            raise HTTPException(404, "version not found")
        return v

    @app.get("/projects/{pid}/diagrams/{dtype}/mmd", response_class=PlainTextResponse)
    async def get_mmd(pid: PID, dtype: DiagramType, version: Annotated[int | None, Query(ge=1)] = None, owner: OwnerHdr = None):
        _own(pid, owner)
        return store.read_mmd(pid, dtype, _version(pid, dtype, version))

    @app.get("/projects/{pid}/diagrams/{dtype}/png")
    async def get_png(pid: PID, dtype: DiagramType, version: Annotated[int | None, Query(ge=1)] = None, owner: OwnerHdr = None):
        _own(pid, owner)
        _, png = store.version_paths(pid, dtype, _version(pid, dtype, version))
        return FileResponse(png, media_type="image/png", filename=f"{dtype.value}.png")

    @app.get("/projects/{pid}/diagrams/{dtype}/svg")
    async def get_svg(pid: PID, dtype: DiagramType, version: Annotated[int | None, Query(ge=1)] = None, owner: OwnerHdr = None):
        """SVG is rendered from the stored .mmd on first request (also for old versions) and cached next to it."""
        _own(pid, owner)
        mmd, _ = store.version_paths(pid, dtype, _version(pid, dtype, version))
        svg = mmd.with_suffix(".svg")
        if not svg.is_file():
            tmp = store.candidate_paths(pid)[1].with_suffix(".svg")
            try:
                res = await renderer.render(store.rel(mmd), store.rel(tmp))
                if not res.ok:
                    raise RendererError(f"cannot render stored diagram to SVG: {res.error}")
                os.replace(tmp, svg)
            finally:
                tmp.unlink(missing_ok=True)
        return FileResponse(svg, media_type="image/svg+xml", filename=f"{dtype.value}.svg")

    @app.post("/projects/{pid}/diagrams/{dtype}/refine")
    async def refine(pid: PID, dtype: DiagramType, body: RefineRequest, owner: OwnerHdr = None, wait: bool = False):
        _own(pid, owner)
        job = await queue.submit(pid, owner, JobKind.refine_diagram, {"diagram": dtype.value, "instruction": body.instruction}, body.callback_url)
        return await _accepted(job, wait)

    @app.post("/projects/{pid}/diagrams/{dtype}/revert")
    async def revert(pid: PID, dtype: DiagramType, body: RevertRequest, owner: OwnerHdr = None):
        _own(pid, owner)
        if queue.active_for_project(pid):  # a queued/running job may be about to write new versions of this diagram
            raise DiagramBusy("project already has an active job; wait for it to finish")
        rec = await engine.revert(pid, dtype, body.version)
        return {"version": rec.version, "record": rec}

    @app.post("/projects/{pid}/diagrams/{dtype}/reattach")
    async def reattach(pid: PID, dtype: DiagramType, body: ReattachRequest | None = None, owner: OwnerHdr = None, wait: bool = False):
        """Goes through the queue: if the deterministic generator fails, reattach falls back to the LLM."""
        _own(pid, owner)
        job = await queue.submit(pid, owner, JobKind.reattach, {"diagram": dtype.value}, body.callback_url if body else None)
        return await _accepted(job, wait)

    return app
