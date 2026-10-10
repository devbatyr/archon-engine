from __future__ import annotations

import logging
from typing import Any

from .config import Settings
from .errors import ExtractionError, LLMError
from .llm import LLMClient
from .models import CallMetric, Entities
from . import prompts, sanitize

log = logging.getLogger("archon.extract")


def clip_text(text: str, limit: int) -> tuple[str, bool]:
    """Keep head and tail of an over-long document (intro and conclusions matter most)."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.65)
    tail = limit - head
    return text[:head] + "\n\n[... middle of the document omitted ...]\n\n" + text[-tail:], True



async def extract_entities(
    llm: LLMClient,
    settings: Settings,
    prompt: str,
    research: str,
) -> tuple[Entities, list[str], list[CallMetric]]:
    """Extract architectural entities from user prompt and research document.

    Returns (entities, warnings, metrics).
    Raises ExtractionError on failure, preserving any collected metrics and warnings.
    """
    warnings: list[str] = []
    metrics: list[CallMetric] = []

    text, clipped = clip_text(research, settings.max_research_chars)
    if clipped:
        warnings.append(f"research.md was shortened to {settings.max_research_chars} chars to fit the context window")

    system, user = prompts.extraction_prompts(prompt, text)
    schema = Entities.model_json_schema()
    last_err = ""

    for attempt in range(2):
        u = user if attempt == 0 else f"{user}\n\nYour previous output was invalid: {last_err}\nReturn valid JSON only."
        try:
            res = await llm.generate(system, u, schema=schema)
        except LLMError as e:
            if getattr(e, "metric", None):
                metric = e.metric
                metric.stage = "extraction"
                metric.attempt = attempt + 1
                metrics.append(metric)
            raise ExtractionError(f"LLM generation failed during extraction: {e}", metrics=metrics, warnings=warnings) from e

        duration_s = getattr(res, "duration_s", 0.0)
        metric = CallMetric(
            stage="extraction",
            diagram=None,
            attempt=attempt + 1,
            duration_s=duration_s,
            wait_s=getattr(res, "wait_s", 0.0),
            load_s=getattr(res, "load_s", 0.0),
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            ok=True,
            error=None,
        )
        metrics.append(metric)

        if res.prompt_tokens and res.prompt_tokens >= settings.num_ctx - 64:
            warn = f"prompt reached the context limit (num_ctx={settings.num_ctx}); Ollama may have truncated it"
            if warn not in warnings:
                warnings.append(warn)

        try:
            entities = Entities.model_validate_json(sanitize.extract_json(res.text))
            return entities, warnings, metrics
        except Exception as e:
            last_err = str(e)[:500]
            log.warning("Extraction attempt %d failed to parse entities: %s", attempt + 1, e)

    raise ExtractionError(f"could not extract entities: {last_err}", metrics=metrics, warnings=warnings)
