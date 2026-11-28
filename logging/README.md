# Centralized logging

Grafana Alloy reads the container logs of Mnemo, Pixle and the gateway from the
Docker API and pushes them to Grafana Loki. Grafana is used to search them. The
stack is a separate Compose project (`vps-logging`) next to the gateway. No
application is changed: they keep writing to stdout/stderr and know nothing
about Loki.

```text
App containers ──── stdout/stderr ──▶ Docker
                                        │ /var/run/docker.sock (read-only)
                               docker-socket-proxy   GET /containers, /networks only
                                        │ internal network docker-api
                                      Alloy          discovery, parsing, labels
                                        │ internal network loki
                                      Loki  ◀──────  Grafana ◀── 127.0.0.1:3000 ◀── SSH tunnel
```

| Service | Image | Purpose |
| --- | --- | --- |
| `docker-socket-proxy` | `tecnativa/docker-socket-proxy` | Read-only Docker API for Alloy; every non-GET request and all other API sections are refused |
| `alloy` | `grafana/alloy` | Discovers the app containers, tails their logs, parses levels and pushes to Loki |
| `loki` | `grafana/loki` | Stores logs on the filesystem with 30-day retention |
| `grafana` | `grafana/grafana` | UI with a provisioned Loki datasource and a "Logs" dashboard |

None of them is reachable from the internet. Loki and Alloy have no published
ports, and their networks are `internal` (they have no route out). Grafana
listens on the VPS loopback interface only.

## What is collected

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

## Deploy

`deploy.sh` deploys this stack after the gateway and its HTTPS checks pass, so
a logging problem never blocks the gateway. The GitHub workflow copies the
`logging/` directory with the rest of the configuration. On every deployment
the script:

1. On the first deployment, creates `logging/.env` with a random Grafana admin
   password (mode 600). This file never leaves the VPS. Later deployments keep
   it.
2. Validates the Compose file, the Loki configuration
   (`loki -verify-config`) and the Alloy configuration (`alloy validate`).
   It uses the images pinned in `compose.yaml`.
3. Starts the stack and restarts Loki, Alloy and Grafana. The copied
   configuration files are new files, so the restart makes the containers load
   them.
4. Waits until all four healthchecks pass and Grafana can reach Loki. For each
   app without logs in Loki from the last six hours, the script prints a
   warning without failing.

For a manual deployment, copy the repository files to
`/home/mnemo-agent/vps-infra` and run `bash deploy.sh` (see the
[main README](../README.md)). To manage only the logging stack, run these
from `/home/mnemo-agent/vps-infra/logging`:

```sh
docker compose up -d --wait   # start or update
docker compose ps             # status and health
docker compose logs --tail 100 alloy loki
docker compose restart alloy  # reload a changed config.alloy
```

## Configuration

| File | Content |
| --- | --- |
| `compose.yaml` | Services, pinned image versions, networks, volumes, memory limits |
| `alloy/config.alloy` | Container selection, parsing, labels |
| `loki/loki.yaml` | Storage, retention, ingestion limits |
| `grafana/provisioning/` | Loki datasource (`uid: loki`) and dashboard provider |
| `grafana/dashboards/` | The "Logs" dashboard (read-only in the UI) |
| `logging/.env` on the VPS only | Private settings, see below |

Variables in `logging/.env`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GRAFANA_ADMIN_PASSWORD` | generated | Initial password of the Grafana `admin` user |
| `MNEMO_COMPOSE_PROJECT` | `deploy` | Compose project collected as `app="mnemo"` |
| `PIXLE_COMPOSE_PROJECT` | `pixle` | Compose project collected as `app="pixle"` |
| `GATEWAY_COMPOSE_PROJECT` | `vps-infra` | Compose project collected as `app="gateway"` |
| `LOG_ENVIRONMENT` | `production` | Value of the `environment` label |

Grafana stores the admin password in its database on first start. Changing
`GRAFANA_ADMIN_PASSWORD` later has no effect; reset it instead:

```sh
docker compose exec grafana grafana cli admin reset-admin-password '<new password>'
```

**Retention.** Loki keeps logs for 30 days (`retention_period: 720h`). The
compactor deletes older data every 10 minutes, with a 2-hour delay. To change
retention, edit `retention_period` and `max_query_lookback` together.

**Storage.** Data lives in named volumes: `vps-logging_loki_data` (logs),
`vps-logging_alloy_data` (read positions, so a restart neither loses nor
re-sends logs) and `vps-logging_grafana_data` (users, preferences). Check the
size with `docker system df -v | grep vps-logging`. `docker compose down`
keeps them; only `down --volumes` deletes the stored logs.

**Resources.** Memory limits are 1 GiB for Loki, 512 MiB for Grafana, 256 MiB
for Alloy and 64 MiB for the proxy. The stack's own container logs are capped
at 3 × 10 MB each.

## Access Grafana

Grafana listens on `127.0.0.1:3000` on the VPS. Open an SSH tunnel from your
machine with your usual SSH key:

```sh
ssh -N -L 3000:127.0.0.1:3000 mnemo-agent@<vps-host>
```

Then open <http://localhost:3000> and log in as `admin`. To show the
password (`GRAFANA_ADMIN_PASSWORD=...`):

```sh
ssh mnemo-agent@<vps-host> cat vps-infra/logging/.env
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

## Security notes

- Alloy never sees the Docker socket. The proxy mounts it read-only and only
  allows `GET` on container and network endpoints, so a compromised Alloy
  cannot start, stop or exec into containers.
- Every container runs with `no-new-privileges` and all Linux capabilities
  dropped. Loki, Alloy and the proxy have read-only root filesystems. Loki,
  Alloy and Grafana run as non-root users.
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

## Adding another application

Copy one `discovery.docker` / `loki.source.docker` pair in
`alloy/config.alloy`, give it the application's Compose project filter and its
own `app` label, and forward it to `loki.process.apps.receiver`. Add the
project variable to `compose.yaml`, the app to the check at the end of
`deploy.sh`, and a parsing stage if its log format is new. Keep existing
component names unchanged: Alloy stores read positions per component, and a
renamed component reads its containers' logs from the start again. Neither the
application nor Loki needs any change.
