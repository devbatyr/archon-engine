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


def detect_document_language(text: str) -> str:
    """Detect document language by fraction of Cyrillic letters. Returns 'ru' or 'en'."""
    cyrillic_count = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    alpha_count = sum(1 for ch in text if ch.isalpha())
    if alpha_count > 0 and (cyrillic_count / alpha_count) >= 0.15:
        return "ru"
    return "en"


def language_instruction(lang: str) -> str:
    if lang == "ru":
        return (
            "LANGUAGE REQUIREMENT (STRICT):\n"
            "- The research document is in Russian.\n"
            "- Write all `description` and `message` fields in Russian (do NOT write them in English).\n"
            "- Do NOT translate entity names (actors, external systems, components) or technology names."
        )
    return (
        "LANGUAGE REQUIREMENT (STRICT):\n"
        "- The research document is in English.\n"
        "- Write all `description` and `message` fields in English."
    )


def localize_prompt(items: list[tuple[int, str, str]]) -> str:
    """items: (index, 'source -> target', text). Asks for Russian labels for diagram edges and messages."""
    lines = "\n".join(f'{i}. [{ctx}] "{text}"' for i, ctx, text in items)
    return (
        "Rewrite each label below in Russian (short, 2-7 words). Every label must contain Russian words.\n"
        "Rules: do NOT translate entity names or technology names (RabbitMQ, PostgreSQL, API Gateway, ...); "
        "keep technical identifiers (HTTP method and path, SQL, event names) verbatim and add a Russian explanation, "
        'e.g. "POST /orders" -> "Создание заказа: POST /orders". '
        "Translate only what the source label says: do NOT add entity, product or technology names, versions or "
        "details that are not in the source label. Return every index exactly once.\n\n"
        f"{lines}"
    )


def known_entities_block(known) -> str:
    """Stage 1 on the second and later chunks of a long document: what the earlier chunks already found.

    Without it every chunk invents its own names for the same things (a translation, a plural, a service name from a
    deployment table), and the merge by code cannot know that they are one entity."""
    if known is None:
        return ""
    lines = [
        "\n\nALREADY EXTRACTED FROM EARLIER PARTS OF THE DOCUMENT (do not list these again):",
        f"Actors: {', '.join(a.name for a in known.actors) or 'None'}",
        f"External systems: {', '.join(x.name for x in known.external_systems) or 'None'}",
        f"Components: {', '.join(c.name for c in known.components) or 'None'}",
        "RULES FOR THIS PART: if the text refers to one of the entities above (a synonym, a translation, a plural form, a "
        "name with a note in parentheses, or a container/image/service identifier of a listed component) do NOT list it "
        "again and do NOT invent another name for it. List only entities that are clearly different from all of the above. "
        "Do not list people or services that are only mentioned in passing (staff roles, managers, support engineers) as actors; "
        "a container name from a deployment table is not a new component.",
    ]
    return "\n".join(lines)


EXTRACTION_COMMON_SYSTEM = """You are a senior software architect.
Analyze the provided research document and user request to extract architectural specifications into JSON.
Output ONLY the JSON object conforming to the schema."""


STAGE1_INSTRUCTION = """STAGE 1: SYSTEM BOUNDARIES & COMPONENTS
Analyze the research document to extract system boundaries, actors, external systems, and internal components.
Strict rules:
1. system_name: Clear, concise name of the system (e.g. SkillOrbit, ArchiveVault).
2. actors: Human users or external operational roles who interact with the system (e.g. Student, Instructor, Support Specialist).
3. external_systems: External third-party platforms, APIs, or services outside system boundaries (e.g. PayPal, Zoom API, Twilio, Turnitin). NEVER put internal microservices, internal workers, or internal databases here!
4. components: ALL internal architectural components that make up the system:
   - ingress/gateways (kind: "gateway")
   - web frontends/SPAs (kind: "frontend")
   - backend services/APIs (kind: "service")
   - asynchronous background workers/consumers (kind: "worker")
   - message brokers / event streams like Kafka, RabbitMQ, MQTT (kind: "broker" or "queue")
   - databases like PostgreSQL, MySQL, MongoDB, SQLite (kind: "database")
   - caching systems like Redis, Memcached (kind: "cache")
   - object/file storage like MinIO, S3 (kind: "object_storage")
   Assign accurate kinds according to technologies (e.g. PostgreSQL is ALWAYS database, RabbitMQ is ALWAYS broker/queue, Redis is ALWAYS cache/database).
   At least 1 component must be extracted!
5. Language: If the document is in Russian, write all `description` and `summary` fields in Russian. Do NOT translate entity names or technology names.
6. Take entity names VERBATIM from the document text! Do NOT append words like 'Cluster', 'Service', 'Server', 'Broker', 'DB', or 'Database' unless they explicitly appear in the document text (e.g. if text says 'Apache Kafka' or 'Kafka', use that exact name, NOT 'Kafka Cluster'; if text says 'RabbitMQ', do NOT write 'rabbitmq-broker')."""


STAGE2_INSTRUCTION = """STAGE 2: RELATIONSHIPS & COMMUNICATION
Extract all relationships and communication links between the system's entities (actors, external systems, and internal components).
Strict rules:
1. Every relation's `source` and `target` MUST be chosen from the provided KNOWN ENTITIES list. Do NOT invent new entity names.
2. Interaction patterns and directions:
   - `interaction: "calls"`: Direct synchronous call from caller to callee (source: initiator, target: callee, e.g. Service -> Database, Actor -> Gateway).
   - `interaction: "publishes"`: Sending messages or events to a message broker/queue (source: producing service, target: broker).
   - `interaction: "consumes"`: Reading messages or events from a message broker/queue (source: consuming worker, target: broker). The system automatically normalizes this into canonical message flow (broker -> consumer).
   - `interaction: "webhook"`: Webhook callback (source: webhook sender, target: receiving gateway).
3. For each link, specify the communication protocol or method (e.g. HTTPS/REST, gRPC, AMQP, SQL, Redis, WebSocket, Webhook).
4. Set `is_async: true` for asynchronous/event-driven communications (queues, message brokers, webhooks, background events) and `false` for synchronous request/response (HTTP, RPC, SQL queries).
5. Include interactions from actors to gateways/frontends, between backend services and databases/queues/workers, and between workers and external systems."""


STAGE3_INSTRUCTION = """STAGE 3: DATA MODEL (ERD)
Extract the domain data model: database tables/entities and foreign key relations.
Strict rules:
1. data_entities: List all database tables/entities mentioned in the architecture with typed fields:
   - Field types must be one word: string, int, uuid, decimal, timestamp, boolean, json.
   - Designate keys: "PK" for Primary Key, "FK" for Foreign Key, "UK" for Unique Key, or "" for regular columns.
   - For foreign key fields (key: "FK"), specify `references` with the exact parent table name it references (e.g. course_id references "courses", dept_id references "departments", parent_id references same table).
2. data_relations: Define foreign key relations between tables with cardinality:
   - `source`: ALWAYS the parent/referenced table (1).
   - `target`: ALWAYS the dependent table containing the FK (N).
   - `cardinality`: ALWAYS specify cardinality from parent perspective: "1:N" (or "1:1", "M:N").
   - Both source and target MUST match table names in data_entities.
If no database is needed by the system, return empty lists."""


STAGE4_INSTRUCTION = """STAGE 4: SCENARIOS & DATA FLOW
Extract 1-2 key end-to-end business workflows/scenarios (e.g. Course Enrollment & Payment, Assignment Grading Pipeline).
Strict rules:
1. Each scenario consists of an ordered sequence of interaction steps.
2. In each step:
   - `sender` and `receiver` MUST be from the provided KNOWN ENTITIES list.
   - `message` describes the action or call (e.g. "POST /enrollments", "Publish VideoUploaded", "Verify transaction").
   - `kind` must be "sync" (request), "reply" (response), or "async" (event notification).
3. Language: Write all `message` fields in Russian if the document is in Russian (e.g. "Запрос на создание заказа", "Публикация события order.created", "Ответ с подтверждением"), keeping technical paths or event identifiers intact."""


STAGE5_INSTRUCTION = """STAGE 5: DEPLOYMENT & RUNTIME
Extract infrastructure and runtime deployment topology:
Strict rules:
1. hosts: Host machine OS or environment (e.g. "Ubuntu 24.04", "Docker Host").
2. networks: Docker network names (e.g. "edge-net", "backend-net").
3. volumes: Persistent storage volumes (e.g. "db_data", "media_cache").
4. containers:
   - `name`: container name in kebab-case (e.g. "api-ingress", "course-catalog", "quiz-worker").
   - `component`: MUST specify the exact name of the internal component running inside this container from the KNOWN COMPONENTS list!
   - `ports`: Published ports in "host:container" format (e.g. ["80:80", "443:443"]).
   - `volumes`: Volume mounts in "volume:/container/path" format (e.g. ["db_data:/var/lib/postgresql/data"]).
   - `networks`: List of networks the container connects to (e.g. ["edge-net", "backend-net"]).
   - `env_vars`: Configuration variable NAMES only (NEVER secrets or values!).
Do NOT name containers after networks! Containers are services, networks are communication bridges."""


# Backward compatibility aliases
STAGE1_SYSTEM = STAGE1_INSTRUCTION
STAGE2_RELATIONS = STAGE2_INSTRUCTION
STAGE3_DATA = STAGE3_INSTRUCTION
STAGE4_SCENARIOS = STAGE4_INSTRUCTION
STAGE5_DEPLOYMENT = STAGE5_INSTRUCTION


def entities_refine_prompt(
    entities: Entities, instruction: str, project_prompt: str, lang: str = "ru"
) -> tuple[str, str]:
    system = """You are a senior software architect modifying an architectural specification.
You will receive the CURRENT architecture entities (JSON) and a CHANGE REQUEST.
Your task is to produce a list of atomic PATCH OPERATIONS to update the entities according to the change request.

Supported operations:
- op: "add" | "update" | "remove" | "rename"
- section: "components" | "relations" | "external_systems" | "actors" | "data_entities" | "data_relations" | "scenarios" | "containers" | "hosts" | "networks" | "volumes" | "system_name"
- target: existing item name or identifier to update/remove/rename
- new_name: new name when renaming
- payload: JSON object with item fields when adding or updating

Rules:
1. Return ONLY the patch JSON conforming to the schema.
2. For renaming or replacing a technology (e.g. 'replace RabbitMQ with Kafka'):
   - Prefer op "rename" for components: section="components", target="RabbitMQ", new_name="Kafka", payload={"tech": "Kafka", "kind": "broker"}.
   - Relations, scenarios, and container component references are cascaded automatically.
3. Be concise and minimal: emit only the necessary changes (usually 1-5 operations).
4. CRITICAL: NEVER repeat operations. Each target must be modified at most ONCE. Close the operations list immediately after stating the changes.
5. Keep all unaffected entities untouched."""

    lang_note = (
        "All new description or message fields must be written in Russian."
        if lang == "ru"
        else "All new description or message fields must be written in English."
    )

    user = (
        f"CURRENT ARCHITECTURE ENTITIES (JSON):\n"
        f"{entities.model_dump_json(indent=2)}\n\n"
        f"ORIGINAL SYSTEM REQUEST:\n{project_prompt}\n\n"
        f"CHANGE REQUEST:\n{instruction}\n\n"
        f"{lang_note}\n\n"
        f"Generate the patch operations now."
    )
    return system, user

