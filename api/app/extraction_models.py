from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

# Component kind definitions (includes frontend, broker alongside existing kinds)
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


class ActorExtraction(BaseModel):
    name: str = Field(
        description="Name of the person/role interacting with the system, e.g. Student, Instructor, Support Specialist",
    )
    description: str = Field(
        description="Role description and key actions, e.g. Enrolls in courses, submits assignments. Empty string if unknown.",
    )


class ExternalSystemExtraction(BaseModel):
    name: str = Field(
        description="Name of external 3rd-party service/API outside system boundary, e.g. PayPal, Zoom API, Twilio, Turnitin",
    )
    description: str = Field(
        description="Purpose of integration, e.g. Processing payments. Empty string if unknown.",
    )
    protocol: str = Field(
        description="Integration protocol, e.g. HTTPS/REST, Webhook, SMTP. Empty string if unknown.",
    )


class ComponentExtraction(BaseModel):
    name: str = Field(
        description="Name of the internal component/service, e.g. API Ingress, Course Catalog, Quiz Engine, PostgreSQL, Redis",
    )
    kind: ComponentKind = Field(
        description="Architectural role: 'gateway' (ingress/reverse proxy), 'frontend' (web/SPA), 'service' (backend API/service), "
        "'worker' (background processor), 'queue'/'broker' (message broker like Kafka, RabbitMQ), "
        "'database' (RDBMS/NoSQL like PostgreSQL, MySQL, MongoDB), 'cache' (Redis, Memcached), "
        "'object_storage' (S3, MinIO), or 'other'.",
    )
    tech: str = Field(
        description="Technology/framework/language, e.g. FastAPI, Python, PostgreSQL, Kafka, Redis, React. Empty string if unknown.",
    )
    description: str = Field(
        description="Key responsibilities and functions. Empty string if unknown.",
    )


class RelationExtraction(BaseModel):
    source: str = Field(
        description="Exact source entity name (must match an actor, external system, or component)",
    )
    target: str = Field(
        description="Exact target entity name (must match an actor, external system, or component)",
    )
    interaction: Literal["calls", "publishes", "consumes", "webhook"] = Field(
        description="Interaction type: 'calls' (sync/direct call: initiator -> callee), 'publishes' (message publish: producer -> broker), 'consumes' (message consume: consumer -> broker), 'webhook' (webhook: sender -> receiver)",
    )
    protocol: str = Field(
        description="Communication protocol or payload format, e.g. HTTPS/REST, gRPC, AMQP, SQL, Redis, WebSocket, Webhook",
    )
    description: str = Field(
        description="Purpose of interaction, e.g. Browses lectures, Enqueues grading task. Empty string if unknown.",
    )
    is_async: bool = Field(
        description="True if asynchronous/non-blocking interaction (message queues, brokers, webhooks, events), "
        "False if synchronous request-response (HTTP, RPC, direct query).",
    )


class DataFieldExtraction(BaseModel):
    name: str = Field(
        description="Column/attribute name, e.g. id, course_id, email, status, created_at",
    )
    type: str = Field(
        description="Attribute data type: string, int, uuid, decimal, timestamp, boolean, json",
    )
    key: Literal["", "PK", "FK", "UK"] = Field(
        description="Key constraint: 'PK' (Primary Key), 'FK' (Foreign Key), 'UK' (Unique Key), or '' (regular attribute)",
    )


class DataEntityExtraction(BaseModel):
    name: str = Field(
        description="Table/entity name in snake_case, e.g. courses, lessons, enrollments, submissions",
    )
    fields: list[DataFieldExtraction] = Field(
        min_length=1,
        description="List of fields/columns in this table. Must contain at least primary key.",
    )


class DataRelationExtraction(BaseModel):
    source: str = Field(
        description="Source table name",
    )
    target: str = Field(
        description="Target table name",
    )
    cardinality: Literal["1:1", "1:N", "N:1", "M:N"] = Field(
        description="Relationship cardinality: '1:1' (one-to-one), '1:N' (one-to-many), 'N:1' (many-to-one), 'M:N' (many-to-many)",
    )
    label: str = Field(
        description="Relationship label/verb, e.g. contains, enrolls_in, references. Empty string if unknown.",
    )


class StepExtraction(BaseModel):
    sender: str = Field(
        description="Exact name of sending actor or component",
    )
    receiver: str = Field(
        description="Exact name of receiving actor or component",
    )
    message: str = Field(
        description="Action or message label, e.g. POST /enrollments, Publish VideoUploaded, Issue certificate",
    )
    kind: Literal["sync", "async", "reply"] = Field(
        description="Interaction style: 'sync' (request/call), 'reply' (response/return), 'async' (event/notification)",
    )


class ScenarioExtraction(BaseModel):
    name: str = Field(
        description="Scenario name, e.g. Course Enrollment & Payment, Assignment Grading Pipeline",
    )
    steps: list[StepExtraction] = Field(
        min_length=1,
        description="Ordered sequence of interactions in this scenario",
    )


class ContainerExtraction(BaseModel):
    name: str = Field(
        description="Container name in kebab-case, e.g. api-ingress, course-catalog, quiz-worker",
    )
    component: str = Field(
        description="Exact name of the internal architectural component executed in this container, e.g. API Ingress, Course Catalog",
    )
    image: str = Field(
        description="Container image, e.g. nginx:alpine, postgres:16, python:3.12. Empty string if unknown.",
    )
    host: str = Field(
        description="Target host/server, e.g. Ubuntu 24.04. Empty string if unknown.",
    )
    ports: list[str] = Field(
        description="Published port mappings in host:container format, e.g. ['80:80', '443:443']. Empty list if none.",
    )
    volumes: list[str] = Field(
        description="Volume mounts in volume_or_host_path:container_path format, e.g. ['db_data:/var/lib/postgresql/data']. Empty list if none.",
    )
    networks: list[str] = Field(
        description="Docker network names container connects to, e.g. ['edge-net', 'backend-net']. Empty list if none.",
    )
    env_vars: list[str] = Field(
        description="Environment variable NAMES only (NEVER secrets or values!), e.g. ['DATABASE_URL', 'REDIS_URL']. Empty list if none.",
    )


# Multi-stage extraction models without defaults:
class SystemExtraction(BaseModel):
    system_name: str = Field(
        description="Overall system name, e.g. SkillOrbit, ArchiveVault",
    )
    summary: str = Field(
        description="High-level 1-2 sentence architectural summary of the system",
    )
    actors: list[ActorExtraction] = Field(
        description="Actors/users interacting with the system directly. Empty list if none mentioned.",
    )
    external_systems: list[ExternalSystemExtraction] = Field(
        description="External third-party systems outside system boundaries (e.g. PayPal, Zoom API, Twilio, Turnitin). NEVER internal services! Empty list if none.",
    )
    components: list[ComponentExtraction] = Field(
        min_length=1,
        description="Internal services, workers, databases, caches, queues/brokers that constitute the system. Must NOT be empty.",
    )
    assumptions: list[str] = Field(
        description="Key assumptions or inferred architectural facts not explicitly stated in sources. Empty list if none.",
    )


class RelationsExtraction(BaseModel):
    relations: list[RelationExtraction] = Field(
        description="Interactions between components, actors, and external systems. Must cover communication protocols and direction.",
    )


class DataExtraction(BaseModel):
    data_entities: list[DataEntityExtraction] = Field(
        description="Domain data models/tables with fields, types, and PK/FK keys. Empty list if system has no database.",
    )
    data_relations: list[DataRelationExtraction] = Field(
        description="Foreign key relationships between tables. Empty list if no data entities or relations.",
    )


class ScenariosExtraction(BaseModel):
    scenarios: list[ScenarioExtraction] = Field(
        description="1-2 key business workflows describing step-by-step interactions across components. Empty list if none.",
    )


class DeploymentExtraction(BaseModel):
    hosts: list[str] = Field(
        description="Host machines/environments, e.g. ['Ubuntu 24.04']. Empty list if none.",
    )
    containers: list[ContainerExtraction] = Field(
        description="Containers deploying the components. Each container should reference its internal component. Empty list if not containerized.",
    )
    networks: list[str] = Field(
        description="Docker networks, e.g. ['edge-net', 'backend-net']. Empty list if none.",
    )
    volumes: list[str] = Field(
        description="Named volumes or persistent storage names, e.g. ['db_data', 'media_cache']. Empty list if none.",
    )


# Monolithic full extraction model (all fields required in JSON schema)
class FullEntitiesExtraction(BaseModel):
    system_name: str = Field(description="Overall system name")
    summary: str = Field(description="High-level architectural summary")
    actors: list[ActorExtraction] = Field(description="Actors/users")
    external_systems: list[ExternalSystemExtraction] = Field(description="External 3rd-party systems")
    components: list[ComponentExtraction] = Field(min_length=1, description="Internal architectural components")
    relations: list[RelationExtraction] = Field(description="Connections between components/actors")
    data_entities: list[DataEntityExtraction] = Field(description="Data entities/tables")
    data_relations: list[DataRelationExtraction] = Field(description="Data relations")
    scenarios: list[ScenarioExtraction] = Field(description="Scenarios")
    deployment: DeploymentExtraction = Field(description="Infrastructure and deployment topology")
    assumptions: list[str] = Field(description="Inferred architectural facts")
