# Cargolane Parcel Logistics Platform: Architecture Study

## 1. Introduction and Business Context

Cargolane is a parcel logistics platform for small and medium online merchants. A merchant creates a shipment through the public API or the merchant portal, Cargolane plans the physical route of every parcel through regional warehouses, hands the parcel over to a last-mile courier and keeps the merchant and the recipient informed until delivery. The platform processes about 180,000 parcels per day with a peak of 600 parcels per minute during seasonal sales. The goals of the architecture are predictable latency of the tracking API, no loss of shipment events and the ability to add a new carrier without changing the core.

The study below describes the target architecture. Section 2 lists the people who work with the system, section 3 the external services, section 4 the core services of the ingestion path. Sections 6 to 9 describe the fulfilment path, the data model, the deployment and the main scenarios. Section 5 and section 10 contain the operational regulations that apply to the whole platform.

## 2. Actors

1. **Shipper** is the merchant that creates shipments, buys labels and follows the delivery status. Shippers use the public API and the merchant portal.
2. **Courier** is the last-mile driver. Couriers receive route sheets and confirm pick-up and delivery in the courier mobile application, which talks to the public API as well.
3. **Warehouse Operator** works at a regional warehouse, scans incoming and outgoing parcels with handheld scanners and resolves exceptions such as damaged parcels.
4. **Support Agent** investigates complaints, changes the delivery address of a parcel in transit and issues refunds through the internal back office.

## 3. External Systems

1. **Global Carrier API** is the REST API of the partner long-distance carrier. Cargolane buys shipping labels from it and receives milestone webhooks for parcels in the carrier network.
2. **Stripe** is the payment provider. Merchants are charged per shipment and the weekly invoices are settled through Stripe.
3. **Mapbox** is the routing and geocoding provider. Distances, travel times and address normalisation come from the Mapbox Directions and Geocoding APIs.
4. **Vonage** is the SMS gateway used to notify recipients about the planned delivery window and the delivery itself.

## 4. Ingestion Path

The ingestion path accepts shipments from merchants and exposes the tracking information. It consists of the following components.

1. **Public API Gateway** (Kong Gateway) is the single entry point for merchants, couriers and the merchant portal. It terminates TLS, validates API keys and OAuth tokens, applies per-merchant rate limits of 300 requests per minute and routes the requests to the internal services over HTTP.
2. **Shipment Service** (Go 1.22) owns the life cycle of a shipment: creation, validation of the destination address, price calculation and cancellation. It stores shipments in the Core PostgreSQL database and publishes the event `shipment.created` to Apache Kafka for every accepted shipment.
3. **Tracking Service** (Go 1.22) answers the tracking requests of merchants and recipients. It reads the parcel history from the Core PostgreSQL database and keeps the hot part of the history in Redis, so that a tracking request is answered in less than 50 ms. The tracking service is read-mostly and scales horizontally behind the gateway.
4. **Apache Kafka** is the event backbone of the platform. The topics are `shipment.created`, `parcel.scanned`, `route.planned`, `label.requested` and `delivery.completed`. Every topic has 12 partitions and a replication factor of 3, the retention is seven days.

## 5. Regional Operating Regulations (part one)

The regulations in this section are operational and do not change the software architecture. They are included for completeness of the study.

### 5.1. Operations regulation for region 1

The regional operations team of region 1 follows the shared runbook. Parcel sorting shifts start at 6:00 and the cut-off for same-day dispatch is 15:30. A parcel that stays in a warehouse for more than 13 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 1 is reviewed every 3 weeks, and the capacity plan assumes 16 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 5 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 3 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 3 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.2. Operations regulation for region 2

The regional operations team of region 2 follows the shared runbook. Parcel sorting shifts start at 7:00 and the cut-off for same-day dispatch is 16:30. A parcel that stays in a warehouse for more than 14 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 2 is reviewed every 4 weeks, and the capacity plan assumes 17 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 6 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 4 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 4 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.3. Operations regulation for region 3

The regional operations team of region 3 follows the shared runbook. Parcel sorting shifts start at 5:00 and the cut-off for same-day dispatch is 17:30. A parcel that stays in a warehouse for more than 15 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 3 is reviewed every 2 weeks, and the capacity plan assumes 18 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 7 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 2 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 5 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.4. Operations regulation for region 4

The regional operations team of region 4 follows the shared runbook. Parcel sorting shifts start at 6:00 and the cut-off for same-day dispatch is 14:30. A parcel that stays in a warehouse for more than 16 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 4 is reviewed every 3 weeks, and the capacity plan assumes 19 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 8 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 3 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 2 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.5. Operations regulation for region 5

The regional operations team of region 5 follows the shared runbook. Parcel sorting shifts start at 7:00 and the cut-off for same-day dispatch is 15:30. A parcel that stays in a warehouse for more than 17 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 5 is reviewed every 4 weeks, and the capacity plan assumes 20 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 4 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 4 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 3 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.6. Operations regulation for region 6

The regional operations team of region 6 follows the shared runbook. Parcel sorting shifts start at 5:00 and the cut-off for same-day dispatch is 16:30. A parcel that stays in a warehouse for more than 18 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 6 is reviewed every 2 weeks, and the capacity plan assumes 21 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 5 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 2 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 4 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.7. Operations regulation for region 7

The regional operations team of region 7 follows the shared runbook. Parcel sorting shifts start at 6:00 and the cut-off for same-day dispatch is 17:30. A parcel that stays in a warehouse for more than 19 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 7 is reviewed every 3 weeks, and the capacity plan assumes 22 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 6 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 3 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 5 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.8. Operations regulation for region 8

The regional operations team of region 8 follows the shared runbook. Parcel sorting shifts start at 7:00 and the cut-off for same-day dispatch is 14:30. A parcel that stays in a warehouse for more than 20 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 8 is reviewed every 4 weeks, and the capacity plan assumes 23 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 7 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 4 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 2 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.9. Operations regulation for region 9

The regional operations team of region 9 follows the shared runbook. Parcel sorting shifts start at 5:00 and the cut-off for same-day dispatch is 15:30. A parcel that stays in a warehouse for more than 21 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 9 is reviewed every 2 weeks, and the capacity plan assumes 24 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 8 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 2 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 3 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 5.10. Operations regulation for region 10

The regional operations team of region 10 follows the shared runbook. Parcel sorting shifts start at 6:00 and the cut-off for same-day dispatch is 16:30. A parcel that stays in a warehouse for more than 22 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 10 is reviewed every 3 weeks, and the capacity plan assumes 25 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 4 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 3 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 4 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

## 6. Fulfilment Path

The fulfilment path plans the physical movement of a parcel and talks to the carriers. It is event driven: every service consumes events from Apache Kafka and publishes its results back.

1. **Route Optimizer Worker** (Python 3.12, Google OR-Tools) consumes `shipment.created` and `parcel.scanned` from Kafka. For every parcel it builds the route through the regional warehouses, asks Mapbox for the distances and the travel times, and publishes the plan as `route.planned`. The worker keeps the intermediate matrices in Redis for ten minutes, so that parcels for the same destination region share the Mapbox calls. Re-planning after an exception takes less than two seconds per parcel.
2. **Label Printing Worker** (Python 3.12) consumes `label.requested` from Kafka, buys the shipping label from the Global Carrier API over HTTPS and stores the PDF reference in the Core PostgreSQL database. When the carrier is unavailable the worker retries with exponential backoff for up to one hour.
3. **Billing Service** (Java 21, Spring Boot) calculates the price of every shipment, creates the weekly merchant invoices in the Core PostgreSQL database and charges the merchants through Stripe over HTTPS. Stripe webhooks about failed payments are received by the Billing Service and turn the invoice into the state `overdue`.
4. **Warehouse Scanner Service** (Go 1.22) receives the scan events from the handheld scanners of the Warehouse Operators over gRPC, validates them and publishes `parcel.scanned` to Kafka. Scans are deduplicated by the scanner id and the sequence number, so that a scanner that reconnects does not create double events.
5. **Notification Worker** (Node.js 20) consumes `route.planned` and `delivery.completed` from Kafka and sends the SMS messages to the recipients through Vonage over HTTPS. The worker respects the quiet hours of the recipient and never sends more than three messages per parcel.
6. **Redis** (Redis 7 in a three node cluster) is the distributed cache. It keeps the hot tracking history for the Tracking Service, the Mapbox distance matrices for the Route Optimizer Worker and the API key cache of the gateway.
7. **Core PostgreSQL** (PostgreSQL 16 with streaming replication) is the system of record for shipments, parcels, tracking events, routes and invoices. Connections are pooled with PgBouncer and every service uses its own database role.

## 7. Data Model

The Core PostgreSQL database contains the following tables.

- `warehouses`: `id` (uuid, PK), `code` (text, unique), `region` (text), `address` (text).
- `routes`: `id` (uuid, PK), `planned_at` (timestamptz), `total_distance_km` (numeric), `stops` (jsonb).
- `shipments`: `id` (uuid, PK), `merchant_id` (uuid), `route_id` (uuid, FK to `routes.id`), `destination_address` (text), `status` (text), `created_at` (timestamptz).
- `parcels`: `id` (uuid, PK), `shipment_id` (uuid, FK to `shipments.id`), `warehouse_id` (uuid, FK to `warehouses.id`), `weight_kg` (numeric), `label_ref` (text).
- `tracking_events`: `id` (bigint, PK), `parcel_id` (uuid, FK to `parcels.id`), `event_type` (text), `occurred_at` (timestamptz), `location` (text).
- `invoices`: `id` (uuid, PK), `shipment_id` (uuid, FK to `shipments.id`), `amount` (numeric), `currency` (text), `status` (text), `issued_at` (timestamptz).

One route contains many shipments, a shipment has many parcels and many invoices lines, a parcel has many tracking events and every parcel is located in one warehouse at a time.

## 8. Deployment and Networks

Cargolane runs on three Docker hosts (Ubuntu 24.04) in two data centres. The containers are connected by three networks: `public-net` for the traffic from the Internet to the gateway, `app-net` for the service to service traffic and the Kafka clients, and `data-net` for the access to PostgreSQL and Redis. Only the gateway container is attached to `public-net`.

| Container | Component | Image | Networks | Ports |
|---|---|---|---|---|
| `api-gateway` | Public API Gateway | `kong:3.6` | `public-net`, `app-net` | `443:8443` |
| `shipment-service` | Shipment Service | `cargolane/shipment:2.4` | `app-net`, `data-net` | `8080:8080` |
| `tracking-service` | Tracking Service | `cargolane/tracking:2.4` | `app-net`, `data-net` | `8081:8081` |
| `route-optimizer` | Route Optimizer Worker | `cargolane/optimizer:1.9` | `app-net`, `data-net` | |
| `label-printer` | Label Printing Worker | `cargolane/label:1.3` | `app-net`, `data-net` | |
| `billing-service` | Billing Service | `cargolane/billing:3.1` | `app-net`, `data-net` | `8082:8082` |
| `scanner-service` | Warehouse Scanner Service | `cargolane/scanner:1.6` | `app-net` | `9090:9090` |
| `notification-worker` | Notification Worker | `cargolane/notify:1.2` | `app-net` | |
| `kafka` | Apache Kafka | `apache/kafka:3.7.0` | `app-net` | `9092:9092` |
| `postgres` | Core PostgreSQL | `postgres:16` | `data-net` | `5432:5432` |
| `redis` | Redis | `redis:7` | `data-net` | `6379:6379` |

The volumes `pgdata` (mounted to `postgres` at `/var/lib/postgresql/data`) and `kafkadata` (mounted to `kafka` at `/var/lib/kafka/data`) are stored on the host SSD arrays. The environment variables of the services contain only the names of the settings, for example `DATABASE_URL`, `KAFKA_BROKERS` and `REDIS_URL`; the values come from the secret store.

## 9. Main Scenarios

**Scenario 1: Shipment registration.** The Shipper sends `POST /shipments` to the Public API Gateway, the gateway routes the request to the Shipment Service, the Shipment Service stores the shipment in Core PostgreSQL and publishes `shipment.created` to Kafka, Kafka delivers the event to the Route Optimizer Worker, which asks Mapbox for the travel times and publishes `route.planned`.

**Scenario 2: Parcel scanning.** The Warehouse Operator scans a parcel, the Warehouse Scanner Service validates the scan and publishes `parcel.scanned` to Kafka, the Route Optimizer Worker re-plans the route if the parcel is late, and the Notification Worker sends an SMS to the recipient through Vonage.

**Scenario 3: Tracking.** The Shipper requests `GET /tracking/{id}` at the Public API Gateway, the gateway forwards it to the Tracking Service, the Tracking Service reads the hot history from Redis and falls back to Core PostgreSQL when the cache misses.

## 10. Regional Operating Regulations (part two)

### 10.11. Operations regulation for region 11

The regional operations team of region 11 follows the shared runbook. Parcel sorting shifts start at 7:00 and the cut-off for same-day dispatch is 17:30. A parcel that stays in a warehouse for more than 23 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 11 is reviewed every 4 weeks, and the capacity plan assumes 26 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 5 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 4 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 5 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 10.12. Operations regulation for region 12

The regional operations team of region 12 follows the shared runbook. Parcel sorting shifts start at 5:00 and the cut-off for same-day dispatch is 14:30. A parcel that stays in a warehouse for more than 24 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 12 is reviewed every 2 weeks, and the capacity plan assumes 27 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 6 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 2 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 2 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 10.13. Operations regulation for region 13

The regional operations team of region 13 follows the shared runbook. Parcel sorting shifts start at 6:00 and the cut-off for same-day dispatch is 15:30. A parcel that stays in a warehouse for more than 25 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 13 is reviewed every 3 weeks, and the capacity plan assumes 28 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 7 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 3 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 3 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

### 10.14. Operations regulation for region 14

The regional operations team of region 14 follows the shared runbook. Parcel sorting shifts start at 7:00 and the cut-off for same-day dispatch is 16:30. A parcel that stays in a warehouse for more than 26 hours without a scan event raises an exception ticket for the warehouse operator on duty. Pallet labels are reprinted only by a shift lead and every reprint is logged for the weekly audit. The dock schedule of region 14 is reviewed every 4 weeks, and the capacity plan assumes 29 percent headroom over the peak of the previous season. Damaged goods are photographed, the photographs are attached to the exception ticket and the merchant is informed within 8 hours. Temperature controlled shipments are handled on dedicated lanes, the loggers are read at every hand-over and a deviation of more than 4 degrees blocks the dispatch until a supervisor approves it. Routine maintenance of the conveyor lines is done on 4 nights per month and is announced to the merchants in advance. The regulation is reviewed by the regional manager once per quarter and any change is communicated to the shift leads in writing.

## 11. Non-functional Requirements and Conclusions

The availability target of the public API is 99.95 percent per month. All services write structured logs, the metrics are collected with Prometheus and the alerts are routed to the on-call engineer. Personal data of the recipients is stored only in Core PostgreSQL and is erased 18 months after the delivery. The Public API Gateway is the only component reachable from the Internet. New carriers are integrated as additional label workers that consume `label.requested`, so that the Shipment Service and the Tracking Service stay unchanged. The architecture is deliberately event driven around Apache Kafka: every state change of a parcel is an event, and the Notification Worker, the Route Optimizer Worker and the Billing Service are independent consumers of the same stream.
