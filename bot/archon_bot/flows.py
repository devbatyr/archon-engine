"""Bot scenarios without aiogram: they talk to Telegram only through `Messenger`, to Archon only through `ArchonClient`."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Protocol

from .api import ArchonError

STAGE_TEXTS: dict[str, str] = {
    "extract_system": "Читаю документ: компоненты",
    "extract_relations": "Связи",
    "extract_data": "Модель данных",
    "extract_scenarios": "Сценарии",
    "extract_deployment": "Развёртывание",
    "localize_labels": "Перевод подписей",
    "patch": "Применяю правку",
    "render": "Рисую диаграммы",
}
TIMEOUT_TEXT = "Задача идёт дольше 30 минут. Проверьте позже: /status"
BAD_FILE_TEXT = "Пришлите .md или .txt до 1 МБ"
MAX_DOC_BYTES = 1_000_000
DIAGRAMS = ["system_context", "container_services", "data_flow_sequence", "data_model_erd", "deployment_runtime"]
TITLES: dict[str, str] = {
    "system_context": "Контекст системы",
    "container_services": "Контейнеры и сервисы",
    "data_flow_sequence": "Поток данных",
    "data_model_erd": "Модель данных",
    "deployment_runtime": "Развёртывание",
}


class Messenger(Protocol):
    async def send_text(self, text: str) -> Any: ...

    async def edit_text(self, handle: Any, text: str) -> None: ...

    async def send_document(self, data: bytes, filename: str, caption: str = "") -> None: ...


class EventSource(Protocol):
    async def events(self, owner: str, pid: str, after: int) -> tuple[list[dict[str, Any]], int]: ...

    async def get_job(self, owner: str, job_id: str) -> dict[str, Any]: ...


async def wait_job(
    api: EventSource,
    msgr: Messenger,
    owner: str,
    pid: str,
    job_id: str,
    progress_msg: Any,
    *,
    interval: float,
    timeout: float,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any] | None:
    """Follow the project events until `job_done` of this job; show the stage in `progress_msg`.

    Returns the job (from GET /jobs/{id}) when it is done, or None after `timeout` seconds (and says so in the chat).
    Events of other jobs are ignored; the message is edited only when its text really changes.
    """
    start = now()
    after = 0
    shown = ""
    while True:
        events, after = await api.events(owner, pid, after)
        for e in events:
            if e.get("job_id") != job_id:
                continue
            if e["type"] == "stage_started":
                text = STAGE_TEXTS.get(e.get("data", {}).get("stage", ""))
                if text and text != shown:
                    await msgr.edit_text(progress_msg, text)
                    shown = text
            elif e["type"] == "job_done":
                return await api.get_job(owner, job_id)
        if now() - start >= timeout:
            await msgr.send_text(TIMEOUT_TEXT)
            return None
        await sleep(interval)


# ---------------------------------------------------------------- 8.4: create a project from a document
def validate_document(filename: str, size: int) -> str | None:
    """None if the document is acceptable, otherwise the text to answer with."""
    if not filename.lower().endswith((".md", ".txt")) or size > MAX_DOC_BYTES:
        return BAD_FILE_TEXT
    return None


def default_prompt(filename: str, caption: str) -> str:
    text = (caption or "").strip()
    return text or f"Архитектура системы по документу {filename}"


async def deliver_diagrams(api: Any, msgr: Messenger, owner: str, pid: str, project: dict[str, Any]) -> None:
    """Ready diagrams as documents (never as photos: Telegram recompresses them), the others in one message."""
    broken: list[str] = []
    for dtype in DIAGRAMS:
        st = project.get("diagrams", {}).get(dtype, {})
        if st.get("status") == "ready":
            await msgr.send_document(await api.png(owner, pid, dtype), f"{dtype}.png", caption=TITLES[dtype])
        else:
            err = (st.get("last_error") or "нет подробностей").splitlines()[0]
            broken.append(f"{TITLES[dtype]} — {err}")
    if broken:
        await msgr.send_text("Не построены: " + "\n".join(broken))


async def create_project(
    api: Any,
    msgr: Messenger,
    owner: str,
    filename: str,
    content: bytes,
    caption: str,
    *,
    interval: float,
    timeout: float,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str | None:
    """Upload the document, follow the job, send the diagrams. Returns the project id (the new current project) or None."""
    bad = validate_document(filename, len(content))
    if bad:
        await msgr.send_text(bad)
        return None
    try:
        pid, job_id = await api.create_from_file(owner, default_prompt(filename, caption), filename, content)
    except ArchonError as e:
        await msgr.send_text(e.user_message)
        return None
    job = await api.get_job(owner, job_id)
    progress = await msgr.send_text(f"Принято, проект {pid}. В очереди: {job.get('position')}")
    job = await wait_job(api, msgr, owner, pid, job_id, progress, interval=interval, timeout=timeout, now=now, sleep=sleep)
    if job is None:
        return pid  # the timeout message was already sent
    if job.get("status") == "failed":
        await msgr.send_text(job.get("error") or "Задача завершилась с ошибкой")
        return pid
    await deliver_diagrams(api, msgr, owner, pid, await api.get_project(owner, pid))
    return pid


# ---------------------------------------------------------------- 8.5: refine, revert, history, projects, status
REASONS = {"detached": "диаграмма отсоединена от правок", "failed": "ошибка сборки"}


def short_instruction(text: str) -> str:
    return text if len(text) <= 60 else text[:59] + "…"


async def _send_rendered(api: Any, msgr: Messenger, owner: str, pid: str, rendered: list[str]) -> None:
    for dtype in DIAGRAMS:
        if dtype in rendered:
            await msgr.send_document(await api.png(owner, pid, dtype), f"{dtype}.png", caption=TITLES[dtype])


async def deliver_result(api: Any, msgr: Messenger, owner: str, pid: str, result: dict[str, Any]) -> None:
    """After a refine or revert job: summary, the PNGs that were redrawn, and what was not."""
    if result.get("changed") is False:
        await msgr.send_text(f"Изменений нет: {result.get('summary', '')}".rstrip())
        return
    if result.get("summary"):
        await msgr.send_text(result["summary"])
    await _send_rendered(api, msgr, owner, pid, result.get("rendered_diagrams") or [])
    unrendered = result.get("unrendered_diagrams") or []
    if unrendered:
        parts = []
        for u in unrendered:
            reason = REASONS.get(u.get("reason", ""), u.get("reason") or "")
            if u.get("error"):
                reason = f"{reason}: {u['error'].splitlines()[0]}" if reason else u["error"].splitlines()[0]
            parts.append(f"{TITLES.get(u['diagram'], u['diagram'])} ({reason})")
        await msgr.send_text("Не перерисованы: " + ", ".join(parts))


async def _follow(api: Any, msgr: Messenger, owner: str, pid: str, job_id: str, first: str, **kw: Any) -> dict[str, Any] | None:
    progress = await msgr.send_text(first)
    job = await wait_job(api, msgr, owner, pid, job_id, progress, **kw)
    if job is None:
        return None
    if job.get("status") == "failed":
        await msgr.send_text(job.get("error") or "Задача завершилась с ошибкой")
        return None
    return job


async def refine_flow(api: Any, msgr: Messenger, owner: str, pid: str, instruction: str, **kw: Any) -> None:
    try:
        job_id = await api.refine(owner, pid, instruction)
    except ArchonError as e:
        await msgr.send_text(e.user_message)
        return
    job = await _follow(api, msgr, owner, pid, job_id, "Правлю проект…", **kw)
    if job:
        await deliver_result(api, msgr, owner, pid, job.get("result") or {})


async def revert_flow(api: Any, msgr: Messenger, owner: str, pid: str, version_text: str, **kw: Any) -> None:
    try:
        version = int(version_text.strip())
    except ValueError:
        await msgr.send_text("Использование: /revert <номер версии>")
        return
    try:
        job_id = await api.revert(owner, pid, version)
    except ArchonError as e:
        await msgr.send_text(e.user_message)
        return
    job = await _follow(api, msgr, owner, pid, job_id, "Откатываю…", **kw)
    if job:
        result = job.get("result") or {}
        await msgr.send_text(f"Откат к версии {result.get('reverted_to', version)}")
        await deliver_result(api, msgr, owner, pid, result)


async def history_text(api: Any, owner: str, pid: str) -> str:
    rows = sorted(await api.history(owner, pid), key=lambda r: r["version"], reverse=True)[:10]
    lines = [f"v{r['version']} — {short_instruction(r['instruction']) if r.get('instruction') else 'исходная'}" for r in rows]
    return "\n".join(lines) or "Версий пока нет"


async def projects_text(api: Any, owner: str, current: str | None) -> str:
    projects = (await api.list_projects(owner))[:10]
    if not projects:
        return "Проектов пока нет. Сначала пришлите документ .md"
    return "\n".join(f"{'• ' if p['id'] == current else '  '}{p['id']} — {p['name']} — {p['status']}" for p in projects)


async def use_project(api: Any, msgr: Messenger, owner: str, pid: str) -> str | None:
    try:
        p = await api.get_project(owner, pid)
    except ArchonError as e:
        await msgr.send_text(e.user_message)
        return None
    await msgr.send_text(f"Текущий проект: {p['name']} ({pid})")
    return pid


async def status_text(api: Any, owner: str, pid: str) -> str:
    p = await api.get_project(owner, pid)
    lines = [f"Проект {p['name']} ({pid}): {p['status']}"]
    lines += [f"{TITLES[d]}: {p['diagrams'][d]['status']}" for d in DIAGRAMS]
    active = [j for j in await api.project_jobs(owner, pid) if j.get("status") in ("queued", "running")]
    if active:
        lines.append(f"Активная задача: {active[0]['kind']}, позиция {active[0].get('position')}")
    return "\n".join(lines)


async def resolve_current(api: Any, owner: str, current: str | None) -> str | None:
    """The chat's current project; without one, the newest project of the owner (the API lists newest first)."""
    if current:
        return current
    projects = await api.list_projects(owner)
    return projects[0]["id"] if projects else None
