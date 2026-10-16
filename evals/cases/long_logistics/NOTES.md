# long_logistics

Second long case for phase 5 (27 357 characters, English, two chunks at `MAX_RESEARCH_CHARS=20000`).

**Source.** Synthetic: written for this repository, not taken from a real company. Hand-written fact sections
(introduction, actors, external systems, ingestion path in the first 15.5k characters; fulfilment path, data model,
deployment table and scenarios between 15.5k and 21.8k) and templated "operating regulation" filler sections before
and after them. The filler carries no architectural facts; it only pushes the facts into the part of the document
that the former `clip_text` (65 % head + 35 % tail of 20 000 characters) discarded: characters 13 000–20 357.
Regenerating the text is not needed; `research.md` is the source of truth.

**Markup (`expected.json`).** Same format as the other cases: 4 actors, 4 external systems, 11 components (with `kind`),
22 relations (`source -> target`, producer -> broker -> consumer for events; 17 written with the document, 5 added in review 5.3a, see below), 6 tables with 5 FK relations, 11 containers
with networks. Aliases are lower-case names and common short forms found in the text. Facts that only exist in the
middle of the document: Route Optimizer Worker, Label Printing Worker, Billing Service, Warehouse Scanner Service,
Notification Worker, Redis, the tables, all containers and their networks, and their relations.
The external system names (Global Carrier API, Stripe, Mapbox, Vonage) are in the head, but their relations are in the middle.

## Relations added in review 5.3a

After the first full run the reviewer found that five relations are written in `research.md` but were missing from
`expected.json`. They were added; only relations stated in the text are included, nothing is inferred. Line numbers are
lines of `research.md`; the direction follows the convention of the other cases (event consumers: broker -> consumer;
a service that uses a store or a cache: service -> store).

| Relation | Line | Quote |
|---|---|---|
| Apache Kafka -> Label Printing Worker | 81 | "**Label Printing Worker** (Python 3.12) consumes `label.requested` from Kafka" |
| Label Printing Worker -> Core PostgreSQL | 81 | "...and stores the PDF reference in the Core PostgreSQL database" |
| Stripe -> Billing Service | 82 | "Stripe webhooks about failed payments are received by the Billing Service" |
| Route Optimizer Worker -> Redis | 80 and 85 | "The worker keeps the intermediate matrices in Redis for ten minutes" (80); "It keeps ... the Mapbox distance matrices for the Route Optimizer Worker" (85, about Redis) |
| Public API Gateway -> Redis | 85 | "It keeps the hot tracking history for the Tracking Service, ... and the API key cache of the gateway" (about Redis) |

Looked at and **not** added because the text does not state them directly: Route Optimizer Worker -> Apache Kafka
(the publish target is only implied by the topic name `route.planned`, line 80; line 78 says "publishes its results back"
without a relation to a named service), anything through PgBouncer (line 86, not a component of the markup), and the
carrier milestone webhooks (line 18, no receiving component named).
