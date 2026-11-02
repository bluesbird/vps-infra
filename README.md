# VPS gateway

Caddy routes HTTPS traffic to Mnemo and Pixle. This stack owns ports 80/443
and TLS certificate storage. It does not build, start, or update either app.

| Route | Destination |
| --- | --- |
| `mnemo-hub.duckdns.org` | Mnemo UI on `deploy_proxy`, port 80 |
| `pixle.duckdns.org/api/*` | Pixle API on host port 18000 |
| `pixle.duckdns.org/puzzles/*` | `/srv/pixle/puzzles/public`, with `/puzzles/` stripped |
| Other Pixle paths | Pixle frontend on host port 18080 |

## Deploy

The VPS checkout is `/home/mnemo-agent/vps-infra`. After committing and pushing
changes, update that checkout and run:

```sh
git pull --ff-only
bash deploy.sh
```

Until a Git remote is configured, copy the changed files into that directory
and run `bash deploy.sh`. Never copy private keys or certificate data into Git.

The script validates the configuration, starts only Caddy, and checks both
applications over HTTPS. Both apps must already be running. A failed check
returns a nonzero exit status; inspect `docker compose logs --tail 100 caddy`.
There is no automatic rollback.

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

Install Docker Compose and curl, point both domains to the host, and permit
inbound ports 80/443. Create `/srv/pixle/puzzles/public` with ownership for the
Pixle deployment user. Run `bash deploy.sh` once to create the network and
volumes, then deploy the apps and run it again to pass the HTTPS checks.
Do not run a second gateway on ports 80/443.

## Checks

```sh
python3 -m unittest discover -s tests
```

The configuration checks require the Docker Compose CLI, but not a running
Docker daemon. The CI workflow also validates the Caddyfile with Caddy.
