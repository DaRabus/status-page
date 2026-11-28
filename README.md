# status-page

[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)
[![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-ubuntu--slim-blue.svg)](.github/workflows/status-check.yml)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-gh--pages-10b981.svg)](SETUP.md)
[![Python 3 Stdlib](https://img.shields.io/badge/Dependencies-Zero%20(Python%203%20Stdlib)-38bdf8.svg)](.github/scripts/check-health.py)

A lightweight, self-contained healthcheck and status page system powered by **GitHub Actions** and **GitHub Pages** — zero external databases, zero paid SaaS, and zero build dependencies.

## What It Does

- **Automated External Monitoring:** Runs every 15 minutes (`*/15 * * * *`) on GitHub's lightweight `ubuntu-slim` runner using only Python 3's standard library (finishes in seconds with no `pip` or `npm` install).
- **Central Configuration:** Endpoints live in [`.github/status-config.json`](.github/status-config.json), and tunable settings (title, history retention, timeline length, timeouts, concurrency, auto-refresh) live in [`.github/status-settings.json`](.github/status-settings.json). The check schedule lives in [`.github/workflows/status-check.yml`](.github/workflows/status-check.yml) and is automatically reflected on the dashboard.
- **Zero `main` Branch Pollution:** Your configuration stays on `main` while all check results (`status.json`) and the static dashboard (`index.html`) live exclusively on an orphan `gh-pages` branch, pruned to the configured history limit (default **500 checks per endpoint**).
- **No-Spam State-Change Alerting:** Compares each run against the previous state in `status.json` and sends alerts **only** on transitions (`UP -> DOWN` or `DOWN -> UP`) across **all configured channels simultaneously** — **Webhook** (Discord, Slack, ntfy, custom JSON), **SMTP Email**, and/or **Telegram Bot**. Verified active notification channels (`SMTP`, `Telegram`, `Webhook`) are automatically shown in the dashboard header without exposing any credentials.
- **Single-File Dark Dashboard:** Responsive HTML/CSS/JS status page showing an overall system banner, grouped service sections, per-endpoint uptime %, response latency (`ms`), HTTP status codes, and an interactive timeline bar of recent checks.

## How It Works

```text
main branch                           gh-pages branch (orphan)
────────────────────────────          ───────────────────────────
.github/status-config.json    ──┐
.github/status-settings.json  ──┼──▶ GitHub Actions (every 15m)
.github/scripts/check-health.py │       │
.github/templates/index.html  ──┘       ├─ 1. Probe endpoints concurrently
                                        ├─ 2. Compare vs prior status.json
                                        ├─ 3. Alert on UP <-> DOWN changes
                                        └─ 4. Commit & push ──▶ status.json
                                                                index.html
                                                                    │
                                                                    ▼
                                                          GitHub Pages (Live UI)
```

1. **Trigger:** GitHub Actions runs on a 15-minute cron schedule or manual `workflow_dispatch`.
2. **Fetch History:** The workflow checks out `main` (read-only) and clones the orphan `gh-pages` branch into `/tmp/gh-pages` (or initializes it automatically on the very first run).
3. **Probe & Diff:** `check-health.py` loads `.github/status-settings.json`, probes all endpoints in `.github/status-config.json` concurrently, appends results to `status.json`, prunes history to `maxHistory` entries per endpoint, and recalculates uptime percentages.
4. **Alert on Transitions:** If any endpoint changed between `up` and `down`, notifications are sent across all configured channels (Webhook, SMTP, and/or Telegram; unset channels are skipped gracefully).
5. **Publish:** Updated `status.json` and `index.html` are committed to `gh-pages`, and GitHub Pages serves the dashboard directly from `status.json`.

## Why Run Healthchecks from an Independent Stack?

Running healthchecks and hosting the status page on GitHub Actions + GitHub Pages — completely separate from the monitored servers — avoids the classic failure modes of self-hosted monitoring:

- **No single point of failure:** If a server, home ISP connection, power supply, container runtime, or reverse proxy goes down, any monitoring tool running on that same host goes down with it and cannot report the outage.
- **True external perspective:** Checks probe the exact public path a real user takes (DNS resolution, TLS certificates, CDN/edge proxy, reverse proxy routing, and application health endpoints), catching network, DNS, and certificate issues that internal `localhost` or container healthchecks miss.
- **Alerting survives total outages:** State-change alerts (Webhook / SMTP / Telegram) still fire reliably even when an entire host or network drops offline.
- **Status page stays reachable during incidents:** Because `index.html` and `status.json` are served statically from GitHub Pages, the dashboard remains online and shows what is degraded even if every monitored server is unreachable.
- **Zero load on monitored hosts:** Scheduled checks execute externally on `ubuntu-slim` runners every 15 minutes without consuming CPU, memory, or disk on the target servers.

## Why Keep This Repository Public?

- **Free GitHub Actions minutes:** Public repositories receive **unlimited free GitHub Actions minutes** on standard runners. Private repositories on the Free plan are capped at **2,000 minutes/month** — checking every 15 minutes runs ~`2,880` times/month (`1` billed minute per run), which would exhaust a private repo's free quota and incur charges.
- **Free GitHub Pages hosting:** Publishing a static status page via GitHub Pages is free for public repositories (private-repo Pages requires a paid plan).
- **Safe to keep public:** All sensitive credentials (`ALERT_WEBHOOK_URL`, `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, `STATUS_BOT_TELEGRAM_TOKEN`) are stored in encrypted **GitHub Actions Secrets** (with `ALERT_EMAIL_TO`, `ALERT_EMAIL_FROM`, and `TELEGRAM_CHAT_ID` configurable as Actions Variables or Secrets) and are never committed to Git. `.github/status-config.json` only lists public health URLs, and a status page is usually meant to be publicly viewable anyway.

## Fork & Use for Yourself

1. **Fork this repository** (keep the fork **public** for free Actions minutes and Pages).
2. **Edit [`.github/status-config.json`](.github/status-config.json)** with the endpoints you want to monitor (group them however you like with `section`):
   ```json
   [
     {
       "name": "Web App",
       "section": "Production",
       "url": "https://example.com/health",
       "expectedStatus": 200,
       "timeoutSeconds": 10
     },
     {
       "name": "API Gateway",
       "section": "Production",
       "url": "https://api.example.com/healthz",
       "expectedStatus": 200,
       "timeoutSeconds": 10
     }
   ]
   ```
3. *(Optional)* **Tune [`.github/status-settings.json`](.github/status-settings.json)** for your use case:

   | Key | Default | Description |
   | --- | --- | --- |
   | `siteTitle` | `"System Status"` | Page title, dashboard heading, and email header |
   | `siteSubtitle` | `"Live Service Telemetry"` | Eyebrow label above the heading |
   | `statusPageUrl` | `""` | Optional public dashboard URL; adds a button/link inside alert emails when set |
   | `maxHistory` | `500` | Maximum checks retained per endpoint in `status.json` |
   | `timelineSlots` | `50` | Number of recent checks rendered in each timeline bar |
   | `autoRefreshSeconds` | `60` | Browser polling interval for `./status.json` |
   | `defaultTimeoutSeconds` | `10` | Fallback request timeout if omitted on an endpoint |
   | `maxWorkers` | `10` | Max concurrent endpoint probes per run |
   | `userAgent` | `"status-page-healthcheck/1.0"` | `User-Agent` header sent on probes and webhooks |

   To change the check frequency, edit `cron` directly in [`.github/workflows/status-check.yml`](.github/workflows/status-check.yml) (default `'*/15 * * * *'`); the dashboard reads the cadence automatically from the workflow file.

4. **Enable workflow write permissions:** In your fork, go to **Settings -> Actions -> General -> Workflow permissions** and select **Read and write permissions**.
5. **Initialize `gh-pages`:** Open **Actions -> Status Check -> Run workflow** once. The workflow automatically creates the orphan `gh-pages` branch and pushes `index.html` and `status.json`.
6. **Enable GitHub Pages:** Go to **Settings -> Pages -> Build and deployment**, choose **Deploy from a branch**, select **`gh-pages`** / **`/ (root)`**, and click **Save** (see [`SETUP.md`](SETUP.md) to attach a custom domain).
7. *(Optional)* **Add alerting secrets & variables:** Configure `ALERT_WEBHOOK_URL`, SMTP credentials, and/or `STATUS_BOT_TELEGRAM_TOKEN` under **Secrets**, and `ALERT_EMAIL_TO`, `ALERT_EMAIL_FROM`, and/or `TELEGRAM_CHAT_ID` under **Variables** in **Settings -> Secrets and variables -> Actions**. All configured channels notify together on state changes. See [`SETUP.md`](SETUP.md) for the full list.

## Local Testing & Development

You can test healthchecks, alerting, and dashboard UI changes locally in a temporary directory without polluting `main`:

1. **Generate `status.json` and copy the dashboard template** (`--dry-run` skips sending webhook/SMTP alerts):
   ```bash
   mkdir -p /tmp/status-preview
   cp .github/templates/index.html /tmp/status-preview/index.html
   python3 .github/scripts/check-health.py \
     --config .github/status-config.json \
     --settings .github/status-settings.json \
     --status-file /tmp/status-preview/status.json \
     --dry-run
   ```

2. **Serve the preview directory over HTTP** (required because browsers block `fetch("./status.json")` when opening `index.html` via `file://`):
   ```bash
   python3 -m http.server 8000 --directory /tmp/status-preview
   ```
   Open `http://localhost:8000` in your browser.

3. **Iterate on changes:**
   - Re-run `check-health.py` to append new check results and watch the timeline bar populate.
   - After editing [`.github/templates/index.html`](.github/templates/index.html), re-copy it to `/tmp/status-preview/index.html` and refresh the browser.
   - To customize alert emails, edit [`.github/templates/alert-email.html`](.github/templates/alert-email.html) and [`.github/templates/alert-email.txt`](.github/templates/alert-email.txt) (using `${...}` placeholders).
   - To test alerting locally, export `ALERT_WEBHOOK_URL`, SMTP variables, or `STATUS_BOT_TELEGRAM_TOKEN` + `TELEGRAM_CHAT_ID`, flip an endpoint's `"status"` in `/tmp/status-preview/status.json`, and run `check-health.py` without `--dry-run`.

## Repository Structure

- [`.github/status-config.json`](.github/status-config.json) — Endpoint definitions (`name`, `section`, `url`, `expectedStatus`, `timeoutSeconds`).
- [`.github/status-settings.json`](.github/status-settings.json) — Global tunable settings (branding, history retention, timeline slots, timeouts, concurrency).
- [`.github/scripts/check-health.py`](.github/scripts/check-health.py) — Python 3 stdlib healthcheck runner, history pruner, and Webhook/SMTP/Telegram alerter.
- [`.github/templates/index.html`](.github/templates/index.html) — Self-contained dark-mode status page template copied to `gh-pages`.
- [`.github/templates/alert-email.html`](.github/templates/alert-email.html) & [`.github/templates/alert-email.txt`](.github/templates/alert-email.txt) — Multipart HTML and plain-text templates for SMTP state-change alerts.
- [`.github/workflows/status-check.yml`](.github/workflows/status-check.yml) — Scheduled (`*/15 * * * *`) and manual GitHub Actions workflow on `ubuntu-slim`.
- [`SETUP.md`](SETUP.md) — Step-by-step GitHub Pages, repository permissions, and secrets reference.

## License

Released under the [MIT License](LICENSE).
