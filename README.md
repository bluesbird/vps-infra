# VPS infrastructure

Configuration as code for a single Contabo VPS that hosts my projects
[**Mnemo**](https://mnemo-hub.duckdns.org) (AI knowledge hub),
[**Pixle**](https://pixle-daily.com) (daily photo-mosaic game) and the
[**Bluesbird**](https://bluesbird.duckdns.org) website. This repository runs everything *around* the apps: the
HTTPS gateway, uptime checks, logs, metrics and alerting, and privacy-friendly
usage analytics. Every push is validated and deployed by GitHub Actions.

| Function | Tools | Reachable at |
| --- | --- | --- |
| HTTPS gateway, automatic TLS | Caddy | Public: app domains |
| Uptime checks and status page | Uptime Kuma | Public: [status page](https://bluesbird-status.duckdns.org/status/default) |
| Central logging | Grafana Alloy, Loki | Grafana, via SSH tunnel |
| Metrics and dashboards | Prometheus, node-exporter, postgres-exporter, Spring Boot Actuator, FastAPI instrumentator | Grafana, via SSH tunnel |
| Alerting | Grafana alert rules, e-mail | Inbox |
| Usage analytics (DAU, MAU, retention) | Umami | Umami, via SSH tunnel |
| CI/CD | GitHub Actions, `deploy.sh` | Every push to `main` |

## Architecture

![Architecture: Caddy routes visitors to the apps; Prometheus, Alloy, Loki and Grafana monitor them; Umami counts visits; GitHub Actions deploys over SSH](docs/assets/architecture.png)

Three independent Compose projects share one Docker network for Caddy:

- **Gateway** (`compose.yaml`, `Caddyfile`): Caddy and Uptime Kuma.
- **Monitoring** (`monitoring/`): logs, metrics, dashboards and alerts.
- **Analytics** (`analytics/`): Umami with its own PostgreSQL.

The apps themselves are deployed from their own repositories.

## What it looks like

**Public status page** (Uptime Kuma): availability of every app and service,
live at [bluesbird-status.duckdns.org/status/default](https://bluesbird-status.duckdns.org/status/default).

<p align="center"><img src="docs/assets/uptime-kuma-status-page.png" alt="Uptime Kuma status page" width="600"></p>

**Metrics** (Grafana): request rate, 5xx rate and p95 response time per
service and endpoint, PostgreSQL connections and query time. Overview, VPS
and Pixle dashboards look alike; the Mnemo dashboard also tracks AI usage
(Groq calls and tokens) and its event pipeline.

![Grafana Mnemo dashboard](docs/assets/grafana-mnemo-metrics.png)

**Logs** (Grafana, Loki): every container's logs in one place, filterable by
app, service, level and text, with levels parsed from JSON and plain-text
formats.

<p align="center"><img src="docs/assets/grafana-logs.png" alt="Grafana logs dashboard" width="720"></p>

**Usage analytics** (Umami): visitors per app without cookies, plus a
retention report for returning users and D7 retention.

<p align="center"><img src="docs/assets/umami-pixle-overview.png" alt="Umami overview for Pixle" width="560"></p>

## Highlights

- **One p95 across Java and Python.** Spring Boot and FastAPI services export
  identical latency buckets, so a single Prometheus query gives an app's p95.
- **Shared AI quota at a glance.** Both Mnemo services report their Groq calls
  and tokens under the same OpenTelemetry metric names, one from Spring AI,
  one from a few lines of Python.
- **No Docker socket in the log collector.** Alloy reads container logs
  through a proxy that only allows `GET` on containers and networks.
- **Admin UIs are not on the internet.** Grafana and Umami are reached by SSH
  tunnel; Caddy forwards only the two Umami tracker endpoints.
- **A test guards the privacy policy.** The website promises no access logs,
  so CI fails if the Caddyfile gains a `log` directive.
- **Dashboards as code.** A Python script generates the Grafana dashboards; a
  test fails if the JSON drifts from it.

## Repository layout

```text
.
├── Caddyfile, compose.yaml   Gateway: Caddy and Uptime Kuma
├── deploy.sh                 Validates, deploys and checks all stacks on the VPS
├── monitoring/               Alloy, Loki, Prometheus, exporters, Grafana (dashboards, alerts)
├── analytics/                Umami and its setup script
├── tests/                    Configuration tests (run in CI)
├── docs/assets/              Screenshots
└── .github/workflows/ci.yml  Validate on every push, deploy on main
```

Details: [monitoring/README.md](monitoring/README.md),
[analytics/README.md](analytics/README.md), [DEPLOYMENT.md](DEPLOYMENT.md).

## Deploy

Pushes to `main` run CI: the `validate` job checks everything, then `deploy`
copies the configuration to `/home/mnemo-agent/vps-infra` over SSH and runs
`deploy.sh`. The script deploys the gateway first and checks Mnemo, Pixle and
the Bluesbird pages over HTTPS, then deploys monitoring and analytics, so a
problem there never blocks the gateway. A failed check fails the run; there
is no automatic rollback (revert the commit instead). One-time setup and
secrets: [DEPLOYMENT.md](DEPLOYMENT.md).

Run the configuration tests locally (needs the Docker Compose CLI, not a
running daemon):

```sh
python3 -m unittest discover -s tests
```

## Gateway reference

| Route | Destination |
| --- | --- |
| `mnemo-hub.duckdns.org` | Mnemo UI on `deploy_proxy`, port 80 |
| `pixle-daily.com/api/*` | Pixle API on host port 18000 |
| `pixle-daily.com/puzzles/*` | `/srv/pixle/puzzles/public`, with `/puzzles/` stripped |
| Other Pixle paths | Pixle frontend on host port 18080 |
| `pixle.duckdns.org`, `www.pixle-daily.com` | Redirect to `pixle-daily.com` |
| `/insights/script.js`, `/insights/api/send` on both app domains | Umami tracker |
| `bluesbird.duckdns.org` | Static files in `/srv/bluesbird/website` |
| `bluesbird-status.duckdns.org` | Uptime Kuma on `deploy_proxy`, port 3001 |

- **Shared network:** `deploy_proxy` (`172.30.0.0/24`) connects Caddy to the
  apps. Caddy has the fixed address `172.30.0.2`, the only one Mnemo's nginx
  trusts for client IPs; other containers get addresses from
  `172.30.0.128/25`. `deploy.sh` creates the network and refuses an
  incompatible one. The network and Caddy's certificate volumes keep their
  historical `deploy_*` names; never remove them when updating an app.
- **Pixle** publishes host ports 18000 and 18080 for Caddy only; keep the
  firewall closed for them. Its deployment publishes puzzle images to
  `/srv/pixle/puzzles/public`.
- **Bluesbird website** files come from the separate `bluesbird-website`
  repository and must exist in `/srv/bluesbird/website` before deploying.
- **Uptime Kuma** cannot report the VPS itself being down; an external free
  check on `https://mnemo-hub.duckdns.org/` covers that. Its data lives in
  `vps-infra_uptime_kuma_data`.

**New host:** install Docker Compose and curl, point the domains to the host,
open ports 80/443, create `/srv/pixle/puzzles/public` and publish the website.
Run `bash deploy.sh` once (it creates the shared network and stops because the
apps are missing), deploy Mnemo and Pixle, then run it again.
