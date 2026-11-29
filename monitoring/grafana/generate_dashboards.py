"""Generates the metrics dashboards (Overview, VPS, Mnemo, Pixle).

Edit this file, not the JSON, then run:

    python3 monitoring/grafana/generate_dashboards.py

The Logs dashboard (dashboards/logs.json) is maintained by hand.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "dashboards"
DS = {"type": "prometheus", "uid": "prometheus"}
RI = "$__rate_interval"

# Spring Boot (Micrometer) and FastAPI (instrumentator) metrics share the same
# histogram buckets, so one selector covers both frameworks.
COUNT = 'http_server_requests_seconds_count|http_requests_total'
BUCKET = 'http_server_requests_seconds_bucket|http_request_duration_seconds_bucket'
APP_DB = 'datname!~"postgres|template.*"'


def http(metric, app, extra=""):
    return f'{{__name__=~"{metric}", app="{app}", uri!~"/actuator.*"{extra}}}'


def req_rate(app, by=""):
    return f'sum{by} (rate({http(COUNT, app)}[{RI}]))'


SERVER_ERROR = ', status=~"5.."'  # Spring: "500"; instrumentator: "5xx"


def err_pct(app, by=""):
    # "or ... * 0" shows 0 % instead of no data while there are no 5xx responses.
    total = f'sum{by} (rate({http(COUNT, app)}[{RI}]))'
    errors = f'sum{by} (rate({http(COUNT, app, SERVER_ERROR)}[{RI}]))'
    return f'100 * ({errors} or {total} * 0) / {total}'


def p95(app, label=""):
    labels = f"le, {label}" if label else "le"
    return f'histogram_quantile(0.95, sum by ({labels}) (rate({http(BUCKET, app)}[{RI}])))'


def db_active(app):
    return f'sum(pg_stat_activity_count{{app="{app}", state="active", {APP_DB}}})'


def db_by_state(app):
    return f'sum by (state) (pg_stat_activity_count{{app="{app}", state=~"active|idle|idle in transaction", {APP_DB}}})'


def db_latency(app):
    sel = f'{{app="{app}", {APP_DB}}}'
    return (f'sum(rate(pg_stat_database_active_time_seconds_total{sel}[{RI}]))'
            f' / sum(rate(pg_stat_database_xact_commit{sel}[{RI}])'
            f' + rate(pg_stat_database_xact_rollback{sel}[{RI}]))')


CPU = f'100 * (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[{RI}])))'
MEM = '100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)'
DISK_ROOT = ('100 * (1 - node_filesystem_avail_bytes{mountpoint="/"}'
             ' / node_filesystem_size_bytes{mountpoint="/"})')

PCT = [("green", None), ("orange", 70), ("red", 90)]
ERR = [("green", None), ("orange", 1), ("red", 5)]
LAT = [("green", None), ("orange", 1), ("red", 3)]
DBLAT = [("green", None), ("orange", 0.1), ("red", 0.5)]
NEUTRAL = [("blue", None)]


class Layout:
    def __init__(self):
        self.panels, self.next_id = [], 1

    def add(self, panel, x, y, w, h):
        panel.update(id=self.next_id, gridPos={"x": x, "y": y, "w": w, "h": h})
        self.next_id += 1
        self.panels.append(panel)


def thresholds(steps):
    return {"mode": "absolute",
            "steps": [{"color": c, "value": v} for c, v in steps]}


def stat(title, expr, unit, steps, description="", decimals=None):
    defaults = {"unit": unit, "color": {"mode": "thresholds"}, "thresholds": thresholds(steps)}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "type": "stat", "title": title, "description": description, "datasource": DS,
        "targets": [{"refId": "A", "datasource": DS, "expr": expr, "instant": True, "range": False}],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "value", "graphMode": "none", "textMode": "value",
                    "justifyMode": "center", "orientation": "auto"},
    }


def series(title, queries, unit, description="", stack=False, maximum=None):
    custom = {"fillOpacity": 10, "lineWidth": 1, "showPoints": "never", "spanNulls": False}
    if stack:
        custom["stacking"] = {"mode": "normal"}
    defaults = {"unit": unit, "custom": custom, "min": 0}
    if maximum is not None:
        defaults["max"] = maximum
    return {
        "type": "timeseries", "title": title, "description": description, "datasource": DS,
        "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": e, "legendFormat": l, "range": True}
                    for i, (e, l) in enumerate(queries)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }


# Every dashboard in the VPS folder carries the tag "vps" and this link bar.
NAVIGATION = {"type": "dashboards", "tags": ["vps"], "title": "Dashboards",
              "asDropdown": False, "includeVars": False, "keepTime": True}


def logs_link(app, title):
    return {"type": "link", "title": f"{title} logs", "icon": "doc", "tooltip": f"Logs of {title}",
            "url": f"/d/logs/logs?var-app={app}", "keepTime": True, "includeVars": False,
            "targetBlank": False, "asDropdown": False, "tags": []}


def dashboard(uid, title, description, panels, extra_links=()):
    return {
        "uid": uid, "title": title, "description": description, "tags": ["vps", "metrics"],
        "editable": False, "graphTooltip": 1, "refresh": "1m", "schemaVersion": 39,
        "time": {"from": "now-6h", "to": "now"},
        "links": [NAVIGATION, *extra_links],
        "templating": {"list": []},
        "panels": panels,
    }


DB_LAT_DESC = ("Average execution time per transaction (pg_stat_database active_time / "
               "committed + rolled-back transactions) in the app's databases. An approximation: "
               "opening a connection also counts as transactions; the apps use connection pools.")
P95_DESC = "95th percentile of HTTP response time, measured in the app (excludes health checks)."
ERR_DESC = "Share of HTTP responses with status 5xx."


def vps():
    l = Layout()
    l.add(stat("CPU usage", CPU, "percent", PCT, decimals=1), 0, 0, 8, 4)
    l.add(stat("Memory usage", MEM, "percent", PCT, decimals=1), 8, 0, 8, 4)
    l.add(stat("Disk usage /", DISK_ROOT, "percent", PCT, decimals=1), 16, 0, 8, 4)
    l.add(series("CPU usage", [
        (CPU, "total"),
        (f'100 * avg(rate(node_cpu_seconds_total{{mode="iowait"}}[{RI}]))', "iowait"),
    ], "percent", maximum=100), 0, 4, 12, 8)
    l.add(series("Memory", [
        ('node_memory_MemTotal_bytes - node_memory_MemAvailable_bytes', "used"),
        ('node_memory_MemTotal_bytes', "total"),
    ], "bytes"), 12, 4, 12, 8)
    l.add(series("Disk usage by mount point", [
        ('100 * (1 - node_filesystem_avail_bytes{fstype=~"ext4|xfs|btrfs"}'
         ' / node_filesystem_size_bytes{fstype=~"ext4|xfs|btrfs"})', "{{mountpoint}}"),
    ], "percent", maximum=100), 0, 12, 24, 8)
    return dashboard("vps-metrics", "VPS", "Host CPU, memory and disk (node-exporter).", l.panels)


def app_dashboard(app, title, services_desc, spring=False):
    l = Layout()
    l.add(stat("Requests", req_rate(app), "reqps", NEUTRAL, decimals=2), 0, 0, 5, 4)
    l.add(stat("Errors (5xx)", err_pct(app), "percent", ERR, ERR_DESC, decimals=2), 5, 0, 5, 4)
    l.add(stat("p95 response time", p95(app), "s", LAT, P95_DESC, decimals=3), 10, 0, 5, 4)
    l.add(stat("DB active connections", db_active(app), "none", NEUTRAL, decimals=0), 15, 0, 4, 4)
    l.add(stat("DB time per transaction", db_latency(app), "s", DBLAT, DB_LAT_DESC, decimals=4), 19, 0, 5, 4)
    l.add(series("Requests by service", [(req_rate(app, " by (service)"), "{{service}}")],
                 "reqps"), 0, 4, 8, 8)
    l.add(series("Errors (5xx) by service", [(err_pct(app, " by (service)"), "{{service}}")],
                 "percent", ERR_DESC), 8, 4, 8, 8)
    l.add(series("p95 response time by service", [(p95(app, "service"), "{{service}}")],
                 "s", P95_DESC), 16, 4, 8, 8)
    endpoint_queries = []
    if spring:  # Spring labels the endpoint `uri`, the FastAPI instrumentator `handler`.
        endpoint_queries.append(
            (f'histogram_quantile(0.95, sum by (le, service, uri) (rate(http_server_requests_seconds_bucket'
             f'{{app="{app}", uri!~"/actuator.*"}}[{RI}])))', "{{service}} {{uri}}"))
    endpoint_queries.append(
        (f'histogram_quantile(0.95, sum by (le, service, handler) (rate(http_request_duration_seconds_bucket'
         f'{{app="{app}"}}[{RI}])))', "{{service}} {{handler}}"))
    l.add(series("p95 response time by endpoint", endpoint_queries, "s",
                 "Endpoints without requests in the interval are not shown."), 0, 12, 24, 9)
    l.add(series("DB connections by state", [(db_by_state(app), "{{state}}")], "none",
                 stack=True), 0, 21, 12, 8)
    l.add(series("DB time per transaction", [(db_latency(app), "avg")], "s", DB_LAT_DESC),
          12, 21, 12, 8)
    if spring:
        mnemo_internals(l, app, 29)
    return dashboard(f"{app}-metrics", title, services_desc, l.panels, [logs_link(app, title)])


def mnemo_internals(l, app, y):
    """AI usage of both services, and internals the Mnemo services export."""
    ai = f'app="{app}", gen_ai_system!="ollama"'  # Ollama runs only in local development
    ks = f'app="{app}", service="knowledge-service"'
    per_min = "suffix:/min"
    l.add({"type": "row", "title": "AI usage (Groq, both services)", "collapsed": False, "panels": []},
          0, y, 24, 1)
    l.add(series("AI calls", [
        (f'sum by (service, error) (rate(gen_ai_client_operation_seconds_count{{{ai}}}[{RI}])) * 60',
         "{{service}} {{error}}"),
    ], per_min, "Chat model calls per minute: note summaries (knowledge-service) and chat answers "
                "(rag-service). `none` = success; otherwise the exception, `http_429` = quota."),
          0, y + 1, 8, 8)
    l.add(series("AI call duration (avg)", [
        (f'sum by (service) (rate(gen_ai_client_operation_seconds_sum{{{ai}}}[{RI}]))'
         f' / sum by (service) (rate(gen_ai_client_operation_seconds_count{{{ai}}}[{RI}]))', "{{service}}"),
    ], "s"), 8, y + 1, 8, 8)
    l.add(series("AI tokens", [
        (f'sum by (service, gen_ai_token_type) (rate(gen_ai_client_token_usage_total'
         f'{{{ai}, gen_ai_token_type!="total"}}[{RI}])) * 3600', "{{service}} {{gen_ai_token_type}}"),
    ], "suffix:/h", "Tokens per hour sent to (input) and received from (output) Groq. Stacked, the "
                    "top line is the total that counts against the shared quota.", stack=True),
          16, y + 1, 8, 8)
    y += 9
    l.add({"type": "row", "title": "Internals", "collapsed": False, "panels": []}, 0, y, 24, 1)
    l.add(series("Outbox events to RabbitMQ", [
        (f'sum(rate(rabbitmq_published_total{{{ks}}}[{RI}])) * 60', "published"),
        (f'sum(rate(rabbitmq_failed_to_publish_total{{{ks}}}[{RI}])) * 60', "failed"),
        (f'sum(rate(rabbitmq_not_acknowledged_published_total{{{ks}}}[{RI}])) * 60', "not acknowledged"),
        (f'sum(rate(rabbitmq_unrouted_published_total{{{ks}}}[{RI}])) * 60', "unrouted"),
    ], per_min, "Knowledge service: note events sent to RabbitMQ. Failed sends stay in the outbox "
                "and are retried."), 0, y + 1, 6, 8)
    l.add(series("Dead-letter queue", [
        (f'max(rag_dead_letter_messages{{app="{app}"}})', "messages"),
    ], "none", "RAG service: note events it gave up on. The index is repaired by reconciliation, "
               "but purge the queue once the cause is fixed. Read every 15 minutes."),
          6, y + 1, 6, 8)
    l.add(series("DB connection pool", [
        (f'sum(hikaricp_connections_active{{{ks}}})', "in use"),
        (f'sum(hikaricp_connections_pending{{{ks}}})', "waiting"),
    ], "none", "Knowledge service: HikariCP pool of 10 connections. `waiting` above 0 means "
               "requests wait for a free connection."), 12, y + 1, 6, 8)
    l.add(series("Warning and error log lines", [
        (f'sum by (level) (rate(logback_events_total{{{ks}, level=~"warn|error"}}[{RI}])) * 60',
         "{{level}}"),
    ], per_min, "Knowledge service. Use the Mnemo logs link at the top to read them."),
          18, y + 1, 6, 8)


def overview():
    l = Layout()
    l.add(stat("VPS CPU", CPU, "percent", PCT, decimals=1), 0, 0, 6, 4)
    l.add(stat("VPS memory", MEM, "percent", PCT, decimals=1), 6, 0, 6, 4)
    l.add(stat("VPS disk /", DISK_ROOT, "percent", PCT, decimals=1), 12, 0, 6, 4)
    l.add(stat("Scrape targets down", "count(up == 0) or vector(0)", "none",
               [("green", None), ("red", 1)], "Prometheus targets that failed their last scrape.",
               decimals=0), 18, 0, 6, 4)
    for row, (app, name) in enumerate((("mnemo", "Mnemo"), ("pixle", "Pixle"))):
        y = 4 + row * 4
        l.add(stat(f"{name} requests", req_rate(app), "reqps", NEUTRAL, decimals=2), 0, y, 5, 4)
        l.add(stat(f"{name} errors (5xx)", err_pct(app), "percent", ERR, ERR_DESC, decimals=2), 5, y, 5, 4)
        l.add(stat(f"{name} p95", p95(app), "s", LAT, P95_DESC, decimals=3), 10, y, 5, 4)
        l.add(stat(f"{name} DB active conn.", db_active(app), "none", NEUTRAL, decimals=0), 15, y, 4, 4)
        l.add(stat(f"{name} DB time/tx", db_latency(app), "s", DBLAT, DB_LAT_DESC, decimals=4), 19, y, 5, 4)
    l.add(series("Requests by app", [(req_rate("mnemo"), "mnemo"), (req_rate("pixle"), "pixle")],
                 "reqps"), 0, 12, 12, 8)
    l.add(series("p95 response time by app", [(p95("mnemo"), "mnemo"), (p95("pixle"), "pixle")],
                 "s", P95_DESC), 12, 12, 12, 8)
    return dashboard("overview", "Overview", "VPS, Mnemo and Pixle at a glance.", l.panels)


def render():
    """Returns {file name: JSON text} for every generated dashboard."""
    dashboards = {
        "overview.json": overview(),
        "vps.json": vps(),
        "mnemo.json": app_dashboard("mnemo", "Mnemo",
                                    "Knowledge service (Spring Boot Actuator), RAG service "
                                    "(FastAPI) and PostgreSQL.", spring=True),
        "pixle.json": app_dashboard("pixle", "Pixle", "Pixle API (FastAPI) and PostgreSQL."),
    }
    return {name: json.dumps(content, indent=2) + "\n" for name, content in dashboards.items()}


if __name__ == "__main__":
    for name, text in render().items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        print("wrote", OUT / name)
