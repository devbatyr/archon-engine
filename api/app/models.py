from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DiagramType(str, Enum):
    system_context = "system_context"
    container_services = "container_services"
    data_flow_sequence = "data_flow_sequence"
    data_model_erd = "data_model_erd"
    deployment_runtime = "deployment_runtime"


class DiagramStatus(str, Enum):
    pending = "pending"
    running = "running"
    ready = "ready"
    failed = "failed"


class ProjectStatus(str, Enum):
    created = "created"
    extracting = "extracting"
    generating = "generating"
    ready = "ready"
    partial = "partial"
    failed = "failed"


class VersionKind(str, Enum):
    generate = "generate"
    refine = "refine"
    revert = "revert"
    manual = "manual"


# ---------------------------------------------------------------- entities
class Actor(BaseModel):
    name: str
    description: str = ""


class ExternalSystem(BaseModel):
    name: str
    description: str = ""
    protocol: str = ""


ComponentKind = Literal[
    "gateway",
    "frontend",
    "service",
    "worker",
    "queue",
    "broker",
    "database",
    "cache",
    "object_storage",
    "other",
]


class Component(BaseModel):
    name: str
    kind: ComponentKind = "service"
    tech: str = ""
    description: str = ""


class Relation(BaseModel):
    """Architectural relationship between entities.

    Direction conventions:
    - Synchronous calls ('calls'): initiator -> callee (e.g. Service -> PostgreSQL, Actor -> Gateway).
    - Asynchronous message flow ('publishes'/'consumes'): producer -> broker -> consumer (e.g. Service -> Broker -> Worker).
    - Webhook ('webhook'): sender -> receiver (e.g. Stripe API -> Gateway).
    """
    source: str
    target: str
    protocol: str = ""
    description: str = ""
    is_async: bool = False
    interaction: str = Field(default="", description="Interaction type: 'calls', 'publishes', 'consumes', or 'webhook'")


class DataField(BaseModel):
    name: str
    type: str = "string"
    key: Literal["", "PK", "FK", "UK"] = ""
    references: str = Field(default="", description="Referenced table name for foreign key")


class DataEntity(BaseModel):
    name: str
    fields: list[DataField] = Field(default_factory=list)


class DataRelation(BaseModel):
    """Foreign key relationship between database tables.

    Direction conventions:
    - source is ALWAYS the parent/referenced table (1 side).
    - target is ALWAYS the dependent/child table containing the foreign key (N side).
    - cardinality is relative to parent: '1:1', '1:N', 'M:N' (canonical form uses 1:N rather than N:1).
    """
    source: str
    target: str
    cardinality: Literal["1:1", "1:N", "N:1", "M:N"] = "1:N"
    label: str = ""


class Step(BaseModel):
    sender: str
    receiver: str
    message: str
    kind: Literal["sync", "async", "reply"] = "sync"


class Scenario(BaseModel):
    name: str
    steps: list[Step] = Field(default_factory=list)


class Container(BaseModel):
    name: str
    component: str = Field(default="", description="Name of the component executed in this container")
    image: str = ""
    host: str = ""
    ports: list[str] = Field(default_factory=list, description="host:container")
    volumes: list[str] = Field(default_factory=list, description="volume:/path format")
    networks: list[str] = Field(default_factory=list)
    env_vars: list[str] = Field(default_factory=list, description="variable NAMES only, never values")



class Deployment(BaseModel):
    hosts: list[str] = Field(default_factory=list)
    containers: list[Container] = Field(default_factory=list)
    networks: list[str] = Field(default_factory=list)
    volumes: list[str] = Field(default_factory=list)


class Entities(BaseModel):
    system_name: str = ""
    summary: str = ""
    actors: list[Actor] = Field(default_factory=list)
    external_systems: list[ExternalSystem] = Field(default_factory=list)
    components: list[Component] = Field(default_factory=list)
    relations: list[Relation] = Field(default_factory=list)
    data_entities: list[DataEntity] = Field(default_factory=list)
    data_relations: list[DataRelation] = Field(default_factory=list)
    scenarios: list[Scenario] = Field(default_factory=list)
    deployment: Deployment = Field(default_factory=Deployment)
    assumptions: list[str] = Field(
        default_factory=list,
        description="Facts that were NOT stated in the sources and were inferred",
    )


# ---------------------------------------------------------------- project
class VersionRecord(BaseModel):
    version: int
    kind: VersionKind
    created_at: datetime
    instruction: str | None = None
    parent_version: int | None = None
    attempts: int = 1
    sha256: str = ""
    source: Literal["deterministic", "llm_fallback"] | str = "deterministic"
    entities_version: int | None = None


class DiagramState(BaseModel):
    type: DiagramType
    status: DiagramStatus = DiagramStatus.pending
    current_version: int | None = None
    versions: list[VersionRecord] = Field(default_factory=list)
    last_error: str | None = None
    last_attempt_mmd: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)
    detached: bool = False


class CallMetric(BaseModel):
    stage: str
    diagram: str | None = None
    attempt: int = 1
    duration_s: float = 0.0
    wait_s: float = 0.0
    load_s: float = 0.0
    prompt_eval_s: float = 0.0
    eval_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ok: bool = True
    error: str | None = None


class EntitiesVersionRecord(BaseModel):
    version: int
    created_at: datetime = Field(default_factory=utcnow)
    instruction: str | None = None
    parent_version: int | None = None
    sha256: str = ""
    affected_diagrams: list[DiagramType] = Field(default_factory=list)


class Project(BaseModel):
    id: str
    name: str
    owner: str | None = Field(default=None, description="tg:<chat_id>; None = created by admin/CLI")
    prompt: str
    status: ProjectStatus = ProjectStatus.created
    created_at: datetime
    updated_at: datetime
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)
    entities_extracted: bool = False
    research_chars: int = 0
    diagrams: dict[DiagramType, DiagramState]
    metrics: list[CallMetric] = Field(default_factory=list)
    entities_version: int = 1
    entities_versions: list[EntitiesVersionRecord] = Field(default_factory=list)


class PatchOperation(BaseModel):
    op: Literal["add", "update", "remove", "rename"]
    section: Literal[
        "system_name",
        "summary",
        "actors",
        "external_systems",
        "components",
        "relations",
        "data_entities",
        "data_relations",
        "scenarios",
        "containers",
        "hosts",
        "networks",
        "volumes",
    ]
    target: str = Field(default="", description="Name or identifier of target item to update/remove/rename")
    new_name: str = Field(default="", description="New name if renaming or changing identifier")
    payload: dict[str, Any] = Field(default_factory=dict, description="Item data when adding or updating")


class EntitiesPatch(BaseModel):
    summary_of_changes: str = Field(default="", description="Short description of what was changed and why")
    operations: list[PatchOperation] = Field(default_factory=list, description="Ordered list of patch operations to apply")


class CreateProject(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    prompt: str = Field(min_length=1, max_length=20000)
    research_md: str = Field(min_length=1, max_length=1_000_000)
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")



class RefineRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")



class RefineProjectRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")



class ReattachRequest(BaseModel):
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")


class RevertRequest(BaseModel):
    version: int = Field(ge=1)


class RevertEntitiesRequest(BaseModel):
    version: int = Field(ge=1)
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")



class JobKind(str, Enum):
    generate = "generate"
    refine_project = "refine_project"
    refine_diagram = "refine_diagram"
    revert_entities = "revert_entities"
    reattach = "reattach"


class JobStatus(str, Enum):
    queued = "queued"
    running = "running"
    done = "done"
    failed = "failed"


ACTIVE_JOB_STATUSES = (JobStatus.queued, JobStatus.running)


class Job(BaseModel):
    id: str
    project_id: str
    owner: str | None = None
    kind: JobKind
    status: JobStatus = JobStatus.queued
    params: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    callback_url: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class GenerateRequest(BaseModel):
    types: list[DiagramType] | None = None
    reextract: bool = False
    callback_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://", description="webhook for events of the job")
