from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .config import Settings
from .errors import LLMError
from .models import CallMetric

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
    wait_s: float = 0.0
    load_s: float = 0.0
    prompt_eval_s: float = 0.0
    eval_s: float = 0.0


def _failed_metric(
    *,
    wait_s: float,
    duration_s: float,
    error: str,
    load_s: float = 0.0,
    prompt_eval_s: float = 0.0,
    eval_s: float = 0.0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    stage: str = "",
    diagram: str | None = None,
    attempt: int = 1,
) -> CallMetric:
    return CallMetric(
        stage=stage,
        diagram=diagram,
        attempt=attempt,
        duration_s=duration_s,
        wait_s=wait_s,
        load_s=load_s,
        prompt_eval_s=prompt_eval_s,
        eval_s=eval_s,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        ok=False,
        error=error,
    )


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

        t_start = time.perf_counter()
        wait_s = 0.0
        duration_s = 0.0
        t_inf_start: float | None = None
        try:
            async with self._sem:  # serialise: the GPU is shared with other workloads
                t_acquired = time.perf_counter()
                wait_s = round(t_acquired - t_start, 3)
                t_inf_start = time.perf_counter()
                data = await self._post_with_retry(payload)
                duration_s = round(time.perf_counter() - t_inf_start, 3)
        except Exception as e:
            if t_inf_start is None:
                wait_s = round(time.perf_counter() - t_start, 3)
                duration_s = 0.0
            else:
                duration_s = round(time.perf_counter() - t_inf_start, 3)
            metric = _failed_metric(wait_s=wait_s, duration_s=duration_s, error=str(e))
            if isinstance(e, LLMError):
                e.metric = metric
                raise
            raise LLMError(str(e), metric=metric) from e

        text = data.get("response", "") or ""
        reason = data.get("done_reason", "") or ""
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        load_duration_ns = int(data.get("load_duration") or 0)
        load_s = round(load_duration_ns / 1e9, 3)
        prompt_eval_duration_ns = int(data.get("prompt_eval_duration") or 0)
        prompt_eval_s = round(prompt_eval_duration_ns / 1e9, 3)
        eval_duration_ns = int(data.get("eval_duration") or 0)
        eval_s = round(eval_duration_ns / 1e9, 3)

        log.info(
            "Ollama generate: wait=%.2fs, duration=%.2fs, load=%.2fs, prompt_eval=%.2fs, eval=%.2fs, prompt_tokens=%d, completion_tokens=%d, model=%s",
            wait_s, duration_s, load_s, prompt_eval_s, eval_s, prompt_tokens, completion_tokens, self.s.ollama_model,
        )

        if reason == "length":
            err_msg = f"model output was cut off at num_predict={self.s.num_predict}"
            raise LLMError(
                err_msg,
                metric=_failed_metric(
                    wait_s=wait_s,
                    duration_s=duration_s,
                    load_s=load_s,
                    prompt_eval_s=prompt_eval_s,
                    eval_s=eval_s,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    error=err_msg,
                ),
            )
        if not text.strip():
            err_msg = "model returned an empty response"
            raise LLMError(
                err_msg,
                metric=_failed_metric(
                    wait_s=wait_s,
                    duration_s=duration_s,
                    load_s=load_s,
                    prompt_eval_s=prompt_eval_s,
                    eval_s=eval_s,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    error=err_msg,
                ),
            )
        return LLMResult(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            done_reason=reason or "stop",
            duration_s=duration_s,
            wait_s=wait_s,
            load_s=load_s,
            prompt_eval_s=prompt_eval_s,
            eval_s=eval_s,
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
