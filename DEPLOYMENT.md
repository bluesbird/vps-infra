# Automatic deployment

Every push to `main` runs **CI** (`.github/workflows/ci.yml`): the
`validate` job checks the configuration, then `deploy` copies it to
`/home/mnemo-agent/vps-infra` over SSH and runs `deploy.sh`. Pull requests and
other branches are only validated. Deployments never overlap.

## One-time setup

**VPS:** `/home/mnemo-agent/vps-infra` must exist and be writable by
`mnemo-agent`, which needs Docker access. Add the public half of a dedicated
deploy key to `mnemo-agent`'s `~/.ssh/authorized_keys`.

**GitHub:** create the environment `production` (restricted to `main`) with
these secrets, and protect `main`:

| Secret | Value |
| --- | --- |
| `VPS_HOST` | The VPS's IP address or hostname |
| `VPS_SSH_USER` | `mnemo-agent` |
| `VPS_SSH_KEY` | Private deploy key |
| `VPS_SSH_KNOWN_HOSTS` | The VPS's `ssh-ed25519` host key line, verified against `/etc/ssh/ssh_host_ed25519_key.pub` on the server |

## What gets copied

- `Caddyfile`, `compose.yaml`, `deploy.sh`, `README.md`: copied over the old
  versions.
- `monitoring/`, `analytics/`: mirrored, so files deleted in Git are deleted
  on the VPS too. Their `.env` files (passwords, SMTP settings) are never
  touched.

## Failures and rollback

Check the failed step in the Actions log, then on the VPS:

```sh
cd ~/vps-infra && docker compose logs --tail 100 caddy
cd ~/vps-infra/monitoring && docker compose ps
```

To roll back, revert the commit and push; CI deploys the previous state.
Certificates, data volumes and the `.env` files are kept.
