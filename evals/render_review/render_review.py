"""Text-scale measurement for the 40 diagrams of the eight eval cases (phase 7.1).

Run in the tests container, from the repo root:
    docker compose up -d renderer && docker compose --profile tools run --rm --no-deps -T tests python /srv/evals/render_review/render_review.py [--compare now|7.2|7.3|7.4 --before /srv/evals/render_review/BEFORE.md]

Writes .mmd/.png/.svg to /data/test_tmp/review_render/<case>/ and the table to /data/test_tmp/review_render/sizes.md
(the evals mount is read-only; copy sizes.md to evals/render_review/AFTER_*.md on the host).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, "/srv")

from app import sanitize  # noqa: E402
from app.config import Settings  # noqa: E402
from app.models import DiagramType, Entities  # noqa: E402
from app.render import render_diagram  # noqa: E402
from app.renderer_client import RendererClient  # noqa: E402

OUT_REL = "test_tmp/review_render"
OUT = Path("/data") / OUT_REL
SOURCES = [
    ("/srv/evals/results/baseline_v7_long.json", None),  # long_document, long_logistics (latest code)
    ("/srv/evals/results/baseline_v6.json", {"hr_booking", "iot_streaming", "lavka", "media_streaming", "monolith_db", "saas_multitenant"}),
]
SHORT_TOLERANCE_PX, SCALE_TOLERANCE = 4, 0.03
STAGE_TOLERANCE = 0.05


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} is not a PNG")
    return struct.unpack(">II", data[16:24])


def view_box(svg_path: Path) -> tuple[int, int]:
    m = re.search(r'viewBox="([^"]+)"', svg_path.read_text(encoding="utf-8"))
    if not m:
        raise ValueError(f"no viewBox in {svg_path}")
    _, _, w, h = (float(x) for x in m.group(1).split())
    return int(w), int(h)


def load_entities() -> list[tuple[str, Entities]]:
    out: list[tuple[str, Entities]] = []
    for path, only in SOURCES:
        for r in json.loads(Path(path).read_text(encoding="utf-8"))["results"]:
            if only is None or r["case"] in only:
                out.append((r["case"], Entities.model_validate(r["runs"][0]["entities"])))
    return sorted(out, key=lambda x: x[0])


async def measure() -> list[dict]:
    client = RendererClient(Settings(renderer_url=os.getenv("RENDERER_URL", "http://renderer:8081")))
    rows: list[dict] = []
    try:
        for case, ent in load_entities():
            cdir = OUT / case
            cdir.mkdir(parents=True, exist_ok=True)
            for dt in DiagramType:
                row = {"case": case, "diagram": dt.value, "png": None, "vb": None, "scale": None, "error": None}
                try:
                    code = sanitize.clean(render_diagram(dt, ent), dt)
                    problem = sanitize.validate(code, dt)
                    if problem:
                        raise ValueError(f"validate: {problem}")
                    mmd = cdir / f"{dt.value}.mmd"
                    mmd.write_text(code, encoding="utf-8")
                    rel = f"{OUT_REL}/{case}/{dt.value}"
                    res_png = await client.render(f"{rel}.mmd", f"{rel}.png")
                    res_svg = await client.render(f"{rel}.mmd", f"{rel}.svg")
                    if not res_png.ok or not res_svg.ok:
                        raise RuntimeError(f"renderer: {res_png.error or res_svg.error}")
                    w, h = png_size(cdir / f"{dt.value}.png")
                    vb = view_box(cdir / f"{dt.value}.svg")
                    row.update(png=(w, h), vb=vb, scale=w / (2 * vb[0]))
                except Exception as e:  # one broken diagram must not hide the rest
                    row["error"] = f"{type(e).__name__}: {e}"
                rows.append(row)
    finally:
        await client.aclose()
    return rows


def table(rows: list[dict]) -> str:
    lines = ["| Кейс | Диаграмма | PNG, px | viewBox, px | Масштаб текста |", "|---|---|---|---|---|"]
    for r in rows:
        if r["error"]:
            lines.append(f"| {r['case']} | {r['diagram']} | ERROR: {r['error']} | | |")
            continue
        w, h = r["png"]
        flag = " ⚠" if r["scale"] < 0.5 else ""
        lines.append(f"| {r['case']} | {r['diagram']} | {w}×{h} | {r['vb'][0]}×{r['vb'][1]} | {r['scale']:.2f}{flag} |")
    ok = [r for r in rows if not r["error"]]
    below = sum(1 for r in ok if r["scale"] < 0.5)
    lines.append(f"\nВалидных схем: {len(ok)} из {len(rows)}; максимальный PNG: {max((r['png'][0] for r in ok), default=0)}×"
                 f"{max((r['png'][1] for r in ok), default=0)}")
    lines.append(f"ниже 0.5: {below} из {len(rows)}")
    return "\n".join(lines) + "\n"


def parse_before(path: Path) -> dict[tuple[str, str], dict]:
    """Rows of the BEFORE.md table: PNG now, scale now, and the expectation columns."""
    out: dict[tuple[str, str], dict] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or line.startswith("| Кейс") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 7:
            continue
        case, diagram, png, _, scale_now, exp72, exp_plus = cells
        w, h = map(int, re.match(r"(\d+)×(\d+)", png).groups())

        def num(s: str) -> float | None:
            m = re.match(r"(\d+\.\d+)", s)
            return float(m.group(1)) if m else None

        out[(case, diagram)] = {"png": (w, h), "now": num(scale_now), "7.2": num(exp72), "7.2+": num(exp_plus)}
    return out


def compare(rows: list[dict], before: dict, stage: str) -> list[str]:
    problems: list[str] = []
    checked = 0
    for r in rows:
        exp = before.get((r["case"], r["diagram"]))
        if exp is None or r["error"]:
            continue
        if stage == "now":
            checked += 1
            w, h = r["png"]
            ew, eh = exp["png"]
            if abs(w - ew) > SHORT_TOLERANCE_PX or abs(h - eh) > SHORT_TOLERANCE_PX:
                problems.append(f"{r['case']}/{r['diagram']}: PNG {w}×{h}, BEFORE {ew}×{eh}")
            if abs(r["scale"] - exp["now"]) > SCALE_TOLERANCE:
                problems.append(f"{r['case']}/{r['diagram']}: scale {r['scale']:.2f}, BEFORE {exp['now']:.2f}")
            continue
        # later stages: 7.2 applies to every diagram, 7.3 to container_services, 7.4 to data_flow_sequence
        target = {"7.2": exp["7.2"], "7.3": exp["7.2+"] if r["diagram"] == "container_services" else None,
                  "7.4": exp["7.2+"] if r["diagram"] == "data_flow_sequence" else None}[stage]
        if target is None:
            continue
        checked += 1
        if abs(r["scale"] - target) > STAGE_TOLERANCE:
            problems.append(f"{r['case']}/{r['diagram']}: scale {r['scale']:.2f}, expected {target:.2f}")
    problems.insert(0, f"checked {checked} diagrams for stage {stage}; mismatches: {len(problems)}")
    return problems


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--compare", choices=["now", "7.2", "7.3", "7.4"])
    ap.add_argument("--before", default="/srv/evals/render_review/BEFORE.md")
    args = ap.parse_args()
    rows = asyncio.run(measure())
    text = table(rows)
    print(text)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "sizes.md").write_text(text, encoding="utf-8")
    if args.compare:
        for line in compare(rows, parse_before(Path(args.before)), args.compare):
            print(line)


if __name__ == "__main__":
    main()
