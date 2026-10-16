"""Merge single-case eval result files into one results file.

Usage: python evals/merge_results.py OUT.json PART1.json PART2.json ...

Every case keeps its own `repeat` and runs; the top-level `repeat` becomes "mixed" and `averages` is dropped
(averaging cases with different repeat counts would be misleading). `parts` lists the source files.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

out, parts = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
docs = [json.loads(p.read_text(encoding="utf-8")) for p in parts]
merged = {
    "timestamp": max(d["timestamp"] for d in docs),
    "model": docs[0]["model"],
    "ollama_url": docs[0]["ollama_url"],
    "repeat": "mixed",
    "parts": [p.name for p in parts],
    "results": [r for d in docs for r in d["results"]],
}
out.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"{out}: {[(r['case'], r['repeat']) for r in merged['results']]}")
