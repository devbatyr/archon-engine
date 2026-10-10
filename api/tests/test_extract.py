import asyncio
import pytest

from app.errors import ExtractionError
from app.extract import extract_entities
from app.llm import LLMResult
from app.models import Entities
from .conftest import SAMPLE_ENTITIES


class ScriptableLLM:
    def __init__(self, script: list[str] | None = None):
        self.script = script or []
        self.calls: list[dict] = []

    async def generate(self, system, prompt, schema=None):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if self.script:
            return LLMResult(self.script.pop(0))
        return LLMResult(SAMPLE_ENTITIES.model_dump_json())


def test_extract_entities_success(settings):
    llm = ScriptableLLM()
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Research doc with some content")
    )
    assert isinstance(entities, Entities)
    assert len(entities.components) == 1
    assert len(metrics) == 1
    assert metrics[0].stage == "extraction"
    assert metrics[0].attempt == 1
    assert len(warnings) == 0


def test_extract_entities_warns_on_clipped_research(settings):
    llm = ScriptableLLM()
    long_research = "A" * (settings.max_research_chars + 100)
    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", long_research)
    )
    assert isinstance(entities, Entities)
    assert any("shortened" in w for w in warnings)


def test_extract_entities_retries_on_invalid_json(settings):
    llm = ScriptableLLM(script=["NOT VALID JSON", SAMPLE_ENTITIES.model_dump_json()])

    entities, warnings, metrics = asyncio.run(
        extract_entities(llm, settings, "Create arch", "Short research")
    )
    assert isinstance(entities, Entities)
    assert len(metrics) == 2
    assert metrics[0].attempt == 1
    assert metrics[1].attempt == 2


def test_extract_entities_fails_after_two_attempts(settings):
    llm = ScriptableLLM(script=["INVALID 1", "INVALID 2"])

    with pytest.raises(ExtractionError) as exc_info:
        asyncio.run(extract_entities(llm, settings, "Create arch", "Short research"))

    assert len(exc_info.value.metrics) == 2


def test_clip_text():
    from app.extract import clip_text

    short_text = "Hello world"
    text, clipped = clip_text(short_text, 100)
    assert not clipped
    assert text == short_text

    long_text = "HEAD_" + "X" * 1000 + "_TAIL"
    text, clipped = clip_text(long_text, 100)
    assert clipped
    assert text.startswith("HEAD_")
    assert text.endswith("_TAIL")
    assert "[... middle of the document omitted ...]" in text



