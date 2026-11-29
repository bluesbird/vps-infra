# Tracked metrics

What each dashboard metric means, where it comes from and when the dashboards
colour it. All rates and percentiles use Grafana's `$__rate_interval`
(about 2 minutes at the 30-second scrape interval). Setup and queries are in
[README.md](README.md).

## Overview

The Overview dashboard repeats the headline values of the sections below
(VPS CPU, memory and disk `/`; requests, errors, p95 and both DB values per
app) and adds one check of its own:

| Metric | Meaning | Calculation | Orange / red |
| --- | --- | --- | --- |
| Scrape targets down | Prometheus targets whose last scrape failed; anything above 0 means a dashboard is missing data | `count(up == 0)` | – / 1 |

## VPS

Source: node-exporter on the host (`app="vps"`).

| Metric | Meaning | Calculation | Orange / red |
| --- | --- | --- | --- |
| CPU usage | Share of time all CPU cores are busy | 100 − idle share of `node_cpu_seconds_total` | 70 % / 90 % |
| CPU iowait | Share of time cores wait for disk I/O; high values point to a slow or overloaded disk. Shown in the CPU usage graph. | `iowait` share of `node_cpu_seconds_total` | – |
| Memory usage | Memory that cannot be reclaimed; page cache counts as free | 100 × (1 − `MemAvailable` / `MemTotal`) | 70 % / 90 % |
| Memory (used / total) | The same as absolute values in bytes | `MemTotal − MemAvailable`, `MemTotal` | – |
| Disk usage `/` | Used space of the root filesystem | 100 × (1 − `avail` / `size`) of `node_filesystem_*{mountpoint="/"}` | 70 % / 90 % |
| Disk usage by mount point | The same for every ext4, XFS or Btrfs filesystem of the host | As above, per `mountpoint` | – |

## Mnemo

Sources: the Knowledge service (Spring Boot Actuator, `service="knowledge-service"`),
the RAG service (FastAPI instrumentator, `service="rag-service"`) and
postgres-exporter for Mnemo's database (`service="db"`). The app values combine
both services; the Mnemo dashboard also shows them per service and per endpoint.

| Metric | Meaning | Calculation | Orange / red |
| --- | --- | --- | --- |
| Requests | HTTP requests per second handled by the services. Health checks and `/actuator` are not counted. | Rate of `http_server_requests_seconds_count` + `http_requests_total` | – |
| Errors (5xx) | Share of responses with a server error (5xx). Client errors (4xx) are not included. | 5xx rate ÷ total rate × 100 | 1 % / 5 % |
| p95 response time | 95 % of requests finish faster than this, measured inside the service. Chat requests to the AI provider take seconds; note requests take milliseconds. | `histogram_quantile(0.95, …)` over both services' histograms (shared buckets) | 1 s / 3 s |
| DB active connections | PostgreSQL connections executing a statement right now. The idle connections of the Knowledge service's pool are not counted. | `pg_stat_activity_count{state="active"}` in Mnemo's database | – |
| DB connections by state | Active, idle and idle-in-transaction connections; many `idle in transaction` connections hint at transactions left open | `pg_stat_activity_count` by `state` | – |
| DB time per transaction | Average time PostgreSQL spends executing statements per transaction. An approximation, not a percentile; opening connections slightly lowers it. | Rate of `pg_stat_database_active_time_seconds_total` ÷ rate of committed + rolled-back transactions | 0.1 s / 0.5 s |

### AI usage (Groq, both services)

Both services call Groq: the Knowledge service for note summaries (measured by
Spring AI), the RAG service for chat answers (measured in its Groq client). They
use the same metric names, so the panels show both services together and the
shared quota at a glance. Ollama, used only in local development, is excluded.

| Metric | Meaning | Calculation |
| --- | --- | --- |
| AI calls | Chat model calls per minute per service, split by result: `none` = success, `http_429` = quota used up, otherwise the exception name | Rate of `gen_ai_client_operation_seconds_count` by `service`, `error` |
| AI call duration (avg) | Average duration of a chat model call per service | `…_sum` ÷ `…_count` |
| AI tokens | Input and output tokens per hour per service, stacked; the top line is what counts against the Groq quota | Rate of `gen_ai_client_token_usage_total` by `service`, token type |

### Internals

| Metric | Service | Meaning | Calculation |
| --- | --- | --- | --- |
| Outbox events to RabbitMQ | Knowledge | Note events published per minute, and those that failed, were not acknowledged or could not be routed; failed ones stay in the outbox and are retried | Rates of `rabbitmq_*published_total` |
| Dead-letter queue | RAG | Note events the RAG service gave up on. Reconciliation repairs the index, but the queue must be purged once the cause is fixed. Updated every 15 minutes, with each reconciliation | `rag_dead_letter_messages` |
| DB connection pool | Knowledge | Connections of the 10-connection pool in use, and requests waiting for one; waiting above 0 means the pool is too small or queries are slow | `hikaricp_connections_active`, `hikaricp_connections_pending` |
| Warning and error log lines | Knowledge | Log lines per minute at these levels; the Mnemo logs link shows them | Rate of `logback_events_total` |

## Pixle

Sources: the Pixle API (FastAPI instrumentator, `service="api"`) and
postgres-exporter for Pixle's database (`service="db"`). The Pixle dashboard
also shows p95 per endpoint. The static frontend is not measured.

| Metric | Meaning | Calculation | Orange / red |
| --- | --- | --- | --- |
| Requests | HTTP requests per second handled by the API. `/api/health` is not counted. | Rate of `http_requests_total` | – |
| Errors (5xx) | Share of API responses with a server error (5xx). Client errors (4xx) are not included. | 5xx rate ÷ total rate × 100 | 1 % / 5 % |
| p95 response time | 95 % of API requests finish faster than this, measured inside the API | `histogram_quantile(0.95, …)` of `http_request_duration_seconds` | 1 s / 3 s |
| DB active connections | PostgreSQL connections executing a statement right now | `pg_stat_activity_count{state="active"}` in Pixle's database | – |
| DB connections by state | Active, idle and idle-in-transaction connections | `pg_stat_activity_count` by `state` | – |
| DB time per transaction | Average time PostgreSQL spends executing statements per transaction (an approximation, as for Mnemo) | Rate of `pg_stat_database_active_time_seconds_total` ÷ rate of committed + rolled-back transactions | 0.1 s / 0.5 s |

## Reading the values

- **No data** for requests, errors or p95 means there was no traffic in the
  interval. An error rate of 0 % means there was traffic without server errors.
- p95 is interpolated within histogram buckets (10, 25, 50, 100, 250, 500 ms,
  1, 2.5, 5, 10, 30 s), so it is accurate to roughly the bucket size.
- Counters restart at zero when a service restarts; `rate()` accounts for that.
- The gateway (Caddy, Uptime Kuma) has logs but no metrics.
- Six of these metrics also drive e-mail alerts (disk, memory, CPU, targets
  down, 5xx rate, dead letters); see "Alerting" in [README.md](README.md).
