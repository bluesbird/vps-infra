# Centralized logging

Grafana Alloy reads the logs of all Mnemo containers from the Docker API and
pushes them to Grafana Loki. Grafana is used to search them. The stack is a
separate Compose project (`vps-logging`) next to the gateway. Mnemo is not
changed: it keeps writing to stdout/stderr and knows nothing about Loki.

```text
Mnemo containers ── stdout/stderr ──▶ Docker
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
| `alloy` | `grafana/alloy` | Discovers Mnemo containers, tails their logs, parses levels and pushes to Loki |
| `loki` | `grafana/loki` | Stores logs on the filesystem with 30-day retention |
| `grafana` | `grafana/grafana` | UI with a provisioned Loki datasource and a "Mnemo logs" dashboard |

None of them is reachable from the internet. Loki and Alloy have no published
ports, and their networks are `internal` (they have no route out). Grafana
listens on the VPS loopback interface only.

## What is collected

Every container of Mnemo's Compose project, selected by the Docker label
`com.docker.compose.project=deploy`. Today these are `knowledge-service`,
`rag-service`, `ui`, `db`, `rabbitmq` and the one-shot `starter-data` job.
New Mnemo services are picked up automatically within 15 seconds. Containers of
other projects (Pixle, the gateway, this stack) are not collected.

Each line gets these labels:

| Label | Value |
| --- | --- |
| `app` | `mnemo` |
| `service` | Compose service name, e.g. `knowledge-service` |
| `environment` | `production` |
| `level` | `trace`, `debug`, `info`, `warn`, `error`, `critical` or `unknown` |

Details that would create too many label values are stored as Loki
*structured metadata*. They can be filtered on, but don't create new streams:
`container`, `stream` (stdout/stderr), `logger`, `thread`, `error_type` and
`http_status`.

The log line itself is stored unchanged, so JSON lines can be parsed with
`| json` at query time. Alloy derives `level` from:

| Source | Format | Level from |
| --- | --- | --- |
| Knowledge service | Spring Boot ECS JSON | `log.level` (`logger`, `thread`, `error_type` too) |
| RAG service | JSON (`RAG_LOG_FORMAT=json`) | `level` (`logger` too) |
| RAG service (uvicorn) | `INFO:     ...` | Prefix |
| UI (nginx) | Access log / error log | HTTP status (5xx error, 4xx warn) / `[error]` |
| PostgreSQL | `... [32] LOG:  ...` | Severity (`LOG` becomes `info`) |
| RabbitMQ | `... [info] <0.1.0> ...` | Severity (colour codes are stripped) |

Two kinds of lines are dropped before storage: Docker health probes, which
come from loopback inside the container (the UI's `wget` probe of `/` and the
RAG service's `/api/v1/health` probe), and lines older than seven days, which
Loki would reject anyway. Health checks from outside the container, such as
Uptime Kuma's or the deploy script's, are kept.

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
4. Waits until all four healthchecks pass and Grafana can reach Loki. If Loki
   has no Mnemo logs from the last six hours, the script prints a warning
   without failing.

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
| `grafana/dashboards/` | The "Mnemo logs" dashboard (read-only in the UI) |
| `logging/.env` on the VPS only | Private settings, see below |

Variables in `logging/.env`:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GRAFANA_ADMIN_PASSWORD` | generated | Initial password of the Grafana `admin` user |
| `MNEMO_COMPOSE_PROJECT` | `deploy` | Compose project whose containers are collected |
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

Then open <http://localhost:3000> and log in as `admin`. To read the
password on the VPS:

```sh
sed -n 's/^GRAFANA_ADMIN_PASSWORD=//p' /home/mnemo-agent/vps-infra/logging/.env
```

Sign-up and anonymous access are disabled. Create personal accounts under
**Administration → Users** if more people need access.

## Search logs

- **Dashboards → Mnemo → Mnemo logs** shows log volume by level, errors per
  service and the log lines. Filter by service, level and a case-insensitive
  text or regex.
- **Drilldown → Logs** browses services and levels and groups recurring
  messages into patterns, without writing queries.
- **Explore** (datasource *Loki*) is for LogQL queries:

```logql
# Everything from one service
{app="mnemo", service="knowledge-service"}

# Errors and critical lines across Mnemo
{app="mnemo", level=~"error|critical"}

# Text search, case-insensitive
{app="mnemo"} |~ "(?i)outbox"

# JSON fields of the Knowledge service
{service="knowledge-service"} | json | log_logger =~ ".*NoteService"

# Structured metadata
{service="rag-service"} | logger = "app.services.periodic_reconciler"
{service="ui"} | http_status =~ "5.."

# Error rate per service in 5-minute windows
sum by (service) (count_over_time({app="mnemo", level="error"}[5m]))
```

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
- Logs carry what Mnemo writes. Mnemo must not log secrets, because they would
  be kept for 30 days.

## Limitations

- `starter-data` runs for a few seconds per deployment. Alloy may miss it if it
  ends before the next discovery (15 s). Its output remains available with
  `docker compose ... logs starter-data` in the Mnemo checkout.
- While Alloy or Loki is down, logs stay in Docker. After a restart Alloy
  resumes from its saved position. A container removed in the meantime loses
  its unread lines.
- The first start backfills at most seven days of each container's Docker log.
- This stack does not change the Docker log rotation of the Mnemo containers.

## Adding another application

Add a second `discovery.docker` / `loki.source.docker` pair to
`alloy/config.alloy` with that application's Compose project filter and its own
`app` label, and forward it to `loki.process.mnemo.receiver` or to a separate
`loki.process` block. Neither the application nor Loki needs any change.
