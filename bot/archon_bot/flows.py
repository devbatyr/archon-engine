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
