from __future__ import annotations

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, File, Form, Header, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from .config import Settings
from .errors import BuildFailed, DiagramBusy, EngineError, LLMError, NoVersion, ProjectNotFound, RendererError
from .llm import LLMClient, OllamaClient
from .models import (
    CreateProject,
    DiagramType,
    GenerateRequest,
    Project,
    ProjectStatus,
    RefineProjectRequest,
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


def create_app(settings: Settings | None = None, llm: LLMClient | None = None, renderer: Renderer | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = ProjectStore(settings.data_dir)
    llm = llm or OllamaClient(settings)
    renderer = renderer or RendererClient(settings)
    engine = Engine(settings, store, llm, renderer)
    running: set[str] = set()  # projects with a generation task in flight
    tasks: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await engine.recover()
        yield
        for t in list(tasks):
            t.cancel()
        for c in (llm, renderer):
            aclose = getattr(c, "aclose", None)
            if aclose:
                await aclose()

    app = FastAPI(title="Archon Engine", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine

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
    def _start(pid: str, types: list[DiagramType] | None, reextract: bool) -> None:
        running.add(pid)

        async def job() -> None:
            try:
                await engine.run_generation(pid, types, reextract)
            finally:
                running.discard(pid)

        t = asyncio.create_task(job())
        tasks.add(t)
        t.add_done_callback(tasks.discard)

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
    @app.post("/projects", status_code=202, response_model=Project)
    async def create_project(body: CreateProject, owner: OwnerHdr = None):
        project = await engine.create_project(body.prompt, body.research_md, body.name, owner)
        _start(project.id, None, False)
        return project

    @app.post("/projects/upload", status_code=202, response_model=Project)
    async def create_project_upload(
        prompt: Annotated[str, Form(min_length=1)],
        research: Annotated[UploadFile, File(description="research.md")],
        name: Annotated[str | None, Form()] = None,
        owner: OwnerHdr = None,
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
        project = await engine.create_project(prompt, text, name, owner)
        _start(project.id, None, False)
        return project

    @app.get("/projects")
    async def list_projects(owner: OwnerHdr = None):
        return [_summary(p) for p in store.list() if owner is None or p.owner == owner]

    @app.get("/projects/{pid}", response_model=Project)
    async def get_project(pid: PID, owner: OwnerHdr = None):
        return _own(pid, owner)

    @app.delete("/projects/{pid}", status_code=204)
    async def delete_project(pid: PID, owner: OwnerHdr = None):
        _own(pid, owner)
        if pid in running or engine.is_busy(pid):
            raise DiagramBusy("project is being processed; try again later")
        store.delete(pid)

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
    async def revert_entities(pid: PID, body: RevertEntitiesRequest, owner: OwnerHdr = None):
        _own(pid, owner)
        if pid in running:
            raise DiagramBusy("generation is already in progress")
        return await engine.revert_entities(pid, body.version)

    @app.post("/projects/{pid}/refine")
    async def refine_project(pid: PID, body: RefineProjectRequest, owner: OwnerHdr = None):
        _own(pid, owner)
        if pid in running:
            raise DiagramBusy("generation is already in progress")
        return await engine.refine_project(pid, body.instruction)

    @app.post("/projects/{pid}/generate", status_code=202, response_model=Project)
    async def regenerate(pid: PID, body: GenerateRequest | None = None, owner: OwnerHdr = None):
        project = _own(pid, owner)
        if pid in running or engine.is_busy(pid) or project.status in (ProjectStatus.extracting, ProjectStatus.generating):
            raise DiagramBusy("generation is already in progress")
        body = body or GenerateRequest()
        _start(pid, body.types, body.reextract)
        return store.load(pid)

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

    @app.post("/projects/{pid}/diagrams/{dtype}/refine")
    async def refine(pid: PID, dtype: DiagramType, body: RefineRequest, owner: OwnerHdr = None):
        _own(pid, owner)
        rec = await engine.refine(pid, dtype, body.instruction)
        return {"version": rec.version, "attempts": rec.attempts, "record": rec}

    @app.post("/projects/{pid}/diagrams/{dtype}/revert")
    async def revert(pid: PID, dtype: DiagramType, body: RevertRequest, owner: OwnerHdr = None):
        _own(pid, owner)
        rec = await engine.revert(pid, dtype, body.version)
        return {"version": rec.version, "record": rec}

    @app.post("/projects/{pid}/diagrams/{dtype}/reattach")
    async def reattach(pid: PID, dtype: DiagramType, owner: OwnerHdr = None):
        _own(pid, owner)
        st = await engine.reattach(pid, dtype)
        return {"status": "ok", "state": st}

    return app
