"""Idempotent Umami setup, run by deploy.sh after the stack is healthy.

- Replaces Umami's default admin password (umami) with UMAMI_ADMIN_PASSWORD.
- Creates the Mnemo and Pixle websites with fixed IDs. The apps' tracker
  snippets use these IDs, so they never change.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

UMAMI = "http://127.0.0.1:3001"
DEFAULT_PASSWORD = "umami"
WEBSITES = [
    {"id": "800e37e3-af18-4a93-8271-b47a024e9542", "name": "Mnemo", "domain": "mnemo-hub.duckdns.org"},
    {"id": "15f0f159-ba2d-4aa9-b374-d17e676df064", "name": "Pixle", "domain": "pixle.duckdns.org"},
]


def call(method, path, body=None, token=None):
    request = urllib.request.Request(UMAMI + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, None


def login(password):
    status, body = call("POST", "/api/auth/login", {"username": "admin", "password": password})
    return body["token"] if status == 200 else None


def main():
    env = dict(line.split("=", 1) for line in
               Path(__file__).with_name(".env").read_text().splitlines() if "=" in line)
    password = env["UMAMI_ADMIN_PASSWORD"]

    token = login(password)
    if token is None:
        token = login(DEFAULT_PASSWORD)
        if token is None:
            sys.exit("Cannot log in to Umami as admin; set UMAMI_ADMIN_PASSWORD in analytics/.env "
                     "to the current password.")
        status, _ = call("POST", "/api/me/password",
                         {"currentPassword": DEFAULT_PASSWORD, "newPassword": password}, token)
        if status != 200:
            sys.exit(f"Changing Umami's default admin password failed (HTTP {status}).")
        print("Replaced Umami's default admin password.")
        token = login(password)  # the password change invalidates the old token

    for website in WEBSITES:
        # Umami answers 200 with a null body for an unknown website ID.
        status, body = call("GET", f"/api/websites/{website['id']}", token=token)
        if status == 200 and body:
            continue
        status, _ = call("POST", "/api/websites", website, token)
        if status != 200:
            sys.exit(f"Creating the Umami website {website['name']} failed (HTTP {status}).")
        print(f"Created the Umami website {website['name']}.")


if __name__ == "__main__":
    main()
