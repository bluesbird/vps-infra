# VPS gateway

Caddy routes HTTPS traffic to Mnemo, Pixle, and the static Bluesbird website.
This stack owns ports 80/443 and TLS certificate storage. It does not build,
start, or update the applications or website.

| Route | Destination |
| --- | --- |
| `mnemo-hub.duckdns.org` | Mnemo UI on `deploy_proxy`, port 80 |
| `bluesbird.duckdns.org` | Static files in `/srv/bluesbird/website` |
| `pixle.duckdns.org/api/*` | Pixle API on host port 18000 |
| `pixle.duckdns.org/puzzles/*` | `/srv/pixle/puzzles/public`, with `/puzzles/` stripped |
| Other Pixle paths | Pixle frontend on host port 18080 |
| `bluesbird-status.duckdns.org` | Uptime Kuma on `deploy_proxy`, port 3001 |

## Deploy

`.github/workflows/ci.yml` validates every push and pull request. On `main`
its **Deploy to VPS** job then connects to the VPS over SSH, copies the reviewed
configuration into `/home/mnemo-agent/vps-infra`, and runs `deploy.sh`. The
website files themselves remain deployed from the `bluesbird-website`
repository.

For manual deployment, copy the changed `Caddyfile`, `compose.yaml`,
`deploy.sh`, and `monitoring/` into `/home/mnemo-agent/vps-infra` and run:

```sh
bash deploy.sh
```

Until a Git remote is configured, copy the changed files into that directory
and run `bash deploy.sh`. Never copy private keys or certificate data into Git.

Before running the gateway deployment, publish the static
[`bluesbird-website`](https://github.com/bluesbird/bluesbird-website) files to
`/srv/bluesbird/website` as described in that repository's README. The
deployment script rejects a missing `index.html`.

The script validates the configuration, starts Caddy and Uptime Kuma, and
checks Mnemo, Pixle, and all Bluesbird legal pages over HTTPS. It then starts
the monitoring stack (see below). Both apps must already be running and the
website must be published. A failed check returns a nonzero exit status;
inspect `docker compose logs --tail 100 caddy`. There is no automatic rollback.

## Automatic deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) for VPS, SSH key, GitHub environment, secret,
rollback, and troubleshooting setup. The workflow never copies secrets into Git.

Mnemo joins the external `deploy_proxy` network. Caddy uses `172.30.0.2`;
Mnemo's Nginx trusts only that address for client-IP forwarding. Dynamic
addresses come from `172.30.0.128/25`, which excludes Caddy's address.
`deploy.sh` creates the network if absent and rejects an incompatible network.
Neither application's deployment should create or remove it.

Pixle continues to use host ports 18000 and 18080. Keep the host/provider
firewall restrictive; those ports are for the gateway, not direct public use.
Pixle's deployment publishes images into `/srv/pixle/puzzles/public`.
The Pixle deployment user must own that directory. It must not be a directory
inside either application checkout.

The external network and volumes retain their historical `deploy_*` names
to reuse the existing network and certificates. They are no longer managed
by Mnemo. Do not remove `deploy_caddy_data`, `deploy_caddy_config`, or
`deploy_proxy` when updating an app.

## First setup on another host

Install Docker Compose and curl, point all three domains to the host, and
permit inbound ports 80/443. Create `/srv/pixle/puzzles/public` with ownership
for the Pixle deployment user and publish the Bluesbird site to
`/srv/bluesbird/website`. Run `bash deploy.sh` once to create the network and
volumes, then deploy the apps and run it again to pass the HTTPS checks. Do not
run a second gateway on ports 80/443.

## Checks

```sh
python3 -m unittest discover -s tests
```

The configuration checks require the Docker Compose CLI, but not a running
Docker daemon. The CI workflow also validates the Caddyfile with Caddy.

## Uptime monitoring

Uptime Kuma runs next to Caddy at `https://bluesbird-status.duckdns.org` and
checks the public URLs. Create the admin account right after the first deploy,
before anyone else can, and turn on 2FA. Its data lives in the
`vps-infra_uptime_kuma_data` volume.

Because Kuma runs on the same VPS, it cannot report the VPS itself being down.
An external free check on `https://mnemo-hub.duckdns.org/` covers that.

## Logging and monitoring

`monitoring/` is a separate Compose project (`vps-logging`) for logs and metrics,
shown in one Grafana:

- **Logs:** Grafana Alloy reads the container logs of Mnemo, Pixle and this
  gateway (Caddy, Uptime Kuma) from the Docker API through a read-only socket
  proxy and stores them in Loki for 30 days. Caddy keeps no visitor access logs.
- **Metrics:** Prometheus keeps 15 days of host CPU, memory and disk
  (node-exporter); request rate, 5xx rate and p95 response time of Mnemo and
  Pixle (Spring Boot Actuator, FastAPI instrumentator); and PostgreSQL
  connections and time per transaction (postgres-exporter). Dashboards:
  Overview, VPS, Mnemo, Pixle.

Grafana is not routed through Caddy; it listens on `127.0.0.1:3000` on the VPS
and is reached through an SSH tunnel:

```sh
ssh -N -L 3000:127.0.0.1:3000 mnemo-agent@<vps-host>
```

`deploy.sh` deploys the stack after the gateway checks pass. It generates the
Grafana admin password and the database exporters' passwords in
`monitoring/.env`, which stays on the VPS, and maintains a read-only `monitoring`
role in both databases. The stack joins the Mnemo and Pixle networks, so deploy
those apps first on a new host. See [monitoring/README.md](monitoring/README.md) for
configuration, dashboards, queries and operations.

## Analytics

`analytics/` runs Umami for cookieless usage analytics of Mnemo and Pixle (DAU,
MAU, returning users, D7 retention), separate from monitoring. Caddy exposes
only the tracker under `/insights/` on the app domains; the Umami UI is reached
through an SSH tunnel to `127.0.0.1:3001`. See [analytics/README.md](analytics/README.md).
