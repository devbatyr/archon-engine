from __future__ import annotations

from typing import Any

import httpx

UNAVAILABLE = "Сервис недоступен, попробуйте позже"


class ArchonError(Exception):
    """A failed call to Archon. `status` is the HTTP status (0 for connection errors); `user_message` is shown in the chat."""

    def __init__(self, status: int, user_message: str) -> None:
        super().__init__(user_message)
        self.status = status
        self.user_message = user_message


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    if isinstance(d, str):
        return d
    if isinstance(d, list):  # FastAPI validation errors
        return "; ".join(str(x.get("msg", x)) for x in d if isinstance(x, dict)) or ""
    return ""


def user_message(r: httpx.Response) -> str:
    code = r.status_code
    if code == 401:
        return "Бот настроен неверно (токен API)"
    if code == 404:
        return "Проект не найден"
    if code == 409:
        return "Проект сейчас занят — дождитесь окончания текущей задачи"
    if code == 413:
        return "Файл больше 1 МБ"
    if code == 429:
        return "У вас уже 2 задачи в очереди — дождитесь их окончания"
    if code in (400, 422):
        return _detail(r) or "Некорректный запрос"
    if code >= 500:
        return UNAVAILABLE
    return _detail(r) or f"Ошибка запроса (HTTP {code})"


class ArchonClient:
    """Every Archon call the bot needs. Owner = `tg:<chat_id>`, sent as X-Archon-Owner with the API token.
    Never asks for ?wait=true and never uses callback_url: progress comes from polling the project events."""

    def __init__(self, base_url: str, api_token: str, http: httpx.AsyncClient | None = None) -> None:
        self.api_token = api_token
        self.http = http or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=httpx.Timeout(60.0, connect=5.0))

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _request(self, method: str, path: str, owner: str, **kw: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_token}", "X-Archon-Owner": owner}
        try:
            r = await self.http.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as e:  # refused, timeout, DNS: the service is not reachable
            raise ArchonError(0, UNAVAILABLE) from e
        if r.status_code >= 400:
            raise ArchonError(r.status_code, user_message(r))
        return r

    async def create_from_file(self, owner: str, prompt: str, filename: str, content: bytes) -> tuple[str, str]:
        r = await self._request(
            "POST", "/projects/upload", owner,
            data={"prompt": prompt},
            files={"research": (filename, content, "text/markdown")},
        )
        body = r.json()
        return body["id"], body["job_id"]

    async def list_projects(self, owner: str) -> list[dict[str, Any]]:
        return (await self._request("GET", "/projects", owner)).json()

    async def get_project(self, owner: str, pid: str) -> dict[str, Any]:
        return (await self._request("GET", f"/projects/{pid}", owner)).json()

    async def get_job(self, owner: str, job_id: str) -> dict[str, Any]:
        return (await self._request("GET", f"/jobs/{job_id}", owner)).json()

    async def events(self, owner: str, pid: str, after: int) -> tuple[list[dict[str, Any]], int]:
        body = (await self._request("GET", f"/projects/{pid}/events", owner, params={"after": after})).json()
        return body["events"], body["last"]

    async def png(self, owner: str, pid: str, dtype: str) -> bytes:
        return (await self._request("GET", f"/projects/{pid}/diagrams/{dtype}/png", owner)).content

    async def refine(self, owner: str, pid: str, instruction: str) -> str:
        r = await self._request("POST", f"/projects/{pid}/refine", owner, json={"instruction": instruction})
        return r.json()["job_id"]

    async def revert(self, owner: str, pid: str, version: int) -> str:
        r = await self._request("POST", f"/projects/{pid}/entities/revert", owner, json={"version": version})
        return r.json()["job_id"]

    async def project_jobs(self, owner: str, pid: str) -> list[dict[str, Any]]:
        return (await self._request("GET", f"/projects/{pid}/jobs", owner)).json()

    async def history(self, owner: str, pid: str) -> list[dict[str, Any]]:
        return (await self._request("GET", f"/projects/{pid}/entities/history", owner)).json()
