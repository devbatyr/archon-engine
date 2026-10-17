"""Bot scenarios without aiogram: they talk to Telegram only through `Messenger`, to Archon only through `ArchonClient`."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Protocol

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
