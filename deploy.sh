#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

docker info >/dev/null
docker compose config --quiet

# The directory was called logging/ before; move its private settings once.
if [ -f logging/.env ] && [ ! -f monitoring/.env ]; then
  mv logging/.env monitoring/.env
  echo "Moved logging/.env to monitoring/.env."
fi

# Private settings stay on the VPS in each stack's .env. Generate missing
# secrets once; existing values are kept.
ensure_secrets() {
  local file=$1 key
  shift
  for key in "$@"; do
    if ! grep -q "^$key=" "$file" 2>/dev/null; then
      (umask 077 && printf '%s=%s\n' "$key" \
        "$(head -c 24 /dev/urandom | base64 | tr -d '/+=')" >> "$file")
      echo "Added a generated $key to $file."
    fi
  done
}
ensure_secrets monitoring/.env GRAFANA_ADMIN_PASSWORD MNEMO_PG_MONITOR_PASSWORD PIXLE_PG_MONITOR_PASSWORD
ensure_secrets analytics/.env UMAMI_DB_PASSWORD UMAMI_APP_SECRET UMAMI_SALT UMAMI_ADMIN_PASSWORD
monitoring=(docker compose -f monitoring/compose.yaml)
"${monitoring[@]}" config --quiet
analytics=(docker compose -f analytics/compose.yaml)
"${analytics[@]}" config --quiet
for key in ALERT_EMAIL SMTP_HOST SMTP_USER SMTP_PASSWORD; do
  if ! grep -q "^$key=." monitoring/.env; then
    echo "Warning: $key is not set in monitoring/.env; alerts are not e-mailed." >&2
  fi
done

if [ -z "$(docker network ls --filter 'name=^deploy_proxy$' --format '{{.Name}}')" ]; then
  docker network create --subnet 172.30.0.0/24 --ip-range 172.30.0.128/25 deploy_proxy
fi
network_config=$(docker network inspect deploy_proxy --format '{{range .IPAM.Config}}{{.Subnet}} {{.IPRange}}{{end}}')
if [ "$network_config" != "172.30.0.0/24 172.30.0.128/25" ]; then
  echo "Unexpected deploy_proxy subnet or dynamic range; refusing to change the network." >&2
  exit 1
fi
# Prometheus and the PostgreSQL exporters join the apps' default networks. On a
# new host this stops after deploy_proxy exists; deploy the apps, then rerun.
for network in deploy_default pixle_default; do
  if ! docker network inspect "$network" >/dev/null 2>&1; then
    echo "Docker network $network is missing; deploy Mnemo and Pixle first." >&2
    exit 1
  fi
done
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
"${monitoring[@]}" run --rm --no-deps -T loki -config.file=/etc/loki/loki.yaml -verify-config
"${monitoring[@]}" run --rm --no-deps -T alloy validate /etc/alloy/config.alloy
"${monitoring[@]}" run --rm --no-deps -T --entrypoint promtool prometheus \
  check config /etc/prometheus/prometheus.yml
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
  https://pixle-daily.com/ \
  https://pixle-daily.com/api/health \
  "https://pixle-daily.com/puzzles/${asset#/srv/pixle/puzzles/public/}" \
  https://www.pixle-daily.com/ \
  https://pixle.duckdns.org/ \
  https://bluesbird-status.duckdns.org/; do
  curl --fail --silent --show-error --output /dev/null \
    --retry 10 --retry-delay 2 --retry-all-errors --max-time 10 "$url"
done

# Read-only `monitoring` role (pg_monitor) for the PostgreSQL exporters. The
# statements are idempotent and keep the password in sync with monitoring/.env.
ensure_monitoring_role() {
  local container=$1 key=$2 password
  password=$(sed -n "s/^$key=//p" monitoring/.env)
  if [ -z "$(docker ps --quiet --filter "name=^$container$")" ]; then
    echo "Warning: $container is not running; its monitoring role was not updated." >&2
    return 0
  fi
  docker exec -i "$container" sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres' <<SQL
SET client_min_messages = warning;
SELECT 'CREATE ROLE monitoring' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'monitoring')\gexec
ALTER ROLE monitoring WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 3 PASSWORD '$password';
GRANT pg_monitor TO monitoring;
SQL
}

# Monitoring stack (logs, metrics, alerts), after the gateway so a failure here
# never blocks it.
ensure_monitoring_role deploy-db-1 MNEMO_PG_MONITOR_PASSWORD
ensure_monitoring_role pixle-db-1 PIXLE_PG_MONITOR_PASSWORD
"${monitoring[@]}" up -d
# The copied configuration files are new files; a restart loads them.
"${monitoring[@]}" restart loki alloy prometheus grafana
"${monitoring[@]}" up -d --wait --wait-timeout 180
# The containers now mount monitoring/; drop the old copy unless it still holds
# private settings (both .env files existed).
if [ -d logging ]; then
  if [ -f logging/.env ]; then
    echo "Warning: logging/.env remains next to monitoring/.env; compare and delete logging/ by hand." >&2
  else
    rm -rf logging
  fi
fi
for url in http://loki:3100/ready http://prometheus:9090/-/ready; do
  "${monitoring[@]}" exec -T grafana curl --fail --silent --show-error --output /dev/null \
    --retry 10 --retry-delay 2 --retry-all-errors --max-time 10 "$url"
done
# Wait for the first scrape round, then report targets that are down.
sleep 35
"${monitoring[@]}" exec -T grafana curl --fail --silent --show-error --max-time 10 \
  'http://prometheus:9090/api/v1/targets?state=active' | python3 -c '
import json, sys
for target in json.load(sys.stdin)["data"]["activeTargets"]:
    if target["health"] != "up":
        print("Warning: metrics target", target["labels"]["job"], "is",
              target["health"] + ":", target["lastError"] or "not scraped yet", file=sys.stderr)'
apps=$("${monitoring[@]}" exec -T grafana curl --fail --silent --show-error --max-time 10 \
  http://loki:3100/loki/api/v1/label/app/values)
for app in mnemo pixle gateway; do
  case "$apps" in
    *"\"$app\""*) ;;
    *) echo "Warning: Loki has no $app logs from the last 6 hours yet." >&2 ;;
  esac
done

# Analytics (Umami), last so a problem here blocks neither the gateway nor
# monitoring. setup.py replaces the default admin password and creates the
# Mnemo and Pixle websites.
"${analytics[@]}" up -d --wait --wait-timeout 180
python3 analytics/setup.py
for url in https://mnemo-hub.duckdns.org/insights/script.js https://pixle-daily.com/insights/script.js; do
  curl --fail --silent --show-error --output /dev/null \
    --retry 10 --retry-delay 2 --retry-all-errors --max-time 10 "$url"
done
