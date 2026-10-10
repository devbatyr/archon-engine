from __future__ import annotations

import json

from .models import DiagramType, Entities

COMMON_RULES = """You are a senior software architect who writes Mermaid diagrams.
Output rules (strict):
- Output ONLY raw Mermaid code. No markdown fences, no explanations, no text before or after.
- The FIRST line must be exactly: {header}
- Node ids: ASCII letters/digits/underscore only, no spaces, never the words end, graph, subgraph, class, style.
- ALWAYS put human-readable labels in double quotes: A["Label (details)"]. Edge labels too: A -->|"HTTPS"| B.
- Write labels in the same language as the user request / research document.
- Use ONLY entities and facts from the provided JSON. Keep names consistent. Do not invent components.
"""

TYPE_SPECS: dict[DiagramType, tuple[str, str]] = {
    DiagramType.system_context: (
        "flowchart LR",
        """Diagram: SYSTEM CONTEXT (top-level view of system boundaries).
- Show the system as ONE node (or one subgraph with a single node) in the middle.
- Left: people/actors. Right: external systems (payment providers, third-party APIs, webhook senders, notification services).
- Do NOT show internal services or databases.
- Label every arrow with the protocol or purpose (HTTPS/REST, Webhook, SMTP...); use dotted arrows (-.->) for inbound webhooks/async.""",
    ),
    DiagramType.container_services: (
        "flowchart TB",
        """Diagram: CONTAINERS & SERVICES (solution architecture).
- MANDATORY: group nodes in subgraphs by layer, e.g. subgraph Ingress["..."], Services["..."], Messaging["..."], Data["..."].
- Include gateway, backend services, workers, queues/brokers, databases, caches, file/object storage.
- Databases as cylinders: DB[("PostgreSQL")]. Queues as: Q[["RabbitMQ"]].
- Every arrow carries a protocol label (HTTP/REST, gRPC, AMQP, SQL, S3...). Async links use dotted arrows.""",
    ),
    DiagramType.data_flow_sequence: (
        "sequenceDiagram",
        """Diagram: DATA FLOW / SEQUENCE of ONE key end-to-end scenario (pick the most important scenario in the JSON).
- Declare all participants first (actor for humans, participant for systems), then the messages in order.
- Use ->> for requests and -->> for replies. Asynchronous publish/consume through a broker is also ->> (add a Note over if helpful).
- Do NOT use activate/deactivate. Avoid ';' and '#' inside message text.
- alt/opt/loop blocks are allowed only if every one is closed with 'end'.""",
    ),
    DiagramType.data_model_erd: (
        "erDiagram",
        """Diagram: DATA MODEL (ERD).
- Entity names UPPER_SNAKE_CASE without spaces. Each attribute line: <type> <name> [PK|FK|UK] — type is ONE word (string, int, uuid, decimal, timestamp, boolean, json).
- Relationships use Mermaid cardinality with a quoted label, e.g.:  USERS ||--o{ ORDERS : "places"
  1:1 -> ||--||    1:N -> ||--o{    M:N -> }o--o{
- Every FK attribute must correspond to a relationship.""",
    ),
    DiagramType.deployment_runtime: (
        "flowchart TB",
        """Diagram: DEPLOYMENT & RUNTIME (infrastructure topology).
- MANDATORY nested subgraphs: host -> docker network(s) -> containers. Volumes in a separate subgraph as cylinders.
- Container label: name, image, published ports as host:container (use <br/> between lines).
- List environment variable NAMES only (never values/secrets) in the container label.
- Show mounts as normal arrows with a label, e.g.  PG -->|"mount /var/lib/postgresql/data"| PGVOL . Do NOT use '~~~'.""",
    ),
}


def header_for(dtype: DiagramType) -> str:
    return TYPE_SPECS[dtype][0]


def system_prompt(dtype: DiagramType) -> str:
    header, spec = TYPE_SPECS[dtype]
    return COMMON_RULES.format(header=header) + "\n" + spec


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def entities_view(dtype: DiagramType, e: Entities) -> str:
    """Only the slice of entities relevant for a diagram type keeps the context small."""
    d = e.model_dump(mode="json")
    base = {"system_name": d["system_name"], "summary": d["summary"], "assumptions": d["assumptions"]}
    if dtype is DiagramType.system_context:
        outer = {a["name"] for a in d["actors"]} | {x["name"] for x in d["external_systems"]}
        rel = [r for r in d["relations"] if r["source"] in outer or r["target"] in outer]
        view = {**base, "actors": d["actors"], "external_systems": d["external_systems"], "relations": rel}
    elif dtype is DiagramType.container_services:
        view = {**base, "components": d["components"], "relations": d["relations"],
                "actors": d["actors"], "external_systems": d["external_systems"]}
    elif dtype is DiagramType.data_flow_sequence:
        view = {**base, "actors": d["actors"], "external_systems": d["external_systems"],
                "components": d["components"], "scenarios": d["scenarios"]}
    elif dtype is DiagramType.data_model_erd:
        view = {**base, "data_entities": d["data_entities"], "data_relations": d["data_relations"]}
    else:
        view = {**base, "components": d["components"], "deployment": d["deployment"]}
    return _dump(view)


def generation_prompt(dtype: DiagramType, user_prompt: str, e: Entities) -> tuple[str, str]:
    user = (
        f"USER REQUEST:\n{user_prompt}\n\nARCHITECTURE ENTITIES (JSON):\n{entities_view(dtype, e)}\n\n"
        f"Write the Mermaid diagram now. First line: {header_for(dtype)}"
    )
    return system_prompt(dtype), user


def refine_prompt(dtype: DiagramType, current: str, instruction: str, user_prompt: str, e: Entities) -> tuple[str, str]:
    user = (
        f"Here is the CURRENT diagram:\n{current}\n\n"
        f"CHANGE REQUEST:\n{instruction}\n\n"
        f"Apply ONLY the requested change; keep everything else identical. "
        f"Return the COMPLETE updated diagram, not a diff.\n\n"
        f"Context - original request:\n{user_prompt}\n\nARCHITECTURE ENTITIES (JSON):\n{entities_view(dtype, e)}\n\n"
        f"First line: {header_for(dtype)}"
    )
    return system_prompt(dtype), user


def repair_prompt(dtype: DiagramType, code: str, error: str) -> str:
    return (
        f"The following Mermaid code failed to render.\n\nCODE:\n{code}\n\nERROR:\n{error}\n\n"
        f"Fix the syntax error while preserving the meaning and content. "
        f"Return the COMPLETE corrected diagram. First line: {header_for(dtype)}"
    )


EXTRACTION_SYSTEM = """You are a software architect. Extract the architecture of the described system into the given JSON schema.
Rules:
- Prefer facts stated in the USER REQUEST and RESEARCH document. Use the same language as the sources for names and descriptions.
- If the sources do not specify something needed for a complete picture (e.g. no data model mentioned), infer a MINIMAL sensible set and list every inference in "assumptions".
- relation/step endpoints (source, target, sender, receiver) must reuse exact names of actors, external_systems or components.
- Scenarios: describe 1-3 key end-to-end flows with ordered steps.
- Deployment: only what the sources imply; env_vars are variable NAMES only, never secret values.
- Output only the JSON object."""


def extraction_prompts(user_prompt: str, research: str) -> tuple[str, str]:
    return EXTRACTION_SYSTEM, f"USER REQUEST:\n{user_prompt}\n\nRESEARCH DOCUMENT (markdown):\n{research}"
