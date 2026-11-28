#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

docker info >/dev/null
docker compose config --quiet

# The logging stack's private settings stay on the VPS. Generate the Grafana
# admin password on the first deployment.
if [ ! -f logging/.env ]; then
  (umask 077 && printf 'GRAFANA_ADMIN_PASSWORD=%s\n' \
    "$(head -c 24 /dev/urandom | base64 | tr -d '/+=')" > logging/.env)
  echo "Created logging/.env with a generated Grafana admin password."
fi
logging=(docker compose -f logging/compose.yaml)
"${logging[@]}" config --quiet

if [ -z "$(docker network ls --filter 'name=^deploy_proxy$' --format '{{.Name}}')" ]; then
  docker network create --subnet 172.30.0.0/24 --ip-range 172.30.0.128/25 deploy_proxy
fi
network_config=$(docker network inspect deploy_proxy --format '{{range .IPAM.Config}}{{.Subnet}} {{.IPRange}}{{end}}')
if [ "$network_config" != "172.30.0.0/24 172.30.0.128/25" ]; then
  echo "Unexpected deploy_proxy subnet or dynamic range; refusing to change the network." >&2
  exit 1
fi
if [ ! -d /srv/pixle/puzzles/public ]; then
  echo "Create /srv/pixle/puzzles/public and publish Pixle assets before deploying Caddy." >&2
  exit 1
fi
if [ ! -f /srv/bluesbird/website/index.html ]; then
  echo "Publish the Bluesbird static website to /srv/bluesbird/website before deploying Caddy." >&2
  exit 1
fi
asset=$(find /srv/pixle/puzzles/public -type f -name 'level-01.jpg' -print -quit)
if [ -z "$asset" ]; then
  echo "No Pixle puzzle images found in /srv/pixle/puzzles/public." >&2
  exit 1
fi

docker volume create deploy_caddy_data >/dev/null
docker volume create deploy_caddy_config >/dev/null
docker run --rm --network none \
  --mount "type=bind,src=$PWD/Caddyfile,dst=/etc/caddy/Caddyfile,readonly" \
  caddy:2 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
"${logging[@]}" run --rm --no-deps -T loki -config.file=/etc/loki/loki.yaml -verify-config
"${logging[@]}" run --rm --no-deps -T alloy validate /etc/alloy/config.alloy
docker compose up -d
# The copied Caddyfile is a new file; a restart makes Caddy mount and load it.
docker compose restart caddy

for url in \
  https://mnemo-hub.duckdns.org/ \
  https://mnemo-hub.duckdns.org/api/v1/notes \
  https://mnemo-hub.duckdns.org/rag-api/api/v1/health \
  https://bluesbird.duckdns.org/ \
  https://bluesbird.duckdns.org/en/privacy/ \
  https://bluesbird.duckdns.org/de/datenschutz/ \
  https://bluesbird.duckdns.org/en/imprint/ \
  https://bluesbird.duckdns.org/de/impressum/ \
  https://pixle.duckdns.org/ \
  https://pixle.duckdns.org/api/health \
  "https://pixle.duckdns.org/puzzles/${asset#/srv/pixle/puzzles/public/}" \
  https://bluesbird-status.duckdns.org/; do
  curl --fail --silent --show-error --output /dev/null \
    --retry 10 --retry-delay 2 --retry-all-errors --max-time 10 "$url"
done

# Logging stack, after the gateway so a logging failure never blocks it.
"${logging[@]}" up -d
# The copied configuration files are new files; a restart loads them.
"${logging[@]}" restart loki alloy grafana
"${logging[@]}" up -d --wait --wait-timeout 180
"${logging[@]}" exec -T grafana curl --fail --silent --show-error --output /dev/null \
  --retry 10 --retry-delay 2 --retry-all-errors --max-time 10 http://loki:3100/ready
apps=$("${logging[@]}" exec -T grafana curl --fail --silent --show-error --max-time 10 \
  http://loki:3100/loki/api/v1/label/app/values)
for app in mnemo pixle gateway; do
  case "$apps" in
    *"\"$app\""*) ;;
    *) echo "Warning: Loki has no $app logs from the last 6 hours yet." >&2 ;;
  esac
done
