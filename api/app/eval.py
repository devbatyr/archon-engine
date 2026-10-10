from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .extract import extract_entities
from .llm import LLMResult, OllamaClient
from .models import CallMetric, Entities

log = logging.getLogger("archon.eval")


def load_env_if_needed() -> None:
    if "OLLAMA_URL" in os.environ and "OLLAMA_MODEL" in os.environ:
        return
    candidates = [
        Path(".env"),
        Path(__file__).resolve().parents[2] / ".env",
        Path(__file__).resolve().parents[1] / ".env",
    ]
    for p in candidates:
        if p.is_file():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    os.environ.setdefault(k, v)
            break


def find_evals_dir() -> Path:
    candidates = [
        Path("evals"),
        Path("/srv/evals"),
        Path(__file__).resolve().parents[2] / "evals",
        Path(__file__).resolve().parents[1] / "evals",
    ]
    for c in candidates:
        if (c / "cases").is_dir():
            return c.resolve()
    return Path("evals").resolve()


def normalize(s: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]", "", s.lower())


def match_name(extracted_name: str, expected_item: dict[str, Any]) -> bool:
    norm_ext = normalize(extracted_name)
    if not norm_ext:
        return False
    if norm_ext == normalize(expected_item.get("name", "")):
        return True
    for alias in expected_item.get("aliases", []):
        if norm_ext == normalize(alias):
            return True
    return False


def get_all_aliases(name: str, expected_dict: dict[str, Any]) -> list[str]:
    norm = normalize(name)
    for group in ("actors", "external_systems", "components", "data_entities", "containers"):
        for item in expected_dict.get(group, []):
            item_name = item.get("name", "")
            aliases = item.get("aliases", [])
            if norm == normalize(item_name) or any(norm == normalize(a) for a in aliases):
                return [item_name] + aliases
    return [name]


def name_matches_expected_endpoint(extracted_endpoint: str, expected_endpoint: str, expected_dict: dict[str, Any]) -> bool:
    norm_ext = normalize(extracted_endpoint)
    norm_exp = normalize(expected_endpoint)
    if norm_ext == norm_exp:
        return True
    aliases = get_all_aliases(expected_endpoint, expected_dict)
    return any(norm_ext == normalize(a) for a in aliases)


def calc_score(matched: int, total_expected: int, total_extracted: int) -> dict[str, Any]:
    recall = (matched / total_expected) if total_expected > 0 else 1.0
    precision = (matched / total_extracted) if total_extracted > 0 else (1.0 if total_expected == 0 else 0.0)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {
        "expected": total_expected,
        "extracted": total_extracted,
        "matched": matched,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def evaluate_case(entities: Entities, expected: dict[str, Any]) -> dict[str, Any]:
    scores: dict[str, Any] = {}

    # 1. Actors
    exp_actors = expected.get("actors", [])
    ext_actors = entities.actors
    matched_actors = sum(1 for exp in exp_actors if any(match_name(act.name, exp) for act in ext_actors))
    scores["actors"] = calc_score(matched_actors, len(exp_actors), len(ext_actors))

    # 2. External Systems
    exp_ext = expected.get("external_systems", [])
    ext_ext = entities.external_systems
    matched_ext = sum(1 for exp in exp_ext if any(match_name(x.name, exp) for x in ext_ext))
    scores["external_systems"] = calc_score(matched_ext, len(exp_ext), len(ext_ext))

    # 3. Components (name match) & Components Kind
    exp_comps = expected.get("components", [])
    ext_comps = entities.components
    matched_comp_names = sum(1 for exp in exp_comps if any(match_name(c.name, exp) for c in ext_comps))
    matched_comp_kinds = 0
    for exp in exp_comps:
        for c in ext_comps:
            if match_name(c.name, exp):
                if exp.get("kind") and c.kind == exp.get("kind"):
                    matched_comp_kinds += 1
                break
    scores["components"] = calc_score(matched_comp_names, len(exp_comps), len(ext_comps))
    scores["components_kind"] = calc_score(matched_comp_kinds, len(exp_comps), len(ext_comps))

    # 4. Relations (source -> target)
    exp_rels = expected.get("relations", [])
    ext_rels = entities.relations
    matched_rels = 0
    for r_exp in exp_rels:
        for r_ext in ext_rels:
            if name_matches_expected_endpoint(r_ext.source, r_exp["source"], expected) and \
               name_matches_expected_endpoint(r_ext.target, r_exp["target"], expected):
                matched_rels += 1
                break
    scores["relations"] = calc_score(matched_rels, len(exp_rels), len(ext_rels))

    # 5. Data Entities (tables)
    exp_tables = expected.get("data_entities", [])
    ext_tables = entities.data_entities
    matched_tables = sum(1 for exp in exp_tables if any(match_name(t.name, exp) for t in ext_tables))
    scores["data_entities"] = calc_score(matched_tables, len(exp_tables), len(ext_tables))

    # 6. Data Relations (FK relations)
    exp_data_rels = expected.get("data_relations", [])
    ext_data_rels = entities.data_relations
    matched_data_rels = 0
    for dr_exp in exp_data_rels:
        for dr_ext in ext_data_rels:
            if name_matches_expected_endpoint(dr_ext.source, dr_exp["source"], expected) and \
               name_matches_expected_endpoint(dr_ext.target, dr_exp["target"], expected):
                matched_data_rels += 1
                break
    scores["data_relations"] = calc_score(matched_data_rels, len(exp_data_rels), len(ext_data_rels))

    # 7. Containers / Networks
    exp_containers = expected.get("containers", [])
    ext_containers = entities.deployment.containers
    matched_containers = 0
    for exp_c in exp_containers:
        for c in ext_containers:
            if match_name(c.name, exp_c):
                exp_nets = set(exp_c.get("networks", []))
                if not exp_nets or exp_nets.intersection(set(c.networks)):
                    matched_containers += 1
                    break
    scores["containers"] = calc_score(matched_containers, len(exp_containers), len(ext_containers))

    return scores


async def run_extraction_for_case(
    llm: OllamaClient, settings: Settings, case_dir: Path
) -> dict[str, Any]:
    research_text = (case_dir / "research.md").read_text(encoding="utf-8")
    prompt_text = (case_dir / "prompt.txt").read_text(encoding="utf-8").strip()
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))

    t0 = time.perf_counter()
    parse_error: str | None = None
    entities = Entities()
    metrics: list[CallMetric] = []
    clipped = len(research_text) > settings.max_research_chars

    try:
        entities, warnings, metrics = await extract_entities(llm, settings, prompt_text, research_text)
    except Exception as e:
        parse_error = str(e)
        metrics = getattr(e, "metrics", []) or []
        log.warning("Case %s extraction failed: %s", case_dir.name, e)

    duration_s = sum(m.duration_s for m in metrics) if metrics else round(time.perf_counter() - t0, 2)
    prompt_tokens = sum(m.prompt_tokens for m in metrics)
    completion_tokens = sum(m.completion_tokens for m in metrics)

    scores = evaluate_case(entities, expected) if not parse_error else {
        cat: calc_score(0, len(expected.get(cat, [])), 0)
        for cat in ("actors", "external_systems", "components", "components_kind", "relations", "data_entities", "data_relations", "containers")
    }

    return {
        "case": case_dir.name,
        "duration_s": round(duration_s, 2),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "clipped": clipped,
        "parse_error": parse_error,
        "scores": scores,
        "entities": entities.model_dump(mode="json"),
    }


def print_table(results: list[dict[str, Any]]) -> None:
    cats = ["actors", "external_systems", "components", "components_kind", "relations", "data_entities", "data_relations", "containers"]
    header = f"{'Case':<16} | {'Time':<6} | {'P-Tok':<5} | {'C-Tok':<5} | " + " | ".join(f"{c[:8]:^8}" for c in cats)
    print("=" * len(header))
    print(header)
    print("=" * len(header))

    for r in results:
        line = f"{r['case']:<16} | {r['duration_s']:<5.1f}s | {r['prompt_tokens']:<5} | {r['completion_tokens']:<5} | "
        cell_strs = []
        for c in cats:
            sc = r["scores"].get(c, {})
            p, rec = sc.get("precision", 0.0), sc.get("recall", 0.0)
            cell_strs.append(f"{rec:.2f}/{p:.2f}")
        line += " | ".join(f"{s:^8}" for s in cell_strs)
        print(line)

    print("=" * len(header))
    print("Values format: Recall / Precision")
    print("=" * len(header))


async def run_eval(case_filter: str | None = None, output_path: str | None = None) -> dict[str, Any]:
    load_env_if_needed()
    settings = Settings.from_env()
    evals_dir = find_evals_dir()
    cases_dir = evals_dir / "cases"

    if not cases_dir.is_dir():
        print(f"Error: evals/cases directory not found at {cases_dir}", file=sys.stderr)
        sys.exit(1)

    case_dirs = sorted([d for d in cases_dir.iterdir() if d.is_dir()])
    if case_filter:
        case_dirs = [d for d in case_dirs if d.name == case_filter]
        if not case_dirs:
            print(f"Error: case '{case_filter}' not found in {cases_dir}", file=sys.stderr)
            sys.exit(1)

    llm = OllamaClient(settings)
    ok, msg = await llm.ping()
    if not ok:
        print(f"ERROR: Ollama is unreachable at {settings.ollama_url} ({msg})", file=sys.stderr)
        print("Make sure Ollama is running and OLLAMA_URL is set correctly in .env", file=sys.stderr)
        sys.exit(2)

    print(f"Running extraction eval on {settings.ollama_model} ({settings.ollama_url})...")
    print(f"Cases to evaluate: {[d.name for d in case_dirs]}")

    results = []
    try:
        for cd in case_dirs:
            print(f"\n--- Evaluating case: {cd.name} ---")
            t_case_start = time.perf_counter()
            try:
                res = await run_extraction_for_case(llm, settings, cd)
                results.append(res)
                print(f"Done {cd.name} in {res['duration_s']}s (tokens: in={res['prompt_tokens']}, out={res['completion_tokens']})")
            except Exception as e:
                dur = round(time.perf_counter() - t_case_start, 2)
                print(f"Error evaluating case {cd.name} after {dur}s: {e}")
                expected = json.loads((cd / "expected.json").read_text(encoding="utf-8"))
                cats = ("actors", "external_systems", "components", "components_kind", "relations", "data_entities", "data_relations", "containers")
                res = {
                    "case": cd.name,
                    "duration_s": dur,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "clipped": False,
                    "parse_error": str(e),
                    "scores": {c: calc_score(0, len(expected.get(c, [])), 0) for c in cats},
                    "entities": {},
                }
                results.append(res)
    finally:
        await llm.aclose()

    print("\n")
    print_table(results)

    # Calculate summary / macro averages
    cats = ["actors", "external_systems", "components", "components_kind", "relations", "data_entities", "data_relations", "containers"]
    averages: dict[str, Any] = {}
    for c in cats:
        all_rec = [r["scores"][c]["recall"] for r in results]
        all_prec = [r["scores"][c]["precision"] for r in results]
        all_f1 = [r["scores"][c]["f1"] for r in results]
        averages[c] = {
            "avg_recall": round(sum(all_rec) / len(all_rec), 4) if all_rec else 0.0,
            "avg_precision": round(sum(all_prec) / len(all_prec), 4) if all_prec else 0.0,
            "avg_f1": round(sum(all_f1) / len(all_f1), 4) if all_f1 else 0.0,
        }

    now_iso = datetime.now(timezone.utc).isoformat()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_obj = {
        "timestamp": now_iso,
        "model": settings.ollama_model,
        "ollama_url": settings.ollama_url,
        "averages": averages,
        "results": results,
    }

    results_dir = evals_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    out_file = Path(output_path) if output_path else (results_dir / f"{ts}.json")
    out_file.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nResults saved to: {out_file}")

    return out_obj


def main() -> None:
    ap = argparse.ArgumentParser(prog="archon-eval", description="Archon Extraction Evaluation")
    ap.add_argument("--case", help="Specific case to evaluate (e.g. lavka)")
    ap.add_argument("--output", help="Path to write json results to")
    args = ap.parse_args()

    asyncio.run(run_eval(case_filter=args.case, output_path=args.output))


if __name__ == "__main__":
    main()
