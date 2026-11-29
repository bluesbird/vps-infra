# Logging and monitoring

One Compose project (`vps-logging`) next to the gateway collects the logs and
metrics of the VPS, Mnemo, Pixle and the gateway. Grafana shows both.

- **Logs:** Grafana Alloy reads the container logs from the Docker API and
  pushes them to Grafana Loki. The apps keep writing to stdout/stderr and know
  nothing about Loki.
- **Metrics:** Prometheus scrapes node-exporter (host), one postgres-exporter
  per database, and the apps' own metrics endpoints (Spring Boot Actuator,
  FastAPI instrumentator).

The Compose project keeps its original name `vps-logging`; renaming it would
orphan the existing data volumes.

```text
App containers ──── stdout/stderr ──▶ Docker
                                        │ /var/run/docker.sock (read-only)
                               docker-socket-proxy   GET /containers, /networks only
                                        │ internal network docker-api
                                      Alloy          discovery, parsing, labels
                                        │ internal network loki
                                      Loki  ◀──┐
                                               ├──  Grafana ◀── 127.0.0.1:3000 ◀── SSH tunnel
                                Prometheus  ◀──┘
                                 │  │  │  internal network metrics + the apps' networks
          node-exporter ◀────────┘  │  └────────▶ app metrics endpoints (unpublished ports)
                                    └──▶ postgres-exporter-mnemo / -pixle ──▶ db (role `monitoring`)
```

| Service | Image | Purpose |
| --- | --- | --- |
| `docker-socket-proxy` | `tecnativa/docker-socket-proxy` | Read-only Docker API for Alloy; every non-GET request and all other API sections are refused |
| `alloy` | `grafana/alloy` | Discovers the app containers, tails their logs, parses levels and pushes to Loki |
| `loki` | `grafana/loki` | Stores logs on the filesystem with 30-day retention |
| `prometheus` | `prom/prometheus` | Scrapes metrics every 30 s and keeps them for 15 days (at most 2 GB) |
| `node-exporter` | `prom/node-exporter` | Host CPU, memory and filesystems only |
| `postgres-exporter-mnemo`, `postgres-exporter-pixle` | `prometheuscommunity/postgres-exporter` | Connections and statement time of each database |
| `grafana` | `grafana/grafana` | UI with provisioned Loki and Prometheus datasources and dashboards |

None of them is reachable from the internet. Only Grafana has a published
port, on the VPS loopback interface. The stack's own networks are `internal`
(no route out); Prometheus and the PostgreSQL exporters also join the apps'
default networks to reach their targets.

## What is collected: logs

Every container of three Compose projects, selected by their Docker label
`com.docker.compose.project`:

| `app` label | Compose project | Services today |
| --- | --- | --- |
| `mnemo` | `deploy` | `knowledge-service`, `rag-service`, `ui`, `db`, `rabbitmq`, one-shot `starter-data` |
| `pixle` | `pixle` | `api`, `frontend`, `db` |
| `gateway` | `vps-infra` | `caddy`, `uptime-kuma` |

New services in these projects are picked up automatically within 15 seconds.
Other containers, including this stack, are not collected.

The gateway's Caddy has no access logging. Its logs are operational messages
(start-up, configuration, TLS certificates, errors), not visitor requests. The
Bluesbird website therefore has no request logs, as its privacy policy states.
A test in `tests/test_config.py` fails if a `log` directive is added to the
Caddyfile; update the privacy policy before changing that.

Each line gets these labels:

| Label | Value |
| --- | --- |
| `app` | `mnemo`, `pixle` or `gateway` |
| `service` | Compose service name, e.g. `knowledge-service` |
| `environment` | `production` |
| `level` | `trace`, `debug`, `info`, `warn`, `error`, `critical` or `unknown` |

Details that would create too many label values are stored as Loki
*structured metadata*. They can be filtered on, but don't create new streams:
`container`, `stream` (stdout/stderr), `logger`, `component`, `thread`,
`error_type` and `http_status`.

The log line itself is stored unchanged, so JSON lines can be parsed with
`| json` at query time. Alloy derives `level` from the line format, not from
the service name:

| Format | Used by | Level from |
| --- | --- | --- |
| Spring Boot ECS JSON | Mnemo Knowledge service | `log.level` (`logger`, `thread`, `error_type` too) |
| Flat JSON | Mnemo RAG service, Caddy (gateway, Pixle frontend) | `level` (`logger` too) |
| Uvicorn `INFO:     ...` | Mnemo RAG service, Pixle API | Prefix |
| nginx access / error log | Mnemo UI | HTTP status (5xx error, 4xx warn) / `[error]` |
| PostgreSQL `... [32] LOG:  ...` | Mnemo and Pixle databases | Severity (`LOG` becomes `info`) |
| RabbitMQ `... [info] <0.1.0> ...` | Mnemo RabbitMQ | Severity |
| Uptime Kuma `... [MONITOR] INFO: ...` | Gateway | Severity (`component` too) |

Colour codes are stripped from all lines. Two kinds of lines are dropped
before storage: Docker health probes, which come from loopback inside the
container (the Mnemo UI's `wget` probe of `/`, and the `/api/v1/health` and
`/api/health` probes of the Mnemo RAG service and the Pixle API), and lines
older than seven days, which Loki would reject anyway. Health checks from
outside the container, such as Uptime Kuma's or the deploy script's, are kept.

## What is collected: metrics

[METRICS.md](METRICS.md) describes every dashboard metric per app.

| Area | Metric | Source |
| --- | --- | --- |
| VPS | CPU, memory, disk usage | node-exporter (`cpu`, `meminfo`, `filesystem` collectors only) |
| Mnemo, Pixle | Request rate, error rate (5xx), p95 response time | The apps' framework integrations, see below |
| Mnemo, Pixle | PostgreSQL active connections | postgres-exporter, `pg_stat_activity` |
| Mnemo, Pixle | PostgreSQL time per transaction | postgres-exporter, `pg_stat_database` |

Prometheus labels every target with `app` and `service`, the same values the
logs use. Scrape targets are listed in `prometheus/prometheus.yml`:

| Job | Target | Endpoint |
| --- | --- | --- |
| `node` | `node-exporter:9100` | `/metrics` |
| `mnemo-knowledge-service` | `deploy-knowledge-service-1:8080` | `/actuator/prometheus` (Spring Boot Actuator, Micrometer) |
| `mnemo-rag-service` | `deploy-rag-service-1:9000` | `/metrics` (prometheus-fastapi-instrumentator) |
| `pixle-api` | `pixle-api-1:9000` | `/metrics` (prometheus-fastapi-instrumentator) |
| `postgres` | `postgres-exporter-mnemo:9187`, `postgres-exporter-pixle:9187` | `/metrics` |

**App integrations.** These live in the app repositories and deploy with them:

- Mnemo Knowledge service: `spring-boot-starter-actuator` and
  `micrometer-registry-prometheus`; only `health` and `prometheus` are exposed.
  nginx only proxies `/api/`, so `/actuator` is not public.
- Mnemo RAG service and Pixle API: `prometheus-fastapi-instrumentator`,
  enabled by `RAG_METRICS_PORT` / `METRICS_PORT` (both 9000 in the deployment
  Compose files). Metrics are served on that separate port, which is not
  published, because the app ports are reachable through nginx or the host.
  Health endpoints are not counted. Unknown paths are grouped as
  `handler="none"`, so scanners cannot create new series.
- All three use the same latency buckets (10 ms … 30 s). That is why one query
  can compute an app's p95 across Spring and FastAPI services.

**Databases.** Each exporter logs in to its database's `postgres` database as
the role `monitoring`, a member of `pg_monitor` without write access.
`deploy.sh` creates the role and sets its password from `monitoring/.env` on
every deployment, using `docker exec` with the database container's own
superuser. Only the `stat_activity` and `stat_database` collectors run.

"Time per transaction" is `active_time / (xact_commit + xact_rollback)` of
the app's databases: the average time PostgreSQL spends executing statements
per transaction. It needs no extension or database restart. It is an
approximation: opening a connection also counts as transactions, which matters
little because both apps use connection pools. It is an average, not a p95;
per-query percentiles would need `pg_stat_statements`.

**Dashboards.** All five dashboards (Logs and the four below) are in the folder
**VPS**, carry the tag `vps` and share a link bar that keeps the time range.
Mnemo and Pixle also link to the Logs dashboard filtered to their app, so a
peak in errors leads straight to the log lines of that time. The four metrics
dashboards are generated: edit `grafana/generate_dashboards.py` and run it
with `python3`; a test fails if the JSON is out of date.

| Dashboard | Content |
| --- | --- |
| Overview | VPS CPU/memory/disk, failed scrape targets, and per app: requests, error rate, p95, DB active connections, DB time per transaction |
| VPS | CPU (with iowait), memory, disk usage per filesystem |
| Mnemo | The app metrics in total and per service, p95 per endpoint, DB connections by state, DB time per transaction |
| Pixle | The same for the Pixle API |

The error rate shows 0 % while there are no 5xx responses, and no data while
there is no traffic at all.

## Deploy

`deploy.sh` deploys this stack after the gateway and its HTTPS checks pass, so
a problem here never blocks the gateway. The GitHub workflow copies the
`monitoring/` directory with the rest of the configuration. On every deployment
the script:

1. Adds missing passwords to `monitoring/.env` (mode 600): the Grafana admin
   password and one password per database exporter. Existing values are kept.
   This file never leaves the VPS.
2. Checks that the networks `deploy_default` and `pixle_default` exist; they
   are created by the Mnemo and Pixle deployments.
3. Validates the Compose file, the Loki configuration (`loki -verify-config`),
   the Alloy configuration (`alloy validate`) and the Prometheus configuration
   (`promtool check config`), using the images pinned in `compose.yaml`.
4. Creates or updates the `monitoring` role in `deploy-db-1` and `pixle-db-1`.
   A database that is not running is skipped with a warning.
5. Starts the stack and restarts Loki, Alloy, Prometheus and Grafana. The
   copied configuration files are new files, so the restart makes the
   containers load them.
6. Waits until all healthchecks pass and Grafana can reach Loki and
   Prometheus. Then it prints a warning, without failing, for each Prometheus
   target that is down and each app without logs from the last six hours.

The app metrics endpoints arrive with the next Mnemo and Pixle deployments.
Until then their targets are reported as down; the host and database metrics
work right away.

For a manual deployment, copy the repository files to
`/home/mnemo-agent/vps-infra` and run `bash deploy.sh` (see the
[main README](../README.md)). To manage only this stack, run these from
`/home/mnemo-agent/vps-infra/monitoring`:

```sh
docker compose up -d --wait        # start or update
docker compose ps                  # status and health
docker compose logs --tail 100 alloy loki prometheus
docker compose restart alloy       # reload a changed config.alloy
docker compose restart prometheus  # reload a changed prometheus.yml
```

## Configuration

| File | Content |
| --- | --- |
| `compose.yaml` | Services, pinned image versions, networks, volumes, memory limits |
| `alloy/config.alloy` | Log collection: container selection, parsing, labels |
| `loki/loki.yaml` | Log storage, retention, ingestion limits |
| `prometheus/prometheus.yml` | Scrape targets and interval |
| `grafana/provisioning/` | Loki (`uid: loki`) and Prometheus (`uid: prometheus`) datasources, dashboard provider |
| `grafana/provisioning/alerting/` | Alert rules and the e-mail contact point, see [Alerting](#alerting) |
| `grafana/dashboards/` | Logs, Overview, VPS, Mnemo and Pixle dashboards (read-only in the UI) |
| `grafana/generate_dashboards.py` | Source of the four metrics dashboards |
| `monitoring/.env` on the VPS only | Private settings, see below |

Variables in `monitoring/.env`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GRAFANA_ADMIN_PASSWORD` | generated | Initial password of the Grafana `admin` user |
| `MNEMO_PG_MONITOR_PASSWORD` | generated | Password of the `monitoring` role in Mnemo's database |
| `PIXLE_PG_MONITOR_PASSWORD` | generated | Password of the `monitoring` role in Pixle's database |
| `MNEMO_COMPOSE_PROJECT` | `deploy` | Compose project collected as `app="mnemo"` |
| `PIXLE_COMPOSE_PROJECT` | `pixle` | Compose project collected as `app="pixle"` |
| `GATEWAY_COMPOSE_PROJECT` | `vps-infra` | Compose project collected as `app="gateway"` |
| `LOG_ENVIRONMENT` | `production` | Value of the `environment` label |
| `ALERT_EMAIL` | none | Recipient of alert e-mails |
| `SMTP_HOST` | none | SMTP server as `host:port`, e.g. `smtp.gmail.com:587` |
| `SMTP_USER`, `SMTP_PASSWORD` | none | SMTP login |
| `SMTP_FROM` | `SMTP_USER` | Sender address |

The Prometheus targets use the apps' container names (`deploy-…-1`,
`pixle-…-1`) and the exporters connect to the service `db`. Update
`prometheus/prometheus.yml` if a Compose project is renamed.

Grafana stores the admin password in its database on first start. Changing
`GRAFANA_ADMIN_PASSWORD` later has no effect; reset it instead:

```sh
docker compose exec grafana grafana cli admin reset-admin-password '<new password>'
```

**Retention.** Loki keeps logs for 30 days (`retention_period: 720h`). The
compactor deletes older data every 10 minutes, with a 2-hour delay. To change
it, edit `retention_period` and `max_query_lookback` together. Prometheus keeps
metrics for 15 days or 2 GB, whichever is reached first (flags in
`compose.yaml`).

**Storage.** Data lives in named volumes: `vps-logging_loki_data` (logs),
`vps-logging_alloy_data` (read positions, so a restart neither loses nor
re-sends logs), `vps-logging_prometheus_data` (metrics) and
`vps-logging_grafana_data` (users, preferences). Check the size with
`docker system df -v | grep vps-logging`. `docker compose down` keeps them;
only `down --volumes` deletes the stored data.

**Resources.** Memory limits are 1 GiB for Loki, 512 MiB each for Prometheus
and Grafana, 256 MiB for Alloy and 64 MiB each for the proxy and the three
exporters. Prometheus scrapes every 30 seconds, and the exporters run only the
collectors the dashboards need. The stack's own container logs are capped at
3 × 10 MB each.

## Alerting

Grafana evaluates six rules every minute and e-mails you when one fires and
when it resolves. Still-firing alerts are e-mailed again every 12 hours.
Alerts with the same name and app arrive in one e-mail.

| Rule | Fires when | Severity |
| --- | --- | --- |
| VPS disk almost full | `/` is more than 85 % full for 10 minutes | critical |
| VPS memory high | Memory usage above 90 % for 15 minutes | warning |
| VPS CPU high | CPU usage above 90 % for 15 minutes | warning |
| Metrics target down | A Prometheus target (app, exporter) cannot be scraped for 5 minutes; this is how a crashed app shows up | critical |
| App 5xx error rate high | More than 5 % of an app's requests fail with 5xx over 10 minutes, with at least 10 requests | warning |
| Mnemo dead letters | The RAG service's dead-letter queue holds messages | warning |

**Set up e-mail** once, on the VPS:

1. Add the settings to `/home/mnemo-agent/vps-infra/monitoring/.env`. For Gmail,
   create an app password (Google account → Security → 2-Step Verification
   → App passwords):

   ```sh
   ALERT_EMAIL=you@example.com
   SMTP_HOST=smtp.gmail.com:587
   SMTP_USER=you@gmail.com
   SMTP_PASSWORD=<app password>
   ```

2. Run `bash deploy.sh` again, or `docker compose up -d grafana` in `monitoring/`.
3. Test it: **Alerting → Contact points → email → Test**.

Without these settings Grafana still evaluates the rules and lists firing
alerts under **Alerting → Alert rules**; `deploy.sh` prints a warning for
each missing value. The rules are provisioned from files and cannot be edited
in the UI; change `grafana/provisioning/alerting/rules.yaml` instead. To mute
an alert temporarily, create a silence under **Alerting → Silences**.

## Access Grafana

Grafana listens on `127.0.0.1:3000` on the VPS. Open an SSH tunnel from your
machine with your usual SSH key:

```sh
ssh -N -L 3000:127.0.0.1:3000 mnemo-agent@<vps-host>
```

Then open <http://localhost:3000> and log in as `admin`. To show the
password (`GRAFANA_ADMIN_PASSWORD=...`):

```sh
ssh mnemo-agent@<vps-host> cat vps-infra/monitoring/.env
```

Sign-up and anonymous access are disabled. Create personal accounts under
**Administration → Users** if more people need access.

## Search logs

- **Dashboards → VPS → Logs** shows log volume by level, errors per service
  and the log lines. Filter by app, service, level and a case-insensitive text
  or regex.
- **Drilldown → Logs** browses services and levels and groups recurring
  messages into patterns, without writing queries.
- **Explore** (datasource *Loki*) is for LogQL queries:

```logql
# Everything from one service
{app="mnemo", service="knowledge-service"}
{app="pixle", service="api"}

# Errors and critical lines across all apps
{level=~"error|critical"}

# Text search, case-insensitive
{app="mnemo"} |~ "(?i)outbox"

# JSON fields of the Knowledge service
{service="knowledge-service"} | json | log_logger =~ ".*NoteService"

# Structured metadata
{service="rag-service"} | logger = "app.services.periodic_reconciler"
{app="mnemo", service="ui"} | http_status =~ "5.."
{app="gateway", service="caddy"} | logger =~ "tls.*"
{app="gateway", service="uptime-kuma", level="warn"}

# Error rate per app and service in 5-minute windows
sum by (app, service) (count_over_time({level="error"}[5m]))
```

Service names such as `db` and `api` repeat across apps; add `app` to the
selector to tell them apart.

Within a query, `| json` turns JSON keys into fields, with dots replaced by
underscores (`log.logger` becomes `log_logger`). Adding
`| line_format "{{.message}}"` after it shows only the message.

## Explore metrics

Start with **Dashboards → VPS → Overview**; its links lead to the VPS, Mnemo
and Pixle dashboards. For your own queries use **Explore** with the
datasource *Prometheus*:

```promql
# Requests per second of one service
sum(rate(http_server_requests_seconds_count{service="knowledge-service", uri!~"/actuator.*"}[5m]))
sum(rate(http_requests_total{app="pixle"}[5m]))

# Slowest endpoints of the RAG service (p95)
histogram_quantile(0.95, sum by (le, handler) (rate(http_request_duration_seconds_bucket{service="rag-service"}[5m])))

# Connections per database and state
sum by (app, datname, state) (pg_stat_activity_count{datname!~"postgres|template.*"})

# Which targets are down
up == 0
```

Spring labels the endpoint `uri` and the status as a number (`500`); the
FastAPI instrumentator uses `handler` and status classes (`5xx`).

## Security notes

- Alloy never sees the Docker socket. The proxy mounts it read-only and only
  allows `GET` on container and network endpoints, so a compromised Alloy
  cannot start, stop or exec into containers.
- Every container runs with `no-new-privileges` and all Linux capabilities
  dropped, and all but Grafana have read-only root filesystems. Everything
  except the socket proxy runs as a non-root user.
- node-exporter sees the host's root filesystem read-only, as user `nobody`,
  without the host's network or process namespace.
- The database exporters use a role that can read statistics but not change
  data. Its passwords are generated per VPS and stay in `monitoring/.env`.
- The app metrics endpoints are not published and not proxied by nginx or
  Caddy. Prometheus reaches them over the apps' internal networks.
- Grafana has no Caddy route. Keep it that way, or put authentication in front
  of it before exposing it: logs can contain note titles, questions and
  client IPs.
- Usage reporting and update checks are disabled in Loki, Alloy and Grafana.
- Logs carry what the apps write. They must not log secrets, because these
  would be kept for 30 days.
- Pixle's API is also reachable directly on host port 18000, so its logs can
  contain the IPs of scanners that hit that port. Requests through Caddy show
  an internal Docker address instead of the visitor's IP.

## Limitations

- `starter-data` runs for a few seconds per deployment. Alloy may miss it if it
  ends before the next discovery (15 s). Its output remains available with
  `docker compose ... logs starter-data` in the Mnemo checkout.
- While Alloy or Loki is down, logs stay in Docker. After a restart Alloy
  resumes from its saved position. A container removed in the meantime loses
  its unread lines.
- The first start backfills at most seven days of each container's Docker log.
- This stack does not change the Docker log rotation of the app containers.
- Metrics of a request are recorded when it finishes, and counters restart at
  zero when an app restarts (`rate()` handles that).
- The stack needs the Mnemo and Pixle networks; deploy both apps first on a new
  host.
- Alerts are only as available as Grafana itself: if the VPS is down, no
  alert e-mail is sent. The external uptime check on `mnemo-hub.duckdns.org`
  (see the main README) covers that case.

## Adding another application

**Logs:** copy one `discovery.docker` / `loki.source.docker` pair in
`alloy/config.alloy`, give it the application's Compose project filter and its
own `app` label, and forward it to `loki.process.apps.receiver`. Add the
project variable to `compose.yaml`, the app to the log check at the end of
`deploy.sh`, and a parsing stage if its log format is new. Keep existing
component names unchanged: Alloy stores read positions per component, and a
renamed component reads its containers' logs from the start again.

**Metrics:** enable its framework's Prometheus integration on an unpublished
port, add its network to the `prometheus` service and a scrape job with `app`
and `service` labels to `prometheus/prometheus.yml`. For its database, add an
exporter like `postgres-exporter-pixle` and an `ensure_monitoring_role` call in
`deploy.sh`.
