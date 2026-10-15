"""Print before -> after pairs of localize_labels for one eval case (eyeball check of translation quality).

Run: docker compose --profile tools run --rm -e PYTHONPATH=/srv -v $PWD/api/tests:/srv/tests --entrypoint python eval /srv/tests/sample_translations.py [case]
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

from app import extract
from app.config import Settings
from app.llm import OllamaClient

pairs: list[dict] = []
_real = extract.localize_labels


async def spy(llm, settings, entities, metrics, warnings, rounds=2):
    items = [(r, "description") for r in entities.relations] + [(s, "message") for sc in entities.scenarios for s in sc.steps]
    before = [(o, f, getattr(o, f)) for o, f in items]
    await _real(llm, settings, entities, metrics, warnings, rounds)
    pairs.extend({"before": b, "after": getattr(o, f)} for o, f, b in before if b != getattr(o, f))


async def main(case: str) -> None:
    extract.localize_labels = spy
    s = Settings(ollama_url="http://192.168.1.20:11434", ollama_model="gemma4:12b", num_ctx=16384)
    llm = OllamaClient(s)
    d = Path("/srv/evals/cases") / case
    await extract.extract_entities(llm, s, (d / "prompt.txt").read_text(encoding="utf-8"), (d / "research.md").read_text(encoding="utf-8"))
    await llm.aclose()
    sample = random.Random(1).sample(pairs, min(10, len(pairs)))
    out = Path(f"/srv/evals/results/phase3b_review_translations_{case}.json")
    out.write_text(json.dumps({"case": case, "translated_total": len(pairs), "sample": sample}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(pairs)} translated, sample of {len(sample)} saved to {out}")


asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "lavka"))
