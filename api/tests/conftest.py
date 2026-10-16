from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.llm import LLMResult
from app.main import create_app
from app.models import Entities
from app.renderer_client import RenderResult

PNG = b"\x89PNG\r\n\x1a\n" + b"fake"

GOOD = {
    "flowchart LR": 'flowchart LR\n  U["User"] -->|"HTTPS"| S["System"]\n  S -->|"REST"| P["Stripe"]\n',
    "flowchart TB": 'flowchart TB\n  subgraph A["Layer"]\n    X["Gateway"]\n  end\n  X -->|"HTTP"| Y["Service"]\n',
    "sequenceDiagram": "sequenceDiagram\n  participant A\n  participant B\n  A->>B: hello\n  B-->>A: ok\n",
    "erDiagram": "erDiagram\n  USERS {\n    uuid id PK\n  }\n  ORDERS {\n    uuid id PK\n  }\n  USERS ||--o{ ORDERS : \"places\"\n",
}

SAMPLE_ENTITIES = Entities.model_validate(
    {
        "system_name": "Shop",
        "actors": [{"name": "Customer"}],
        "components": [{"name": "API Gateway", "kind": "gateway"}],
        "data_entities": [{"name": "USERS", "fields": [{"name": "id", "type": "uuid", "key": "PK"}]}],
    }
)


STAGE_MOCKS = {
    "system_name": json.dumps({
        "system_name": "Shop",
        "summary": "eCommerce shop",
        "actors": [{"name": "Customer", "description": ""}],
        "external_systems": [{"name": "Stripe", "description": "", "protocol": ""}],
        "components": [
            {"name": "API Gateway", "kind": "gateway", "tech": "", "description": ""},
            {"name": "Order Service", "kind": "service", "tech": "", "description": ""},
            {"name": "PostgreSQL", "kind": "database", "tech": "", "description": ""},
        ],
        "assumptions": [],
    }),
    "relations": json.dumps({
        "relations": [
            {"source": "Customer", "target": "API Gateway", "interaction": "calls", "protocol": "HTTPS", "description": "", "is_async": False},
            {"source": "API Gateway", "target": "Order Service", "interaction": "calls", "protocol": "HTTP", "description": "", "is_async": False},
            {"source": "Order Service", "target": "PostgreSQL", "interaction": "calls", "protocol": "SQL", "description": "", "is_async": False},
        ]
    }),
    "data_entities": json.dumps({
        "data_entities": [{"name": "USERS", "fields": [{"name": "id", "type": "uuid", "key": "PK", "references": ""}]}],
        "data_relations": [],
    }),
    "scenarios": json.dumps({
        "scenarios": [
            {"name": "Checkout", "steps": [{"sender": "Customer", "receiver": "API Gateway", "message": "POST", "kind": "sync"}]}
        ]
    }),
    "containers": json.dumps({
        "hosts": ["Ubuntu 24.04"],
        "containers": [
            {
                "name": "gateway",
                "component": "API Gateway",
                "image": "nginx",
                "host": "Ubuntu 24.04",
                "ports": ["80:80"],
                "volumes": [],
                "networks": ["net"],
                "env_vars": [],
            }
        ],
        "networks": ["net"],
        "volumes": [],
    }),
}


class FakeLLM:
    """Deterministic stand-in for Ollama. `script` overrides the next diagram answers in order."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.script: list[str] = []

    async def generate(self, system, prompt, schema=None):
        self.calls.append({"system": system, "prompt": prompt, "schema": schema})
        if schema is not None:
            props = schema.get("properties", {})
            if "operations" in props:
                if self.script:
                    return LLMResult(self.script.pop(0))
                return LLMResult(json.dumps({"summary_of_changes": "noop", "operations": []}))
            for key, mock_json in STAGE_MOCKS.items():
                if key in props:
                    return LLMResult(mock_json)
            return LLMResult(SAMPLE_ENTITIES.model_dump_json())
        if self.script:
            return LLMResult(self.script.pop(0))
        m = re.search(r"exactly: (.+)", system)
        if m:
            header = m.group(1).strip()
            if header in GOOD:
                return LLMResult(GOOD[header])
        for k in GOOD:
            if k in system or k in prompt:
                return LLMResult(GOOD[k])
        return LLMResult(GOOD["flowchart LR"])

    async def ping(self):
        return True, "ok"


class FakeRenderer:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.calls = 0

    async def render(self, input_rel, output_rel):
        self.calls += 1
        code = (self.data_dir / input_rel).read_text()
        if "BROKEN" in code:
            return RenderResult(False, "Parse error on line 2: BROKEN")
        out = self.data_dir / output_rel
        out.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>' if output_rel.endswith(".svg") else PNG)
        return RenderResult(True)

    async def ping(self):
        return True, "ok"


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, max_repair_attempts=2)


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def client(settings, llm):
    app = create_app(settings, llm, FakeRenderer(settings.data_dir))
    with TestClient(app) as c:  # keeps one event loop alive so background generation can finish
        yield c


def wait_done(client: TestClient, pid: str, timeout: float = 10.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        p = client.get(f"/projects/{pid}").json()
        if p["status"] in ("ready", "partial", "failed"):
            return p
        time.sleep(0.05)
    raise AssertionError("generation did not finish")


def create_ready(client: TestClient) -> dict:
    r = client.post("/projects", json={"prompt": "Shop with gateway", "research_md": "# Research\nSome text"})
    assert r.status_code == 202
    return wait_done(client, r.json()["id"])
