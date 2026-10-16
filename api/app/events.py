from __future__ import annotations

import asyncio
import json
import logging
from contextvars import ContextVar
from typing import Any

import httpx

from .models import utcnow
from .storage import ProjectStore

log = logging.getLogger("archon.events")

# Set by the job worker so that every event emitted deep inside the pipeline carries the id of its job.
current_job: ContextVar[str | None] = ContextVar("current_job", default=None)

EVENT_TYPES = ("stage_started", "stage_done", "diagram_ready", "diagram_failed", "job_done")


class EventLog:
    """Append-only per-project event log (projects/<id>/events.jsonl) with optional webhook delivery per job.

    Polling (`read`) is the reliable channel. A callback is best effort: delivered in order by a separate task,
    retried with backoff, and a dead receiver can never slow down or fail the pipeline.
    """

    def __init__(self, store: ProjectStore, http: httpx.AsyncClient | None = None, retries: int = 3, delay: float = 1.0):
        self.store = store
        self._http = http
        self._own_http = http is None
        self.retries = retries
        self.delay = delay
        self._counters: dict[str, int] = {}
        self._callbacks: dict[str, str] = {}
        self._outbox: dict[str, asyncio.Queue] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------ log
    def _path(self, pid: str):
        return self.store.project_dir(pid) / "events.jsonl"

    def emit(self, pid: str, type: str, job_id: str | None = None, **data: Any) -> dict | None:
        """Never raises: events are observability, not control flow."""
        try:
            path = self._path(pid)
            if not path.parent.is_dir():
                return None  # project deleted
            if pid not in self._counters:
                self._counters[pid] = sum(1 for _ in path.open("rb")) if path.is_file() else 0
            self._counters[pid] += 1
            job_id = job_id or current_job.get()
            ev = {"n": self._counters[pid], "ts": utcnow().isoformat(), "type": type, "project_id": pid, "job_id": job_id, "data": data}
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            if job_id in self._callbacks:
                self._deliver_later(job_id, ev)
            return ev
        except Exception:
            log.exception("cannot emit %s for %s", type, pid)
            return None

    def read(self, pid: str, after: int = 0, limit: int = 500) -> list[dict]:
        path = self._path(pid)
        if not path.is_file():
            return []
        out: list[dict] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue  # a torn last line
            if ev["n"] > after:
                out.append(ev)
                if len(out) >= limit:
                    break
        return out

    def forget(self, pid: str) -> None:
        self._counters.pop(pid, None)

    # ------------------------------------------------------------ callbacks
    def register_callback(self, job_id: str, url: str | None) -> None:
        if url:
            self._callbacks[job_id] = url

    def _deliver_later(self, job_id: str, ev: dict) -> None:
        q = self._outbox.get(job_id)
        if q is None:
            q = self._outbox[job_id] = asyncio.Queue()
            t = asyncio.create_task(self._deliver_loop(job_id, q))
            self._tasks.add(t)
            t.add_done_callback(self._tasks.discard)
        q.put_nowait(ev)

    async def _deliver_loop(self, job_id: str, q: asyncio.Queue) -> None:
        url = self._callbacks[job_id]
        try:
            while True:
                ev = await q.get()
                await self._post(url, {"project_id": ev["project_id"], "job_id": job_id, "event": ev})
                if ev["type"] == "job_done":
                    return
        finally:
            self._outbox.pop(job_id, None)
            self._callbacks.pop(job_id, None)

    async def _post(self, url: str, body: dict) -> None:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False)
        for attempt in range(self.retries):
            try:
                r = await self._http.post(url, json=body)
                if r.status_code < 300:
                    return
                err = f"HTTP {r.status_code}"
            except Exception as e:  # unreachable receiver, timeout, bad URL ...
                err = repr(e)
            log.warning("callback %s failed (attempt %d/%d): %s", url, attempt + 1, self.retries, err)
            if attempt + 1 < self.retries:
                await asyncio.sleep(self.delay * 2**attempt)
        log.warning("callback %s given up for event %s", url, body["event"]["type"])

    async def aclose(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._http is not None and self._own_http:
            await self._http.aclose()
