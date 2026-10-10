from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .config import Settings
from .errors import LLMError

log = logging.getLogger("archon.llm")

# Hard requirements for every Ollama call (see project brief):
# no reasoning tokens (3-7s answers instead of minutes) and near-deterministic output.
THINK = False
TEMPERATURE = 0.1


@dataclass
class LLMResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    done_reason: str = "stop"
    duration_s: float = 0.0


class LLMClient(Protocol):
    async def generate(self, system: str, prompt: str, schema: dict[str, Any] | None = None) -> LLMResult: ...

    async def ping(self) -> tuple[bool, str]: ...


class OllamaClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self._client = client or httpx.AsyncClient(
            base_url=settings.ollama_url,
            timeout=httpx.Timeout(settings.ollama_timeout, connect=10.0),
        )
        self._sem = asyncio.Semaphore(settings.ollama_concurrency)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def generate(self, system: str, prompt: str, schema: dict[str, Any] | None = None) -> LLMResult:
        payload: dict[str, Any] = {
            "model": self.s.ollama_model,
            "system": system,
            "prompt": prompt,
            "stream": False,
            "think": THINK,
            "options": {
                "temperature": TEMPERATURE,
                "num_ctx": self.s.num_ctx,
                "num_predict": self.s.num_predict,
            },
        }
        if schema is not None:
            payload["format"] = schema

        t0 = time.perf_counter()
        async with self._sem:  # serialise: the GPU is shared with other workloads
            data = await self._post_with_retry(payload)
        duration_s = round(time.perf_counter() - t0, 3)

        text = data.get("response", "") or ""
        reason = data.get("done_reason", "") or ""
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)

        log.info(
            "Ollama generate: duration=%.2fs, prompt_tokens=%d, completion_tokens=%d, model=%s",
            duration_s, prompt_tokens, completion_tokens, self.s.ollama_model,
        )

        if reason == "length":
            raise LLMError(f"model output was cut off at num_predict={self.s.num_predict}")
        if not text.strip():
            raise LLMError("model returned an empty response")
        return LLMResult(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            done_reason=reason or "stop",
            duration_s=duration_s,
        )

    async def _post_with_retry(self, payload: dict[str, Any]) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(1, 4):
            try:
                r = await self._client.post("/api/generate", json=payload)
                if r.status_code >= 500:
                    raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
                if r.status_code >= 400:
                    raise LLMError(f"Ollama rejected the request: HTTP {r.status_code} {r.text[:300]}")
                return r.json()
            except httpx.TimeoutException as e:  # do not retry: would multiply a 5 minute wait
                raise LLMError(f"Ollama timed out after {self.s.ollama_timeout}s") from e
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.HTTPStatusError) as e:
                last = e
                log.warning("ollama attempt %d failed: %s", attempt, e)
                await asyncio.sleep(2 * attempt)
        raise LLMError(f"Ollama unavailable: {last}")

    async def ping(self) -> tuple[bool, str]:
        try:
            r = await self._client.get("/api/tags", timeout=5.0)
            r.raise_for_status()
            names = {m.get("name") for m in r.json().get("models", [])}
            if self.s.ollama_model not in names:
                return False, f"model {self.s.ollama_model} not found on server"
            return True, "ok"
        except Exception as e:
            return False, str(e)
