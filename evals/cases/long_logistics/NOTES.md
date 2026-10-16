# long_logistics

Second long case for phase 5 (27 357 characters, English, two chunks at `MAX_RESEARCH_CHARS=20000`).

**Source.** Synthetic: written for this repository, not taken from a real company. Hand-written fact sections
(introduction, actors, external systems, ingestion path in the first 15.5k characters; fulfilment path, data model,
deployment table and scenarios between 15.5k and 21.8k) and templated "operating regulation" filler sections before
and after them. The filler carries no architectural facts; it only pushes the facts into the part of the document
that the former `clip_text` (65 % head + 35 % tail of 20 000 characters) discarded: characters 13 000–20 357.
Regenerating the text is not needed; `research.md` is the source of truth.

**Markup (`expected.json`).** Same format as the other cases: 4 actors, 4 external systems, 11 components (with `kind`),
17 relations (`source -> target`, producer -> broker -> consumer for events), 6 tables with 5 FK relations, 11 containers
with networks. Aliases are lower-case names and common short forms found in the text. Facts that only exist in the
middle of the document: Route Optimizer Worker, Label Printing Worker, Billing Service, Warehouse Scanner Service,
Notification Worker, Redis, the tables, all containers and their networks, and their relations.
The external system names (Global Carrier API, Stripe, Mapbox, Vonage) are in the head, but their relations are in the middle.
