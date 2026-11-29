# Analytics

Self-hosted [Umami](https://umami.is) 3.5 counts visitors of Mnemo and Pixle,
separately from monitoring. Compose project `vps-analytics`: Umami plus its own
PostgreSQL.

- **Tracking:** each app loads `/insights/script.js` from its own domain. Caddy
  forwards only `/insights/script.js` and `/insights/api/send` to Umami; the
  Umami UI and API are not reachable from the internet.
- **UI:** `127.0.0.1:3001` on the VPS, via SSH tunnel:
  `ssh -N -L 3001:127.0.0.1:3001 mnemo-agent@<vps-host>`, then
  <http://localhost:3001>, user `admin`.

| Website | ID | Snippet in |
| --- | --- | --- |
| Mnemo | `800e37e3-af18-4a93-8271-b47a024e9542` | `mnemo/ui/index.html` |
| Pixle | `15f0f159-ba2d-4aa9-b374-d17e676df064` | `Pixle/frontend/index.html` |

## Visitor identification

No cookies and nothing stored in the browser. Umami identifies a visitor by a
hash of website, IP address, browser (user agent) and a secret salt; it stores
the hash, never the IP. `UMAMI_SALT` is fixed, so a visitor stays the same
across days and months. Browsers sending Do Not Track are not counted, and
query strings are not recorded.

Per visitor Umami stores the hash, country/region/city (looked up from the
IP), browser, OS, device type, screen size and language; per page view the
path, page title and referring site.

Limits: a new IP address or browser counts as a new visitor, so DAU/MAU are
slightly high and retention slightly low. Pixle's `pixle_session` cookie is
deliberately not used: Umami always includes IP and browser in its visitor ID,
so an app ID would not make these four numbers more accurate.

## Setup

`deploy.sh` does everything: it generates `analytics/.env` (`UMAMI_DB_PASSWORD`,
`UMAMI_APP_SECRET`, `UMAMI_SALT`, `UMAMI_ADMIN_PASSWORD`), starts the stack and
runs `setup.py`, which replaces Umami's default password `umami` and creates
both websites with the IDs above. To log in, read the password:

```sh
ssh mnemo-agent@<vps-host> cat vps-infra/analytics/.env
```

Never change `UMAMI_SALT` (every visitor would count as new) or
`UMAMI_DB_PASSWORD` (the database keeps the first one). If you change the admin
password in the UI, update `UMAMI_ADMIN_PASSWORD` too. Data lives in the volume
`vps-analytics_umami_db`.

## Reading the numbers

<p align="center"><img src="../docs/assets/umami-pixle-overview.png" alt="Umami overview for Pixle" width="560"></p>

Open the website (Mnemo or Pixle) in Umami:

| Metric | Where |
| --- | --- |
| DAU | Overview, range *Last 30 days*: **Visitors** per day in the chart |
| MAU | Overview, range *This month* (or *Last 30 days*): **Visitors** |
| Returning users | **Retention**: share of each day's new visitors who came back on days 1–30 |
| D7 retention | **Retention**: the *Day 7* column |

Retention cohorts need at least 8 days of data before Day 7 shows a value.

Umami's own terms on the Overview:

| Term | Meaning |
| --- | --- |
| Visitors | Distinct visitors (by the hash above) in the selected range |
| Visits | Sessions; a new visit starts after 30 minutes of inactivity |
| Views | Page views |
| Bounce rate | Visits with a single page view; says little for these single-page apps |
| Visit duration | Average length of a visit |
| Pages | Paths visited (`/`, `/about`) |
| Sources | Where visitors came from: referring sites and channels (direct, search, social). Empty for direct visits |
| Environment, Location | Browser, OS and device; country, region and city |
