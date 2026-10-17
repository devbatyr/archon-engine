from __future__ import annotations

import asyncio
from typing import Any

from archon_bot.flows import TIMEOUT_TEXT, wait_job


class FakeMessenger:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def send_text(self, text: str) -> Any:
        self.calls.append(("send", text))
        return f"msg{len(self.calls)}"

    async def edit_text(self, handle: Any, text: str) -> None:
        self.calls.append(("edit", (handle, text)))

    async def send_document(self, data: bytes, filename: str, caption: str = "") -> None:
        self.calls.append(("doc", (filename, caption)))


class ScriptedApi:
    """events() answers from a script; each call records the `after` it was asked with."""

    def __init__(self, pages: list[tuple[list[dict[str, Any]], int]], job: dict[str, Any] | None = None) -> None:
        self.pages = list(pages)
        self.asked_after: list[int] = []
        self.job = job or {"id": "j" * 12, "status": "done", "result": {}}
        self.job_asked = 0

    async def events(self, owner: str, pid: str, after: int):
        self.asked_after.append(after)
        if self.pages:
            return self.pages.pop(0)
        return [], after

    async def get_job(self, owner: str, job_id: str):
        self.job_asked += 1
        return self.job


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def ev(n, type_, job, stage=None, **data):
    d = {"stage": stage} if stage else {}
    d.update(data)
    return {"n": n, "type": type_, "job_id": job, "project_id": "p" * 12, "data": d}


JOB = "j" * 12
OTHER = "o" * 12


def run_wait(api, msgr, clock, timeout=1800.0, interval=3.0):
    return asyncio.run(
        wait_job(api, msgr, "tg:1", "p" * 12, JOB, "progress-msg", interval=interval, timeout=timeout, now=clock.now, sleep=clock.sleep)
    )


def test_stage_texts_follow_events_and_foreign_jobs_are_ignored():
    pages = [
        ([ev(1, "stage_started", JOB, "extract_system"), ev(2, "stage_started", OTHER, "extract_data")], 2),
        ([ev(3, "stage_done", JOB, "extract_system"), ev(4, "stage_started", JOB, "extract_relations")], 4),
        ([ev(5, "stage_started", JOB, "extract_data"), ev(6, "job_done", JOB, status="done")], 6),
    ]
    api, msgr, clock = ScriptedApi(pages), FakeMessenger(), FakeClock()
    job = run_wait(api, msgr, clock)
    edits = [c[1][1] for c in msgr.calls if c[0] == "edit"]
    assert edits == ["Читаю документ: компоненты", "Связи", "Модель данных"]  # the other job's extract_data on page 1 is skipped
    assert all(h == "progress-msg" for h, _ in [c[1] for c in msgr.calls if c[0] == "edit"])
    assert job["status"] == "done" and api.job_asked == 1


def test_after_grows_with_the_last_number_seen():
    pages = [([ev(1, "stage_started", OTHER, "extract_system")], 1), ([ev(2, "stage_done", JOB, "x")], 2), ([ev(3, "job_done", JOB)], 3)]
    api = ScriptedApi(pages)
    run_wait(api, FakeMessenger(), FakeClock())
    assert api.asked_after == [0, 1, 2]


def test_same_stage_twice_edits_the_message_once():
    pages = [
        ([ev(1, "stage_started", JOB, "extract_system")], 1),
        ([ev(2, "stage_done", JOB, "extract_system"), ev(3, "stage_started", JOB, "extract_system")], 3),
        ([ev(4, "job_done", JOB)], 4),
    ]
    msgr = FakeMessenger()
    run_wait(ScriptedApi(pages), msgr, FakeClock())
    assert [c for c in msgr.calls if c[0] == "edit"] == [("edit", ("progress-msg", "Читаю документ: компоненты"))]


def test_unknown_stage_does_not_change_the_text():
    pages = [([ev(1, "stage_started", JOB, "some_future_stage")], 1), ([ev(2, "job_done", JOB)], 2)]
    msgr = FakeMessenger()
    run_wait(ScriptedApi(pages), msgr, FakeClock())
    assert not [c for c in msgr.calls if c[0] == "edit"]


def test_timeout_returns_none_and_tells_the_user():
    clock = FakeClock()
    msgr = FakeMessenger()
    job = run_wait(ScriptedApi([]), msgr, clock, timeout=10.0, interval=3.0)
    assert job is None
    assert msgr.calls == [("send", TIMEOUT_TEXT)] and TIMEOUT_TEXT == "Задача идёт дольше 30 минут. Проверьте позже: /status"
    assert clock.sleeps == [3.0, 3.0, 3.0, 3.0]  # polled every BOT_POLL_INTERVAL until the 10 s budget was used
    assert clock.t >= 10.0


def test_polls_at_the_configured_interval():
    pages = [([], 0), ([], 0), ([ev(1, "job_done", JOB)], 1)]
    clock = FakeClock()
    run_wait(ScriptedApi(pages), FakeMessenger(), clock, interval=0.5)
    assert clock.sleeps == [0.5, 0.5]
