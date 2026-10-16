from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Callable, TypeVar

from .errors import ProjectNotFound
from .models import DiagramType, Entities, Job, Project, utcnow

log = logging.getLogger("archon.store")
ID_RE = re.compile(r"^[a-f0-9]{12}$")
T = TypeVar("T")


class ProjectStore:
    """File-based storage.

    <root>/projects/<id>/
        project.json            state + version history (atomic writes)
        research.md             input document
        entities.json           extracted architecture entities
        diagrams/<type>/vNNNN.mmd|png
        tmp/                    render candidates (never visible as versions)
    """

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir).resolve()
        self.root = self.data_dir / "projects"
        self.root.mkdir(parents=True, exist_ok=True)
        self._plocks: dict[str, asyncio.Lock] = {}
        self._dlocks: dict[tuple[str, DiagramType], asyncio.Lock] = {}
        self._olocks: dict[str, asyncio.Lock] = {}

    # ---- paths
    def project_dir(self, pid: str) -> Path:
        if not ID_RE.match(pid):
            raise ProjectNotFound(pid)
        return self.root / pid

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.data_dir))

    def version_paths(self, pid: str, dtype: DiagramType, version: int) -> tuple[Path, Path]:
        d = self.project_dir(pid) / "diagrams" / dtype.value
        return d / f"v{version:04d}.mmd", d / f"v{version:04d}.png"

    def candidate_paths(self, pid: str) -> tuple[Path, Path]:
        d = self.project_dir(pid) / "tmp"
        d.mkdir(parents=True, exist_ok=True)
        n = uuid.uuid4().hex[:10]
        return d / f"cand-{n}.mmd", d / f"cand-{n}.png"

    # ---- locks
    def project_lock(self, pid: str) -> asyncio.Lock:
        return self._plocks.setdefault(pid, asyncio.Lock())

    def op_lock(self, pid: str) -> asyncio.Lock:
        """Held for a whole generate / refine / revert of the project (spans LLM calls, unlike project_lock)."""
        return self._olocks.setdefault(pid, asyncio.Lock())

    def diagram_lock(self, pid: str, dtype: DiagramType) -> asyncio.Lock:
        return self._dlocks.setdefault((pid, dtype), asyncio.Lock())

    # ---- project CRUD
    def exists(self, pid: str) -> bool:
        return ID_RE.match(pid) is not None and (self.root / pid / "project.json").is_file()

    def create(self, project: Project, research_md: str) -> None:
        d = self.project_dir(project.id)
        d.mkdir(parents=True, exist_ok=False)
        (d / "research.md").write_text(research_md, encoding="utf-8")
        self.save(project)

    def load(self, pid: str) -> Project:
        p = self.project_dir(pid) / "project.json"
        if not p.is_file():
            raise ProjectNotFound(pid)
        return Project.model_validate_json(p.read_text(encoding="utf-8"))

    def save(self, project: Project) -> None:
        project.updated_at = utcnow()
        target = self.project_dir(project.id) / "project.json"
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(project.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, target)

    async def mutate(self, pid: str, fn: Callable[[Project], T]) -> T:
        """Load -> fn(project) -> save, serialised per project."""
        async with self.project_lock(pid):
            project = self.load(pid)
            result = fn(project)
            self.save(project)
            return result

    def list_ids(self) -> list[str]:
        return sorted(
            p.name for p in self.root.iterdir() if ID_RE.match(p.name) and (p / "project.json").is_file()
        )

    def list(self) -> list[Project]:
        out = []
        for pid in self.list_ids():
            try:
                out.append(self.load(pid))
            except Exception:  # corrupt project must not break listing
                log.exception("cannot load project %s", pid)
        return sorted(out, key=lambda p: p.created_at, reverse=True)

    def delete(self, pid: str) -> None:
        d = self.project_dir(pid)
        if not d.is_dir():
            raise ProjectNotFound(pid)
        shutil.rmtree(d)
        self._plocks.pop(pid, None)
        self._olocks.pop(pid, None)
        for k in [k for k in self._dlocks if k[0] == pid]:
            self._dlocks.pop(k, None)

    # ---- jobs
    def save_job(self, job: Job) -> None:
        d = self.project_dir(job.project_id) / "jobs"
        d.mkdir(exist_ok=True)
        tmp = d / f"{job.id}.json.tmp"
        tmp.write_text(job.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, d / f"{job.id}.json")

    def load_jobs(self, pid: str) -> list[Job]:
        out = []
        for f in sorted((self.project_dir(pid) / "jobs").glob("*.json")):
            try:
                out.append(Job.model_validate_json(f.read_text(encoding="utf-8")))
            except Exception:  # one corrupt job file must not stop the service
                log.exception("cannot load job %s", f)
        return out

    # ---- artifacts
    def research_text(self, pid: str) -> str:
        return (self.project_dir(pid) / "research.md").read_text(encoding="utf-8")

    def entities_dir(self, pid: str) -> Path:
        d = self.project_dir(pid) / "entities"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_entities_version(self, pid: str, entities: Entities, version: int) -> Path:
        edir = self.entities_dir(pid)
        v_file = edir / f"v{version:04d}.json"
        content = entities.model_dump_json(indent=2)
        v_file.write_text(content, encoding="utf-8")
        # Keep entities.json as a copy of the current version for backward compatibility
        (self.project_dir(pid) / "entities.json").write_text(content, encoding="utf-8")
        return v_file

    def load_entities_version(self, pid: str, version: int) -> Entities:
        v_file = self.entities_dir(pid) / f"v{version:04d}.json"
        if not v_file.is_file():
            if version == 1:
                ent = self.load_entities(pid)
                if ent is not None:
                    return ent
            raise FileNotFoundError(f"entities version {version} not found")
        return Entities.model_validate_json(v_file.read_text(encoding="utf-8"))

    def save_entities(self, pid: str, entities: Entities, version: int = 1) -> None:
        self.save_entities_version(pid, entities, version)

    def load_entities(self, pid: str) -> Entities | None:
        p = self.project_dir(pid) / "entities.json"
        if not p.is_file():
            return None
        return Entities.model_validate_json(p.read_text(encoding="utf-8"))

    def read_mmd(self, pid: str, dtype: DiagramType, version: int) -> str:
        return self.version_paths(pid, dtype, version)[0].read_text(encoding="utf-8")
