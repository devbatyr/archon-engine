from __future__ import annotations

import asyncio
from typing import Any

import pytest

from archon_bot.api import ArchonError
from archon_bot.flows import (
    BAD_FILE_TEXT,
    DIAGRAMS,
    create_project,
    default_prompt,
    validate_document,
)
from tests.test_wait import FakeClock, FakeMessenger, ev

OWNER = "tg:1"
PID = "abcdefabcdef"
JOB = "j" * 12


class FakeApi:
    def __init__(self, failed: str | None = None, create_error: ArchonError | None = None, job_error: str | None = None) -> None:
        self.create_error = create_error
        self.job_error = job_error
        self.prompts: list[str] = []
        self.png_asked: list[str] = []
        self.failed = failed
        self.pages = [([ev(1, "stage_started", JOB, "extract_system")], 1), ([ev(2, "job_done", JOB, status="done")], 2)]

    async def create_from_file(self, owner: str, prompt: str, filename: str, content: bytes):
        self.prompts.append(prompt)
        if self.create_error:
            raise self.create_error
        self.pages = [([ev(1, "stage_started", JOB, "extract_system")], 1), ([ev(2, "job_done", JOB, status="done")], 2)]
        return PID, JOB

    async def get_job(self, owner: str, job_id: str) -> dict[str, Any]:
        if self.job_error is not None:
            return {"id": job_id, "status": "failed", "error": self.job_error, "position": None}
        return {"id": job_id, "status": "done", "position": 1, "result": {}}

    async def events(self, owner: str, pid: str, after: int):
        if self.pages:
            return self.pages.pop(0)
        return [], after

    async def get_project(self, owner: str, pid: str) -> dict[str, Any]:
        diagrams = {}
        for d in DIAGRAMS:
            status = "failed" if d == self.failed else "ready"
            diagrams[d] = {"type": d, "status": status, "last_error": "Parse error on line 2: unexpected token\nmore" if status == "failed" else None}
        return {"id": PID, "status": "partial", "diagrams": diagrams}

    async def png(self, owner: str, pid: str, dtype: str) -> bytes:
        self.png_asked.append(dtype)
        return f"PNG-{dtype}".encode()


def run_create(api, msgr, filename="arch.md", caption="", content=b"# doc", **kw):
    clock = FakeClock()
    return asyncio.run(
        create_project(api, msgr, OWNER, filename, content, caption, interval=1.0, timeout=1800.0, now=clock.now, sleep=clock.sleep, **kw)
    )


def test_full_scenario_four_ready_one_failed():
    api, msgr = FakeApi(failed="data_model_erd"), FakeMessenger()
    pid = run_create(api, msgr)
    assert pid == PID
    docs = [c[1] for c in msgr.calls if c[0] == "doc"]
    assert docs == [
        ("system_context.png", "Контекст системы"),
        ("container_services.png", "Контейнеры и сервисы"),
        ("data_flow_sequence.png", "Поток данных"),
        ("deployment_runtime.png", "Развёртывание"),
    ]
    texts = [c[1] for c in msgr.calls if c[0] == "send"]
    assert texts[0] == f"Принято, проект {PID}. В очереди: 1"
    summary = [t for t in texts if t.startswith("Не построены")]
    assert summary == ["Не построены: Модель данных — Parse error on line 2: unexpected token"]  # first line only
    assert len([t for t in texts if t.startswith("Не построены")]) == 1
    assert "data_model_erd" not in api.png_asked and len(api.png_asked) == 4


def test_all_ready_sends_no_summary_message():
    msgr = FakeMessenger()
    run_create(FakeApi(), msgr)
    assert not [c for c in msgr.calls if c[0] == "send" and c[1].startswith("Не построены")]
    assert len([c for c in msgr.calls if c[0] == "doc"]) == 5


def test_failed_job_sends_its_error():
    msgr = FakeMessenger()
    run_create(FakeApi(job_error="document has no entities"), msgr)
    assert ("send", "document has no entities") in msgr.calls
    assert not [c for c in msgr.calls if c[0] == "doc"]


def test_too_busy_is_reported_and_no_progress_message():
    msgr = FakeMessenger()
    err = ArchonError(429, "У вас уже 2 задачи в очереди — дождитесь их окончания")
    assert run_create(FakeApi(create_error=err), msgr) is None
    assert msgr.calls == [("send", "У вас уже 2 задачи в очереди — дождитесь их окончания")]


def test_rejects_extension_and_size():
    assert validate_document("arch.md", 10) is None
    assert validate_document("ARCH.TXT", 10) is None
    assert validate_document("arch.pdf", 10) == BAD_FILE_TEXT
    assert validate_document("arch.md", 1_000_001) == BAD_FILE_TEXT
    assert validate_document("arch.md", 1_000_000) is None
    assert BAD_FILE_TEXT == "Пришлите .md или .txt до 1 МБ"


def test_default_prompt_and_caption_as_prompt():
    assert default_prompt("arch.md", "") == "Архитектура системы по документу arch.md"
    assert default_prompt("arch.md", "  Банк  ") == "Банк"
    api = FakeApi()
    run_create(api, FakeMessenger(), filename="arch.md", caption="")
    assert api.prompts[-1] == "Архитектура системы по документу arch.md"
    run_create(api, FakeMessenger(), filename="arch.md", caption="Мой документ")
    assert api.prompts[-1] == "Мой документ"
