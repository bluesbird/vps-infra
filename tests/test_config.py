import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "monitoring"


def monitoring_config():
    environment = os.environ.copy()
    for name in ("GRAFANA_ADMIN_PASSWORD", "MNEMO_PG_MONITOR_PASSWORD",
                 "PIXLE_PG_MONITOR_PASSWORD"):
        environment[name] = "compose-validation-only"
    for name in ("MNEMO_COMPOSE_PROJECT", "PIXLE_COMPOSE_PROJECT",
                 "GATEWAY_COMPOSE_PROJECT", "LOG_ENVIRONMENT"):
        environment.pop(name, None)
    result = subprocess.run(
        ["docker", "compose", "-f", str(MONITORING / "compose.yaml"),
         "config", "--format", "json"],
        env=environment, check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


class GatewayConfigTests(unittest.TestCase):
    def test_gateway_is_separate_and_reuses_certificates(self):
        result = subprocess.run(
            ["docker", "compose", "-f", str(ROOT / "compose.yaml"),
             "config", "--format", "json"],
            check=True, capture_output=True, text=True,
        )
        config = json.loads(result.stdout)
        self.assertEqual(config["name"], "vps-infra")
        self.assertEqual(set(config["services"]), {"caddy", "uptime-kuma"})
        self.assertTrue(config["networks"]["proxy"]["external"])
        self.assertEqual(config["networks"]["proxy"]["name"], "deploy_proxy")
        for volume in ("caddy_data", "caddy_config"):
            self.assertTrue(config["volumes"][volume]["external"])
            self.assertEqual(config["volumes"][volume]["name"], f"deploy_{volume}")
        caddy = config["services"]["caddy"]
        address = ipaddress.ip_address(caddy["networks"]["proxy"]["ipv4_address"])
        self.assertEqual(str(address), "172.30.0.2")
        self.assertIn(address, ipaddress.ip_network("172.30.0.0/24"))
        self.assertNotIn(address, ipaddress.ip_network("172.30.0.128/25"))
        mounts = {mount["target"]: mount for mount in caddy["volumes"]}
        website = mounts["/srv/bluesbird/website"]
        self.assertEqual(website["source"], "/srv/bluesbird/website")
        self.assertTrue(website["read_only"])
        assets = mounts["/srv/pixle/puzzles/public"]
        self.assertEqual(assets["source"], "/srv/pixle/puzzles/public")
        self.assertTrue(assets["read_only"])

    def test_uptime_kuma_is_only_reachable_through_caddy(self):
        result = subprocess.run(
            ["docker", "compose", "-f", str(ROOT / "compose.yaml"),
             "config", "--format", "json"],
            check=True, capture_output=True, text=True,
        )
        kuma = json.loads(result.stdout)["services"]["uptime-kuma"]
        self.assertNotIn("ports", kuma)
        self.assertIn("proxy", kuma["networks"])
        self.assertIn("reverse_proxy uptime-kuma:3001", (ROOT / "Caddyfile").read_text())

    def test_other_pixle_domains_redirect_to_pixle_daily(self):
        caddyfile = (ROOT / "Caddyfile").read_text()
        self.assertIn("\npixle-daily.com {", caddyfile)
        self.assertIn("pixle.duckdns.org, www.pixle-daily.com {\n"
                      "\tredir https://pixle-daily.com{uri} permanent\n}", caddyfile)

    def test_static_routes_are_configured(self):
        caddyfile = (ROOT / "Caddyfile").read_text()
        self.assertIn("bluesbird.duckdns.org {", caddyfile)
        self.assertIn("root * /srv/bluesbird/website", caddyfile)
        self.assertIn("handle_path /puzzles/*", caddyfile)
        self.assertIn("root * /srv/pixle/puzzles/public", caddyfile)
        self.assertNotIn("/opt/mnemo/", caddyfile)


class MonitoringStackTests(unittest.TestCase):
    def test_logging_is_a_separate_project_with_pinned_images(self):
        config = monitoring_config()
        self.assertEqual(config["name"], "vps-logging")
        self.assertEqual(set(config["services"]), {
            "docker-socket-proxy", "loki", "alloy", "grafana", "prometheus",
            "node-exporter", "postgres-exporter-mnemo", "postgres-exporter-pixle",
        })
        for name, service in config["services"].items():
            self.assertEqual(service["restart"], "unless-stopped", name)
            self.assertIn("healthcheck", service, name)
            self.assertIn("no-new-privileges:true", service["security_opt"], name)
            self.assertEqual(service["cap_drop"], ["ALL"], name)
            self.assertRegex(service["image"], r":v?\d+\.\d+\.\d+$", name)

    def test_only_grafana_is_published_and_only_on_loopback(self):
        config = monitoring_config()
        for name, service in config["services"].items():
            if name != "grafana":
                self.assertNotIn("ports", service, name)
        ports = config["services"]["grafana"]["ports"]
        self.assertEqual([(p["host_ip"], p["target"]) for p in ports],
                         [("127.0.0.1", 3000)])
        for network in ("docker-api", "loki", "metrics"):
            self.assertTrue(config["networks"][network]["internal"], network)
        self.assertEqual(set(config["services"]["loki"]["networks"]), {"loki"})
        self.assertNotIn("grafana", (ROOT / "Caddyfile").read_text())

    def test_only_the_socket_proxy_sees_the_docker_socket_read_only(self):
        config = monitoring_config()
        for name, service in config["services"].items():
            sockets = [v for v in service.get("volumes", [])
                       if v["source"] == "/var/run/docker.sock"]
            if name == "docker-socket-proxy":
                self.assertEqual(len(sockets), 1)
                self.assertTrue(sockets[0]["read_only"])
            else:
                self.assertEqual(sockets, [], name)
        environment = config["services"]["docker-socket-proxy"]["environment"]
        enabled = {k for k, v in environment.items() if v == "1"} - {"DISABLE_IPV6"}
        self.assertEqual(enabled, {"CONTAINERS", "NETWORKS"})
        self.assertEqual(environment["POST"], "0")
        self.assertEqual(set(config["services"]["docker-socket-proxy"]["networks"]),
                         {"docker-api"})

    def test_metrics_collectors_are_isolated_and_least_privileged(self):
        config = monitoring_config()
        services = config["services"]
        self.assertEqual(config["networks"]["mnemo"]["name"], "deploy_default")
        self.assertEqual(config["networks"]["pixle"]["name"], "pixle_default")
        for network in ("mnemo", "pixle"):
            self.assertTrue(config["networks"][network]["external"])
        self.assertEqual(set(services["prometheus"]["networks"]), {"metrics", "mnemo", "pixle"})
        self.assertIn("metrics", services["grafana"]["networks"])

        node = services["node-exporter"]
        self.assertEqual(node["user"], "65534:65534")
        self.assertNotIn("network_mode", node)
        self.assertNotIn("pid", node)
        self.assertEqual([(v["source"], v["read_only"]) for v in node["volumes"]], [("/", True)])
        self.assertEqual(set(node["networks"]), {"metrics"})

        for app in ("mnemo", "pixle"):
            exporter = services[f"postgres-exporter-{app}"]
            self.assertEqual(set(exporter["networks"]), {"metrics", app})
            self.assertEqual(exporter["environment"]["DATA_SOURCE_USER"], "monitoring")
            self.assertEqual(exporter["environment"]["DATA_SOURCE_PASS"],
                             "compose-validation-only")
            self.assertIn("--datasource.uri=db:5432/postgres?sslmode=disable",
                          exporter["command"])
        deploy = (ROOT / "deploy.sh").read_text()
        self.assertIn("GRANT pg_monitor TO monitoring;", deploy)
        self.assertIn("NOSUPERUSER NOCREATEDB NOCREATEROLE", deploy)

    def test_prometheus_scrapes_every_app_and_exporter(self):
        prometheus = (MONITORING / "prometheus" / "prometheus.yml").read_text()
        targets = re.findall(r'targets: \["([^"]+)"\]', prometheus)
        self.assertEqual(targets, [
            "node-exporter:9100", "deploy-knowledge-service-1:8080", "deploy-rag-service-1:9000",
            "pixle-api-1:9000", "postgres-exporter-mnemo:9187", "postgres-exporter-pixle:9187",
        ])
        self.assertIn("metrics_path: /actuator/prometheus", prometheus)
        for dashboard in ("overview", "vps", "mnemo", "pixle"):
            content = json.loads((MONITORING / "grafana" / "dashboards"
                                  / f"{dashboard}.json").read_text())
            self.assertEqual(content["tags"], ["vps", "metrics"])
            for panel in content["panels"]:
                if panel["type"] != "row":
                    self.assertEqual(panel["datasource"]["uid"], "prometheus", panel["title"])

    def test_alerting_is_provisioned_and_never_breaks_grafana(self):
        config = monitoring_config()
        environment = config["services"]["grafana"]["environment"]
        # Grafana refuses to start when the contact point has no address.
        self.assertTrue(environment["ALERT_EMAIL"])
        alerting = MONITORING / "grafana" / "provisioning" / "alerting"
        notifications = (alerting / "notifications.yaml").read_text()
        self.assertIn("addresses: ${ALERT_EMAIL}", notifications)
        rules = (alerting / "rules.yaml").read_text()
        self.assertEqual(re.findall(r"^\s+- uid: (\S+)", rules, re.M), [
            "vps-disk-full", "vps-memory-high", "vps-cpu-high", "target-down", "app-error-rate",
            "mnemo-dead-letters",
        ])
        # Grafana expands $VARIABLES in provisioning files; templates must not use them.
        rule_lines = [line for line in rules.splitlines() if not line.lstrip().startswith("#")]
        self.assertNotIn("$", "\n".join(rule_lines))
        self.assertIn("datasourceUid: prometheus", rules)

    def test_generated_dashboards_are_up_to_date(self):
        path = MONITORING / "grafana" / "generate_dashboards.py"
        spec = importlib.util.spec_from_file_location("generate_dashboards", path)
        generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generator)
        for name, text in generator.render().items():
            committed = (MONITORING / "grafana" / "dashboards" / name).read_text(encoding="utf-8")
            self.assertEqual(committed, text,
                             f"{name} is out of date; run python3 {path.relative_to(ROOT)}")

    def test_dashboards_share_navigation_and_link_to_app_logs(self):
        dashboards = {path.stem: json.loads(path.read_text())
                      for path in (MONITORING / "grafana" / "dashboards").glob("*.json")}
        self.assertEqual(set(dashboards), {"logs", "overview", "vps", "mnemo", "pixle"})
        logs = dashboards["logs"]
        self.assertEqual(logs["uid"], "logs")
        self.assertIn("app", [v["name"] for v in logs["templating"]["list"]])
        for name, content in dashboards.items():
            self.assertIn("vps", content["tags"], name)
            navigation = content["links"][0]
            self.assertEqual((navigation["type"], navigation["tags"], navigation["keepTime"]),
                             ("dashboards", ["vps"], True), name)
        for app in ("mnemo", "pixle"):
            urls = [link.get("url") for link in dashboards[app]["links"]]
            self.assertIn(f"/d/logs/logs?var-app={app}", urls)

    def test_data_is_persistent(self):
        config = monitoring_config()
        expected = {"loki": "/loki", "alloy": "/var/lib/alloy/data",
                    "prometheus": "/prometheus", "grafana": "/var/lib/grafana"}
        for name, target in expected.items():
            mounts = {v["target"]: v for v in config["services"][name]["volumes"]}
            self.assertEqual(mounts[target]["type"], "volume", name)
        self.assertEqual(config["services"]["alloy"]["user"], "473:473")

    def test_alloy_collects_only_listed_projects_through_the_proxy(self):
        config = monitoring_config()
        environment = config["services"]["alloy"]["environment"]
        projects = {"mnemo": ("MNEMO_COMPOSE_PROJECT", "deploy"),
                    "pixle": ("PIXLE_COMPOSE_PROJECT", "pixle"),
                    "gateway": ("GATEWAY_COMPOSE_PROJECT", "vps-infra")}
        for variable, default in projects.values():
            self.assertEqual(environment[variable], default)
        self.assertEqual(environment["LOG_ENVIRONMENT"], "production")
        alloy = (MONITORING / "alloy" / "config.alloy").read_text()
        self.assertEqual(
            len(re.findall(r'^\s*host\s*=\s*"tcp://docker-socket-proxy:2375"$', alloy, re.M)),
            2 * len(projects))
        self.assertNotIn("docker.sock", alloy)
        components = re.findall(r"^(\S+ \"[^\"]+\") \{", alloy, re.M)
        self.assertEqual(components, [
            'discovery.docker "mnemo"', 'discovery.docker "pixle"',
            'discovery.docker "gateway"', 'discovery.relabel "containers"',
            'loki.source.docker "mnemo"', 'loki.source.docker "pixle"',
            'loki.source.docker "gateway"', 'loki.process "apps"', 'loki.write "loki"',
        ])
        for app, (variable, _) in projects.items():
            discovery = alloy.split(f'discovery.docker "{app}" {{')[1].split("\n}")[0]
            self.assertIn(f'"com.docker.compose.project=" + sys.env("{variable}")', discovery)
            source = alloy.split(f'loki.source.docker "{app}" {{')[1].split("\n}")[0]
            self.assertIn(f"targets       = discovery.docker.{app}.targets", source)
            self.assertIn(f'app         = "{app}"', source)
        self.assertIn('url = "http://loki:3100/loki/api/v1/push"', alloy)

    def test_gateway_keeps_no_access_logs(self):
        # The Bluesbird privacy policy states that the gateway does not enable
        # access logging. Update that policy before adding a log directive.
        caddyfile = (ROOT / "Caddyfile").read_text()
        self.assertIsNone(re.search(r"^\s*log\b", caddyfile, re.M))

    def test_loki_retention_is_enabled(self):
        loki = (MONITORING / "loki" / "loki.yaml").read_text()
        self.assertIn("auth_enabled: false", loki)
        self.assertIn("retention_enabled: true", loki)
        self.assertIn("retention_period: 720h", loki)
        self.assertIn("delete_request_store: filesystem", loki)
        self.assertIn("path_prefix: /loki", loki)

    def test_grafana_provisioning_matches_the_datasource(self):
        datasource = (MONITORING / "grafana" / "provisioning" / "datasources"
                      / "loki.yaml").read_text()
        self.assertIn("uid: loki", datasource)
        self.assertIn("url: http://loki:3100", datasource)
        dashboard = json.loads((MONITORING / "grafana" / "dashboards"
                                / "logs.json").read_text())
        for panel in dashboard["panels"]:
            self.assertEqual(panel["datasource"]["uid"], "loki")
            for target in panel["targets"]:
                self.assertIn('app=~"$app"', target["expr"])


if __name__ == "__main__":
    unittest.main()


def analytics_config():
    environment = os.environ.copy()
    for name in ("UMAMI_DB_PASSWORD", "UMAMI_APP_SECRET", "UMAMI_SALT"):
        environment[name] = "compose-validation-only"
    result = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "analytics" / "compose.yaml"),
         "config", "--format", "json"],
        env=environment, check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


class AnalyticsStackTests(unittest.TestCase):
    def test_umami_ui_is_private_and_secrets_come_from_env(self):
        config = analytics_config()
        self.assertEqual(config["name"], "vps-analytics")
        umami, db = config["services"]["umami"], config["services"]["db"]
        self.assertRegex(umami["image"], r":\d+\.\d+\.\d+$")
        self.assertEqual([(p["host_ip"], p["target"]) for p in umami["ports"]],
                         [("127.0.0.1", 3000)])
        self.assertNotIn("ports", db)
        self.assertEqual(set(db["networks"]), {"db"})
        self.assertTrue(config["networks"]["db"]["internal"])
        self.assertEqual(config["networks"]["proxy"]["name"], "deploy_proxy")
        environment = umami["environment"]
        self.assertEqual(environment["SALT_ROTATION"], "compose-validation-only")
        self.assertEqual(environment["APP_SECRET"], "compose-validation-only")
        self.assertIn(":compose-validation-only@db:5432/umami", environment["DATABASE_URL"])
        compose = (ROOT / "analytics" / "compose.yaml").read_text()
        for name in ("UMAMI_DB_PASSWORD", "UMAMI_APP_SECRET", "UMAMI_SALT"):
            self.assertIn(f"${{{name}:?", compose)

    def test_caddy_forwards_only_the_tracker_to_umami(self):
        caddyfile = (ROOT / "Caddyfile").read_text()
        self.assertIn("@umami path /insights/script.js /insights/api/send", caddyfile)
        self.assertEqual(caddyfile.count("reverse_proxy umami:3000"), 1)
        self.assertEqual(caddyfile.count("import umami"), 2)

    def test_setup_creates_both_websites_with_fixed_ids(self):
        setup = (ROOT / "analytics" / "setup.py").read_text()
        ids = re.findall(r'"id": "([0-9a-f-]{36})", "name": "(\w+)"', setup)
        self.assertEqual([name for _, name in ids], ["Mnemo", "Pixle"])
        deploy = (ROOT / "deploy.sh").read_text()
        self.assertIn("python3 analytics/setup.py", deploy)
        self.assertIn("ensure_secrets analytics/.env UMAMI_DB_PASSWORD UMAMI_APP_SECRET "
                      "UMAMI_SALT UMAMI_ADMIN_PASSWORD", deploy)
