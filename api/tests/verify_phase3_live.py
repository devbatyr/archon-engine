from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("verify_live")

from app.config import Settings
from app.llm import OllamaClient
from app.models import DiagramType, Entities, Project, ProjectStatus
from app.pipeline import Engine
from app.renderer_client import RendererClient
from app.storage import ProjectStore


class VerifyStore(ProjectStore):
    def __init__(self, verify_dir: Path):
        super().__init__(verify_dir)
        self.shared_data = Path("/data")

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.shared_data))


async def run_live_verification():
    verify_base = Path("/data/verify_p3_live")
    if verify_base.exists():
        shutil.rmtree(verify_base)
    verify_base.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        data_dir=verify_base,
        renderer_url=os.getenv("RENDERER_URL", "http://renderer:8081"),
        ollama_url=os.getenv("OLLAMA_URL", "http://192.168.1.20:11434"),
        ollama_model="gemma4:12b",
        num_ctx=16384,
        max_repair_attempts=2,
    )

    llm = OllamaClient(settings)
    renderer = RendererClient(settings)
    store = VerifyStore(verify_base)
    engine = Engine(settings, store, llm, renderer)

    pid = "a1b2c3d4e5f6"

    # 1. Load lavka baseline entities and research text
    baseline_path = Path("/srv/evals/results/baseline_v3.json")
    with baseline_path.open() as f:
        baseline_data = json.load(f)
    lavka_run = next(r for r in baseline_data["results"] if r["case"] == "lavka")["runs"][0]
    initial_entities = Entities.model_validate(lavka_run["entities"])

    research_path = Path("/srv/evals/cases/lavka/research.md")
    research_text = research_path.read_text(encoding="utf-8")
    prompt_path = Path("/srv/evals/cases/lavka/prompt.txt")
    prompt_text = prompt_path.read_text(encoding="utf-8")

    # 2. Initialize project in store
    proj = await engine.create_project(prompt_text, research_text, name="lavka")
    pid = proj.id
    await store.mutate(pid, lambda p: setattr(p, "entities_extracted", True))
    store.save_entities_version(pid, initial_entities, 1)

    print("=== Initializing base diagrams for lavka ===")
    for dt in DiagramType:
        await engine._generate_one(
            pid, dt, initial_entities, instruction="initial generation", entities_version=1
        )
        print(f"Generated {dt.value} v1")

    # 3. Define the 5 Russian change instructions
    instructions = [
        "Замени RabbitMQ на Kafka",
        "Добавь сервис аналитики (Analytics Service), который читает события из брокера",
        "Добавь таблицу promo_codes с полями id, code, discount_percent и связь с orders",
        "Удали Redis и перенеси кэширование в память приложения",
        "Измени сеть для базы данных на isolated-db-net",
    ]

    results = []

    for idx, inst in enumerate(instructions, 1):
        print(f"\n==================================================")
        print(f"Instruction {idx}: {inst}")
        print(f"==================================================")

        t0 = time.perf_counter()
        ref_res = await engine.refine_project(pid, inst)
        duration_s = round(time.perf_counter() - t0, 2)

        cur_proj = store.load(pid)
        cur_ent = store.load_entities(pid)
        assert cur_ent is not None

        # Check call metric for this step to see attempt count
        ref_metrics = [m for m in cur_proj.metrics if m.stage == "refine_project"]
        attempts = 1
        if ref_metrics:
            last_m = ref_metrics[-1]
            attempts = last_m.attempt

        first_attempt_success = (attempts == 1)
        repair_attempts = attempts - 1

        affected = [d if isinstance(d, str) else d.value for d in ref_res.get("affected_diagrams", [])]
        rendered = ref_res.get("rendered_diagrams", [])

        # Consistency verification
        consistency_notes = []
        is_consistent = True

        if idx == 1:
            comp_names = [c.name for c in cur_ent.components]
            has_kafka = any("Kafka" in c for c in comp_names)
            has_rabbit = any("RabbitMQ" in c for c in comp_names)
            cs_mmd = store.read_mmd(pid, DiagramType.container_services, cur_proj.diagrams[DiagramType.container_services].current_version)
            if has_kafka and not has_rabbit and "Kafka" in cs_mmd and "RabbitMQ" not in cs_mmd:
                consistency_notes.append("RabbitMQ successfully replaced by Kafka in entities & diagrams")
            else:
                consistency_notes.append(f"Kafka/Rabbit check: has_kafka={has_kafka}, has_rabbit={has_rabbit}")
                if not (has_kafka and not has_rabbit):
                    is_consistent = False

        elif idx == 2:
            comp_names = [c.name for c in cur_ent.components]
            has_analytics = any("Analytics" in c for c in comp_names)
            cs_mmd = store.read_mmd(pid, DiagramType.container_services, cur_proj.diagrams[DiagramType.container_services].current_version)
            if has_analytics and "Analytics" in cs_mmd:
                consistency_notes.append("Analytics Service successfully added to entities & container diagram")
            else:
                consistency_notes.append(f"Analytics Service check: has_analytics={has_analytics}")
                is_consistent = False

        elif idx == 3:
            table_names = [t.name.lower() for t in cur_ent.data_entities]
            has_promo = any("promo_codes" in t for t in table_names)
            erd_mmd = store.read_mmd(pid, DiagramType.data_model_erd, cur_proj.diagrams[DiagramType.data_model_erd].current_version)
            if has_promo and "PROMO_CODES" in erd_mmd:
                consistency_notes.append("promo_codes table present in entities & ERD")
            else:
                consistency_notes.append(f"promo_codes check: has_promo={has_promo}")
                is_consistent = False

        elif idx == 4:
            comp_names = [c.name.lower() for c in cur_ent.components]
            has_redis = any("redis" in c for c in comp_names)
            cs_mmd = store.read_mmd(pid, DiagramType.container_services, cur_proj.diagrams[DiagramType.container_services].current_version)
            if not has_redis and "Redis" not in cs_mmd:
                consistency_notes.append("Redis successfully removed from entities & container diagram")
            else:
                consistency_notes.append(f"Redis check: has_redis={has_redis}")
                is_consistent = False

        elif idx == 5:
            all_nets = set(cur_ent.deployment.networks)
            for cnt in cur_ent.deployment.containers:
                all_nets.update(cnt.networks)
            has_iso = any("isolated-db-net" in n for n in all_nets)
            dep_mmd = store.read_mmd(pid, DiagramType.deployment_runtime, cur_proj.diagrams[DiagramType.deployment_runtime].current_version)
            if has_iso and "isolated-db-net" in dep_mmd:
                consistency_notes.append("isolated-db-net present in deployment entities & diagram")
            else:
                consistency_notes.append(f"isolated-db-net check: has_iso={has_iso}")
                is_consistent = False

        all_ready = all(st.status.value == "ready" for st in cur_proj.diagrams.values())

        step_res = {
            "step": idx,
            "instruction": inst,
            "first_attempt_success": first_attempt_success,
            "repair_attempts": repair_attempts,
            "affected_diagrams": affected,
            "rendered_diagrams": rendered,
            "all_diagrams_ready": all_ready,
            "consistency_verified": is_consistent,
            "consistency_notes": "; ".join(consistency_notes),
            "duration_s": duration_s,
            "summary_of_changes": ref_res.get("summary_of_changes", ""),
        }
        results.append(step_res)
        print(f"Result: {json.dumps(step_res, ensure_ascii=False, indent=2)}")

    # Cleanup verify_base
    try:
        shutil.rmtree(verify_base)
        print("\nCleaned up /data/verify_p3_live")
    except Exception as e:
        print(f"Cleanup error: {e}")

    # Save output report to /data/phase3_live_verification.json
    out_file = Path("/data/phase3_live_verification.json")
    out_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved live verification report to {out_file}")

    await renderer.aclose()


if __name__ == "__main__":
    asyncio.run(run_live_verification())
