from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from archon_bot.api import ArchonClient, ArchonError

OWNER = "tg:42"
PID = "abcdefabcdef"


def make(handler) -> ArchonClient:
    http = httpx.AsyncClient(base_url="http://api:8000", transport=httpx.MockTransport(handler))
    return ArchonClient("http://api:8000", "tok-123", http=http)


def run(coro):
    return asyncio.run(coro)


def check_headers(req: httpx.Request) -> None:
    assert req.headers["authorization"] == "Bearer tok-123"
    assert req.headers["x-archon-owner"] == OWNER


def test_create_from_file_posts_multipart_with_both_headers():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["req"] = req
        return httpx.Response(202, json={"id": PID, "job_id": "j" * 12, "status": "created"})

    client = make(handler)
    pid, job = run(client.create_from_file(OWNER, "Лавка", "research.md", "# Тест\n".encode()))
    req = seen["req"]
    check_headers(req)
    assert (req.method, req.url.path) == ("POST", "/projects/upload")
    assert req.headers["content-type"].startswith("multipart/form-data")
    body = req.content
    assert b'name="prompt"' in body and "Лавка".encode() in body
    assert b'filename="research.md"' in body and "# Тест".encode() in body
    assert (pid, job) == (PID, "j" * 12)


def test_list_and_get_project_and_job():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.path == "/projects":
            return httpx.Response(200, json=[{"id": PID, "name": "A"}])
        if req.url.path == f"/projects/{PID}":
            return httpx.Response(200, json={"id": PID, "status": "ready"})
        return httpx.Response(200, json={"id": "j" * 12, "status": "queued", "position": 2})

    client = make(handler)
    assert run(client.list_projects(OWNER)) == [{"id": PID, "name": "A"}]
    assert run(client.get_project(OWNER, PID))["status"] == "ready"
    job = run(client.get_job(OWNER, "j" * 12))
    assert job["position"] == 2
    assert [(c.method, c.url.path) for c in calls] == [("GET", "/projects"), ("GET", f"/projects/{PID}"), ("GET", f"/jobs/{'j' * 12}")]
    for c in calls:
        check_headers(c)


def test_events_pass_after_and_return_last():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["req"] = req
        return httpx.Response(200, json={"events": [{"n": 4, "type": "stage_started"}], "last": 4})

    evs, last = run(make(handler).events(OWNER, PID, after=3))
    check_headers(seen["req"])
    assert seen["req"].url.path == f"/projects/{PID}/events" and seen["req"].url.params["after"] == "3"
    assert evs == [{"n": 4, "type": "stage_started"}] and last == 4


def test_png_returns_bytes():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["req"] = req
        return httpx.Response(200, content=b"\x89PNG\r\n\x1a\nxyz", headers={"content-type": "image/png"})

    data = run(make(handler).png(OWNER, PID, "system_context"))
    check_headers(seen["req"])
    assert seen["req"].url.path == f"/projects/{PID}/diagrams/system_context/png"
    assert data.startswith(b"\x89PNG")


def test_refine_and_revert_return_job_id_and_never_wait():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(202, json={"job_id": "k" * 12, "kind": "refine_project"})

    client = make(handler)
    assert run(client.refine(OWNER, PID, "Замени RabbitMQ на Kafka")) == "k" * 12
    assert run(client.revert(OWNER, PID, 1)) == "k" * 12
    assert [(r.method, r.url.path) for r in seen] == [("POST", f"/projects/{PID}/refine"), ("POST", f"/projects/{PID}/entities/revert")]
    assert json.loads(seen[0].content) == {"instruction": "Замени RabbitMQ на Kafka"}
    assert json.loads(seen[1].content) == {"version": 1}
    for r in seen:
        check_headers(r)
        assert "wait" not in r.url.params and "callback_url" not in r.content.decode()


def test_history_is_entities_history():
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == f"/projects/{PID}/entities/history"
        check_headers(req)
        return httpx.Response(200, json=[{"version": 1, "instruction": None}])

    assert run(make(handler).history(OWNER, PID)) == [{"version": 1, "instruction": None}]


@pytest.mark.parametrize(
    "status, message",
    [
        (401, "Бот настроен неверно (токен API)"),
        (404, "Проект не найден"),
        (409, "Проект сейчас занят — дождитесь окончания текущей задачи"),
        (413, "Файл больше 1 МБ"),
        (429, "У вас уже 2 задачи в очереди — дождитесь их окончания"),
        (500, "Сервис недоступен, попробуйте позже"),
        (502, "Сервис недоступен, попробуйте позже"),
        (503, "Сервис недоступен, попробуйте позже"),
    ],
)
def test_error_table(status, message):
    client = make(lambda req: httpx.Response(status, json={"detail": "server text"}))
    with pytest.raises(ArchonError) as e:
        run(client.get_project(OWNER, PID))
    assert e.value.status == status and e.value.user_message == message and str(e.value) == message


def test_400_and_422_show_detail_from_response():
    client = make(lambda req: httpx.Response(400, json={"detail": "instruction is empty"}))
    with pytest.raises(ArchonError) as e:
        run(client.refine(OWNER, PID, "x"))
    assert e.value.user_message == "instruction is empty"

    validation = {"detail": [{"loc": ["body", "version"], "msg": "Input should be greater than or equal to 1"}]}
    client = make(lambda req: httpx.Response(422, json=validation))
    with pytest.raises(ArchonError) as e:
        run(client.revert(OWNER, PID, 0))
    assert e.value.status == 422 and "Input should be greater than or equal to 1" in e.value.user_message


def test_connection_error_is_service_unavailable():
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ArchonError) as e:
        run(make(handler).list_projects(OWNER))
    assert e.value.status == 0 and e.value.user_message == "Сервис недоступен, попробуйте позже"


def test_timeout_is_service_unavailable():
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=req)

    with pytest.raises(ArchonError) as e:
        run(make(handler).events(OWNER, PID, after=0))
    assert e.value.user_message == "Сервис недоступен, попробуйте позже"


def test_project_jobs_lists_jobs_of_the_project():
    def handler(req: httpx.Request) -> httpx.Response:
        assert (req.method, req.url.path) == ("GET", f"/projects/{PID}/jobs")
        check_headers(req)
        return httpx.Response(200, json=[{"id": "j" * 12, "kind": "refine_project", "status": "running", "position": 0}])

    jobs = run(make(handler).project_jobs(OWNER, PID))
    assert jobs[0]["position"] == 0 and jobs[0]["status"] == "running"
