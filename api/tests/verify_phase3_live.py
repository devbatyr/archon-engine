"""Live verification of project refine (phase 3 / 3b) against a real Ollama + renderer.

Run (from the repo root):
    docker compose --profile tools run --rm -e PYTHONPATH=/srv -v $PWD/api/tests:/srv/tests -v $PWD/data:/data \
        --entrypoint python eval /srv/tests/verify_phase3_live.py

For every instruction it checks ALL 5 diagrams (current versions) and the entities for traces of what the
instruction was supposed to remove (old names / tech / image), for what it was supposed to add, that technical
names are ASCII and that no diagram is left behind (the refine response lists it as unrendered, or its status is not ready). A step passes
only if every check passes; nothing defaults to "verified".
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

from app.config import Settings
from app.llm import OllamaClient
from app.models import DiagramType, Entities
from app.pipeline import Engine
from app.renderer_client import RendererClient
from app.storage import ProjectStore


class VerifyStore(ProjectStore):
    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(Path("/data")))


@dataclass
class Step:
    instruction: str
    gone: list[str] = field(default_factory=list)  # must appear nowhere: entities, any of the 5 diagrams
    present: list[str] = field(default_factory=list)  # must appear in entities
    present_in: dict[str, list[str]] = field(default_factory=dict)  # diagram -> must appear in that diagram


STEPS = [
    Step("Замени RabbitMQ на Kafka", gone=["rabbit"], present=["kafka"], present_in={"container_services": ["kafka"]}),
    Step("Переименуй Order Service в Сервис заказов", gone=["order service"],
         present=["Сервис заказов"], present_in={"container_services": ["Сервис заказов"]}),
    Step("Убери MinIO", gone=["minio"]),
    Step("Добавь уведомления в Telegram", present=["telegram"], present_in={"system_context": ["telegram"]}),
    Step("Добавь таблицу reviews с полями id, product_id, rating, text и связь с products",
         present=["reviews"], present_in={"data_model_erd": ["REVIEWS"]}),
    Step("Удали Redis и перенеси кэширование в память приложения", gone=["redis"]),
    Step("Измени сеть для базы данных на isolated-db-net", present=["isolated-db-net"],
         present_in={"deployment_runtime": ["isolated-db-net"]}),
    Step("Добавь сервис аналитики (Analytics Service), который читает события из брокера",
         present=["analytics|аналитик"], present_in={"container_services": ["analytics|аналитик"]}),
]


def technical_names(ent: Entities) -> list[str]:
    out = list(ent.deployment.networks) + list(ent.deployment.volumes)
    for c in ent.deployment.containers:
        out += [c.name, c.image, *c.networks, *(v.split(":", 1)[0] for v in c.volumes)]
    return out


def check_step(step: Step, store: ProjectStore, pid: str, result: dict) -> list[str]:
    proj = store.load(pid)
    ent = store.load_entities(pid)
    assert ent is not None
    problems: list[str] = []

    mmds = {}
    for dt in DiagramType:
        st = proj.diagrams[dt]
        if st.current_version is None:
            problems.append(f"{dt.value}: no version")
            continue
        mmds[dt.value] = store.read_mmd(pid, dt, st.current_version)
        if st.status.value != "ready":
            problems.append(f"{dt.value}: status={st.status.value} error={st.last_error}")
    for u in result.get("unrendered_diagrams", []):
        problems.append(f"unrendered: {u}")

    ent_text = ent.model_dump_json().lower()
    for term in step.gone:
        t = term.lower()
        if t in ent_text:
            problems.append(f"entities still mention '{term}'")
        for name, code in mmds.items():
            if t in code.lower():
                problems.append(f"{name} still mentions '{term}'")
    for term in step.present:  # "a|b": any alternative (the model may translate a name given in the instruction)
        if not any(t.lower() in ent_text for t in term.split("|")):
            problems.append(f"entities lack '{term}'")
    for name, terms in step.present_in.items():
        for term in terms:
            if not any(t.lower() in mmds.get(name, "").lower() for t in term.split("|")):
                problems.append(f"{name} lacks '{term}'")
    for n in technical_names(ent):
        if not n.isascii():
            problems.append(f"non-ASCII technical name '{n}'")
    return problems


async def main() -> int:
    verify_base = Path("/data/verify_p3_live")
    if verify_base.exists():
        shutil.rmtree(verify_base)
    verify_base.mkdir(parents=True)

    settings = Settings(
        data_dir=verify_base,
        renderer_url=os.getenv("RENDERER_URL", "http://renderer:8081"),
        ollama_url=os.getenv("OLLAMA_URL", "http://192.168.1.20:11434"),
        ollama_model=os.getenv("OLLAMA_MODEL", "gemma4:12b"),
        num_ctx=16384,
        max_repair_attempts=2,
    )
    llm, renderer = OllamaClient(settings), RendererClient(settings)
    store = VerifyStore(verify_base)
    engine = Engine(settings, store, llm, renderer)

    baseline_path = Path(os.getenv("BASELINE_FILE", "/srv/evals/results/baseline_v4.json"))
    baseline = json.loads(baseline_path.read_text())
    lavka_run = next(r for r in baseline["results"] if r["case"] == "lavka")["runs"][0]
    initial = Entities.model_validate(lavka_run["entities"])
    case_dir = Path("/srv/evals/cases/lavka")
    proj = await engine.create_project(
        (case_dir / "prompt.txt").read_text(encoding="utf-8"), (case_dir / "research.md").read_text(encoding="utf-8"), name="lavka"
    )
    pid = proj.id
    await store.mutate(pid, lambda p: setattr(p, "entities_extracted", True))
    store.save_entities_version(pid, initial, 1)
    print(f"=== initial diagrams for lavka (entities from {baseline_path}) ===")
    for dt in DiagramType:
        await engine._generate_one(pid, dt, initial, instruction="initial generation", entities_version=1)

    report = []
    calls_before = 0
    for idx, step in enumerate(STEPS, 1):
        print(f"\n=== {idx}. {step.instruction}")
        t0 = time.perf_counter()
        error = None
        try:
            res = await engine.refine_project(pid, step.instruction)
        except Exception as e:  # a failed refine is a failed step, not a crash of the whole run
            res, error = {}, f"{type(e).__name__}: {e}"
        duration = round(time.perf_counter() - t0, 1)
        problems = [error] if error else check_step(step, store, pid, res)
        calls_total = len([m for m in store.load(pid).metrics if m.stage == "refine_project"])
        step_calls, calls_before = calls_total - calls_before, calls_total  # metrics accumulate: count this step only
        entry = {
            "step": idx,
            "instruction": step.instruction,
            "ok": not problems,
            "problems": problems,
            "changed": res.get("changed"),
            "entities_version": res.get("entities_version"),
            "affected_diagrams": res.get("affected_diagrams"),
            "rendered_diagrams": res.get("rendered_diagrams"),
            "unrendered_diagrams": res.get("unrendered_diagrams"),
            "summary": res.get("summary"),
            "llm_calls": step_calls,
            "duration_s": duration,
        }
        report.append(entry)
        print(json.dumps(entry, ensure_ascii=False, indent=2))

    ok = sum(1 for e in report if e["ok"])
    out = {
        "model": settings.ollama_model,
        "baseline_file": str(baseline_path),
        "steps_ok": ok,
        "steps_total": len(report),
        "steps": report,
    }
    out_file = Path(os.getenv("VERIFY_OUT", "/srv/evals/results/phase3b_live_verification.json"))
    out_file.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{ok}/{len(report)} steps passed. Report: {out_file}")
    if ok == len(report):
        shutil.rmtree(verify_base, ignore_errors=True)
    else:
        print(f"Project kept for inspection: {verify_base}/projects/{pid}")
    await renderer.aclose()
    await llm.aclose()
    return 0 if ok == len(report) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
