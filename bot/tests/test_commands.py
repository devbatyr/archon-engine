from __future__ import annotations

import asyncio
from typing import Any

from archon_bot.api import ArchonError
from archon_bot.flows import (
    DIAGRAMS,
    history_text,
    projects_text,
    refine_flow,
    resolve_current,
    revert_flow,
    status_text,
    use_project,
)
from tests.test_wait import FakeClock, FakeMessenger, ev

OWNER = "tg:1"
PID = "abcdefabcdef"
JOB = "j" * 12


class FakeApi:
    def __init__(self, result: dict[str, Any] | None = None, refine_error: ArchonError | None = None) -> None:
        self.result = result or {}
        self.refine_error = refine_error
        self.png_asked: list[str] = []
        self.projects: list[dict[str, Any]] = []
        self.history_rows: list[dict[str, Any]] = []
        self.project = {"id": PID, "name": "Лавка", "status": "ready", "diagrams": {d: {"status": "ready"} for d in DIAGRAMS}}
        self.jobs: list[dict[str, Any]] = []
        self.pages: list[tuple[list[dict[str, Any]], int]] = []

    async def refine(self, owner, pid, instruction):
        if self.refine_error:
            raise self.refine_error
        self.pages = [([ev(1, "stage_started", JOB, "patch")], 1), ([ev(2, "job_done", JOB, status="done")], 2)]
        return JOB

    async def revert(self, owner, pid, version):
        self.pages = [([ev(1, "job_done", JOB, status="done")], 1)]
        return JOB

    async def events(self, owner, pid, after):
        return self.pages.pop(0) if self.pages else ([], after)

    async def get_job(self, owner, job_id):
        return {"id": job_id, "status": "done", "result": self.result}

    async def png(self, owner, pid, dtype):
        self.png_asked.append(dtype)
        return f"PNG-{dtype}".encode()

    async def history(self, owner, pid):
        return self.history_rows

    async def list_projects(self, owner):
        return self.projects

    async def get_project(self, owner, pid):
        if pid != PID:
            raise ArchonError(404, "Проект не найден")
        return self.project

    async def project_jobs(self, owner, pid):
        return self.jobs


def kw():
    clock = FakeClock()
    return {"interval": 1.0, "timeout": 1800.0, "now": clock.now, "sleep": clock.sleep}


def texts(msgr):
    return [c[1] for c in msgr.calls if c[0] == "send"]


def docs(msgr):
    return [c[1] for c in msgr.calls if c[0] == "doc"]


def test_refine_without_change_says_so_and_sends_nothing_else():
    api, msgr = FakeApi(result={"changed": False, "summary": "ничего не меняй", "rendered_diagrams": []}), FakeMessenger()
    asyncio.run(refine_flow(api, msgr, OWNER, PID, "ничего не меняй", **kw()))
    assert [t for t in texts(msgr) if t.startswith("Изменений нет:")] == ["Изменений нет: ничего не меняй"]
    assert docs(msgr) == [] and api.png_asked == []


def test_refine_with_change_sends_summary_rendered_pngs_and_unrendered():
    result = {
        "changed": True,
        "summary": "Заменил RabbitMQ на Kafka",
        "rendered_diagrams": ["container_services", "system_context"],
        "unrendered_diagrams": [{"diagram": "deployment_runtime", "reason": "detached", "error": None}],
    }
    api, msgr = FakeApi(result=result), FakeMessenger()
    asyncio.run(refine_flow(api, msgr, OWNER, PID, "Замени RabbitMQ на Kafka", **kw()))
    assert "Заменил RabbitMQ на Kafka" in texts(msgr)
    assert docs(msgr) == [("system_context.png", "Контекст системы"), ("container_services.png", "Контейнеры и сервисы")]
    assert texts(msgr)[-1] == "Не перерисованы: Развёртывание (диаграмма отсоединена от правок)"


def test_refine_during_a_job_is_reported_as_busy():
    err = ArchonError(409, "Проект сейчас занят — дождитесь окончания текущей задачи")
    msgr = FakeMessenger()
    asyncio.run(refine_flow(FakeApi(refine_error=err), msgr, OWNER, PID, "x", **kw()))
    assert texts(msgr) == ["Проект сейчас занят — дождитесь окончания текущей задачи"]


def test_failed_refine_job_shows_its_error():
    api = FakeApi()

    async def failing_get_job(owner, job_id):
        return {"id": job_id, "status": "failed", "error": "could not produce valid patch", "result": None}

    api.get_job = failing_get_job  # type: ignore[method-assign]
    msgr = FakeMessenger()
    asyncio.run(refine_flow(api, msgr, OWNER, PID, "x", **kw()))
    assert "could not produce valid patch" in texts(msgr) and docs(msgr) == []


def test_history_is_last_ten_newest_first_with_short_instructions():
    rows = [{"version": 1, "instruction": None}] + [{"version": v, "instruction": f"правка {v} " + "очень " * 20} for v in range(2, 13)]
    api = FakeApi()
    api.history_rows = rows
    lines = asyncio.run(history_text(api, OWNER, PID)).splitlines()
    assert len(lines) == 10 and lines[0].startswith("v12 — ") and lines[-1].startswith("v3 — ")
    assert all(len(line.split(" — ", 1)[1]) <= 60 for line in lines)
    assert lines[0].endswith("…")
    api.history_rows = rows[:1]
    assert asyncio.run(history_text(api, OWNER, PID)) == "v1 — исходная"


def test_revert_needs_a_number_then_behaves_like_refine():
    msgr = FakeMessenger()
    api = FakeApi(result={"reverted_to": 1, "rendered_diagrams": ["data_model_erd"], "unrendered_diagrams": []})
    asyncio.run(revert_flow(api, msgr, OWNER, PID, "абв", **kw()))
    assert texts(msgr) == ["Использование: /revert <номер версии>"]
    msgr = FakeMessenger()
    asyncio.run(revert_flow(api, msgr, OWNER, PID, "1", **kw()))
    assert "Откат к версии 1" in texts(msgr) and docs(msgr) == [("data_model_erd.png", "Модель данных")]


def test_projects_list_is_ten_and_marks_current():
    api = FakeApi()
    api.projects = [{"id": f"p{i:011d}", "name": f"Проект {i}", "status": "ready"} for i in range(12)]
    lines = asyncio.run(projects_text(api, OWNER, current="p%011d" % 3)).splitlines()
    assert len(lines) == 10
    assert lines[3].startswith("• p00000000003 — Проект 3 — ready")
    assert sum(1 for line in lines if line.startswith("•")) == 1


def test_use_foreign_or_unknown_id_is_not_found():
    msgr = FakeMessenger()
    assert asyncio.run(use_project(FakeApi(), msgr, OWNER, "ffffffffffff")) is None
    assert texts(msgr) == ["Проект не найден"]
    msgr = FakeMessenger()
    assert asyncio.run(use_project(FakeApi(), msgr, OWNER, PID)) == PID
    assert texts(msgr) == ["Текущий проект: Лавка (abcdefabcdef)"]


def test_status_shows_diagrams_and_active_job_with_position():
    api = FakeApi()
    api.project["diagrams"]["data_model_erd"] = {"status": "failed"}
    api.jobs = [{"id": JOB, "kind": "refine_project", "status": "queued", "position": 2}]
    text = asyncio.run(status_text(api, OWNER, PID))
    assert "Лавка" in text and "Модель данных: failed" in text and "Контекст системы: ready" in text
    assert "Активная задача: refine_project, позиция 2" in text
    api.jobs = []
    assert "Активная задача" not in asyncio.run(status_text(api, OWNER, PID))


def test_current_project_defaults_to_newest_then_none():
    api = FakeApi()
    api.projects = [{"id": "newest00000a"}, {"id": "older0000000"}]
    assert asyncio.run(resolve_current(api, OWNER, None)) == "newest00000a"
    assert asyncio.run(resolve_current(api, OWNER, "older0000000")) == "older0000000"
    api.projects = []
    assert asyncio.run(resolve_current(api, OWNER, None)) is None
