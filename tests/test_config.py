import ipaddress
import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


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

    def test_static_routes_are_configured(self):
        caddyfile = (ROOT / "Caddyfile").read_text()
        self.assertIn("bluesbird.duckdns.org {", caddyfile)
        self.assertIn("root * /srv/bluesbird/website", caddyfile)
        self.assertIn("handle_path /puzzles/*", caddyfile)
        self.assertIn("root * /srv/pixle/puzzles/public", caddyfile)
        self.assertNotIn("/opt/mnemo/", caddyfile)


if __name__ == "__main__":
    unittest.main()
