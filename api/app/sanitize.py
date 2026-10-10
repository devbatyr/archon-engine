from __future__ import annotations

import re

from .models import DiagramType

THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
FENCE_RE = re.compile(r"```(?:mermaid)?[ \t]*\n(.*?)```", re.S | re.I)
HEADER_RE = re.compile(r"(?m)^[ \t]*(flowchart|graph|sequenceDiagram|erDiagram)\b")
FLOW_HEAD_RE = re.compile(r"^[ \t]*(?:flowchart|graph)\b[ \t]*(?:TB|TD|BT|LR|RL)?", re.I)
# ID[label (with parens)] -> ID["label (with parens)"]; leaves shapes like [(db)], [/x/], ["q"] alone
UNQUOTED_LABEL_RE = re.compile(r'(\b\w+)\[(?![\("\[/\\{>])([^\]\n"]*[()][^\]\n"]*)\]')
ACTIVATION_RE = re.compile(r"(?m)^[ \t]*(?:de)?activate\b.*\n?")

FLOW_DIRECTION = {
    DiagramType.system_context: "LR",
    DiagramType.container_services: "TB",
    DiagramType.deployment_runtime: "TB",
}
REQUIRES_SUBGRAPH = {DiagramType.container_services, DiagramType.deployment_runtime}


def clip_text(text: str, limit: int) -> tuple[str, bool]:
    """Keep head and tail of an over-long document (intro and conclusions matter most)."""
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.65)
    tail = limit - head
    return text[:head] + "\n\n[... middle of the document omitted ...]\n\n" + text[-tail:], True


def extract_json(raw: str) -> str:
    text = THINK_RE.sub("", raw)
    m = re.search(r"```(?:json)?[ \t]*\n(.*?)```", text, re.S | re.I)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if start != -1 and end > start else text


def clean(raw: str, dtype: DiagramType) -> str:
    """Strip LLM noise and apply deterministic fixes for known Mermaid pitfalls."""
    text = THINK_RE.sub("", raw)
    m = FENCE_RE.search(text)
    text = m.group(1) if m else text.replace("```mermaid", "").replace("```", "")
    m = HEADER_RE.search(text)
    if m:
        text = text[m.start() :]
    text = text.strip("\n").rstrip()

    if dtype in FLOW_DIRECTION:
        text = FLOW_HEAD_RE.sub(f"flowchart {FLOW_DIRECTION[dtype]}", text, count=1)
        text = UNQUOTED_LABEL_RE.sub(r'\1["\2"]', text)
    elif dtype is DiagramType.data_flow_sequence:
        # unbalanced activate/deactivate is the most common sequence-diagram parse failure
        text = ACTIVATION_RE.sub("", text)
    return text.strip("\n") + "\n"


def validate(code: str, dtype: DiagramType) -> str | None:
    """Cheap structural checks before spending a render. Returns an error message or None."""
    first = next((ln.strip() for ln in code.splitlines() if ln.strip()), "")
    if dtype in FLOW_DIRECTION:
        if not first.startswith("flowchart"):
            return "the first line must be 'flowchart " + FLOW_DIRECTION[dtype] + "'"
        if dtype in REQUIRES_SUBGRAPH and "subgraph" not in code:
            return "the diagram must group nodes with 'subgraph ... end' blocks"
    elif dtype is DiagramType.data_flow_sequence and not first.startswith("sequenceDiagram"):
        return "the first line must be 'sequenceDiagram'"
    elif dtype is DiagramType.data_model_erd and not first.startswith("erDiagram"):
        return "the first line must be 'erDiagram'"
    if len([ln for ln in code.splitlines() if ln.strip()]) < 3:
        return "the diagram is empty or too short"
    return None
