from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx

from .config import Settings
from .errors import RendererError


@dataclass
class RenderResult:
    ok: bool
    error: str = ""


class Renderer(Protocol):
    async def render(self, input_rel: str, output_rel: str) -> RenderResult: ...

    async def ping(self) -> tuple[bool, str]: ...


class RendererClient:
    """Talks to the mermaid-cli sidecar. Files are exchanged via the shared data volume."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self._client = client or httpx.AsyncClient(
            base_url=settings.renderer_url, timeout=httpx.Timeout(settings.renderer_timeout, connect=5.0)
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def render(self, input_rel: str, output_rel: str) -> RenderResult:
        try:
            r = await self._client.post("/render", json={"input": input_rel, "output": output_rel})
        except httpx.HTTPError as e:
            raise RendererError(f"renderer unreachable: {e!r}") from e
        if r.status_code == 200:
            return RenderResult(ok=True)
        if r.status_code == 422:  # mermaid parse/render error: the diagram is at fault
            return RenderResult(ok=False, error=r.json().get("error", "render failed"))
        raise RendererError(f"renderer error HTTP {r.status_code}: {r.text[:300]}")

    async def ping(self) -> tuple[bool, str]:
        try:
            r = await self._client.get("/health", timeout=5.0)
            return r.status_code == 200, "ok" if r.status_code == 200 else f"HTTP {r.status_code}"
        except Exception as e:
            return False, str(e)
