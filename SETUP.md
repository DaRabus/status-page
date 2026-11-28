# Status Page Setup Guide

After forking this repository, edit [`.github/status-config.json`](.github/status-config.json) for your endpoints and [`.github/status-settings.json`](.github/status-settings.json) for global tuning parameters.

This repository runs an automated endpoint health checker on GitHub Actions (`ubuntu-slim`) every 15 minutes and publishes the static dashboard (`index.html`) plus check history (`status.json`) exclusively to an orphan `gh-pages` branch so `main` stays clean.

> **Tip:** Keep your forked repository **public** so scheduled GitHub Actions runs (`~2,880 runs/month` at 15-minute intervals) and GitHub Pages hosting remain **completely free**. Private repositories on the Free plan are limited to 2,000 Actions minutes/month and require a paid plan for GitHub Pages. All secrets stay encrypted in GitHub Actions Secrets.

## 1. Enable Workflow Write Permissions

1. Open your forked repository on GitHub.
2. Go to **Settings -> Actions -> General**.
3. Under **Workflow permissions**, select **Read and write permissions** and click **Save**.

## 2. Initialize the `gh-pages` Branch

You do not need to create `gh-pages` manually — the workflow creates the orphan branch automatically on its first run.

1. Go to **Actions -> Status Check**.
2. Click **Run workflow** -> **Run workflow**.
3. Wait ~15–25 seconds for the job to finish and push `index.html`, `status.json`, and `.nojekyll` to `gh-pages`.

## 3. Enable GitHub Pages

1. Go to **Settings -> Pages**.
2. Under **Build and deployment**:
   - **Source**: `Deploy from a branch`
   - **Branch**: `gh-pages` and folder `/ (root)`
3. Click **Save**.
4. Your status page will be served at: `https://<your-username>.github.io/<repo-name>/`

## 4. Configure a Custom Domain (Optional)

1. **Create the DNS record** at your DNS provider:
   - **Subdomain (recommended, e.g. `status.example.com`):** Add a `CNAME` record with host `status` pointing to `<your-username>.github.io`. If you use Cloudflare, set the proxy status to **DNS only (grey cloud)** so GitHub Pages can issue and auto-renew its Let's Encrypt TLS certificate.
   - **Apex domain (e.g. `example.com`):** Add `A` records pointing to GitHub Pages' IPv4 addresses (`185.199.108.153`, `185.199.109.153`, `185.199.110.153`, `185.199.111.153`) and optionally `AAAA` records (`2606:50c0:8000::153`, `2606:50c0:8001::153`, `2606:50c0:8002::153`, `2606:50c0:8003::153`).
2. **Bind the domain in GitHub Pages:** Go to **Settings -> Pages -> Custom domain**, enter your domain (e.g. `status.example.com`), click **Save**, wait for the DNS check to pass, and enable **Enforce HTTPS**.
3. **Preserved across updates:** Saving a custom domain causes GitHub to commit a `CNAME` file to the root of `gh-pages`. Because [`.github/workflows/status-check.yml`](.github/workflows/status-check.yml) only stages `index.html`, `status.json`, and `.nojekyll` (and clones the existing `gh-pages` branch), your `CNAME` file is preserved on every scheduled run.
4. *(Optional)* Set `"statusPageUrl": "https://status.example.com"` in [`.github/status-settings.json`](.github/status-settings.json) so SMTP alert emails include a direct button/link to your custom domain.

## 5. Configure Alerting Secrets & Variables (Optional)

Alerts are sent **only on state transitions** (`UP -> DOWN` or `DOWN -> UP`), never on steady states or the initial baseline run. Unset channels are skipped gracefully, and **all configured channels are always notified together** on every transition (for example, if both SMTP and Telegram are configured, both fire). Each run also validates configured channels without sending test alerts and displays verified active methods (`SMTP`, `Telegram`, `Webhook`, or `Off`) in the status page header — zero credentials, tokens, chat IDs, hostnames, webhook URLs, or email addresses are ever written to `status.json`.

### Repository Secrets (**Settings -> Secrets and variables -> Actions -> Secrets**)

| Secret | Required For | Example / Notes |
| --- | --- | --- |
| `ALERT_WEBHOOK_URL` | Webhook alerts | Discord, Slack, ntfy, or custom webhook URL accepting JSON `POST` |
| `SMTP_HOST` | Email alerts | e.g. `smtp.gmail.com` or your mail relay host |
| `SMTP_PORT` | Email alerts | `587` (STARTTLS, default if unset) or `465` (SMTPS / SSL) |
| `SMTP_USER` | Email alerts | SMTP username (optional if relay allows unauthenticated local send) |
| `SMTP_PASS` | Email alerts | SMTP password / app password |
| `STATUS_BOT_TELEGRAM_TOKEN` | Telegram alerts | Bot token from `@BotFather` (e.g. `123456789:AA...`) |

### Repository Variables (**Settings -> Secrets and variables -> Actions -> Variables**)

| Variable | Required For | Example / Notes |
| --- | --- | --- |
| `ALERT_EMAIL_TO` | Email alerts | Recipient email(s), comma-separated for multiple (also falls back to a Secret if preferred) |
| `ALERT_EMAIL_FROM` | Email alerts | Optional `From` address (defaults to `SMTP_USER` or `status-page@localhost`; also falls back to a Secret) |
| `TELEGRAM_CHAT_ID` | Telegram alerts | Target Telegram `chat.id` (e.g. `346965883` for private DM or `-100...` for group/channel; comma-separated for multiple; also supports `STATUS_BOT_TELEGRAM_CHAT_ID` or storing as a Secret) |

### Setting up Telegram Bot Alerts

1. **Create a bot:** Message [`@BotFather`](https://t.me/BotFather) on Telegram, run `/newbot`, and copy the bot token.
2. **Start a chat with your bot:** Open your new bot in Telegram and send `/start` (or add the bot to a group/channel where it has permission to post).
3. **Get your `chat.id`:** Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in your browser (or via `curl`) and read `message.chat.id` from the JSON response.
4. **Add GitHub Actions credentials:** In your repository **Settings -> Secrets and variables -> Actions**:
   - Create a **Secret** named `STATUS_BOT_TELEGRAM_TOKEN` containing your bot token.
   - Create a **Variable** (or Secret) named `TELEGRAM_CHAT_ID` containing the `chat.id` (for example `346965883`, or multiple IDs separated by commas).
5. **Verify:** Run **Actions -> Status Check -> Run workflow**. On completion, `Telegram` will appear as an active pill in your status page header (alongside `SMTP` and/or `Webhook` if also configured).

To customize the SMTP email layout or wording, edit [`.github/templates/alert-email.html`](.github/templates/alert-email.html) and [`.github/templates/alert-email.txt`](.github/templates/alert-email.txt).

## 6. Customizing Monitored Endpoints & Settings

Edit [`.github/status-config.json`](.github/status-config.json) on `main`. Each entry supports:

```json
{
  "name": "Service Name",
  "section": "Stack Section Name",
  "url": "https://example.com/health",
  "expectedStatus": 200,
  "timeoutSeconds": 10
}
```

Adjust global dashboard and runner defaults in [`.github/status-settings.json`](.github/status-settings.json) (`siteTitle`, `siteSubtitle`, `statusPageUrl`, `maxHistory`, `timelineSlots`, `autoRefreshSeconds`, `defaultTimeoutSeconds`, `maxWorkers`, `userAgent`). Setting `statusPageUrl` adds a direct dashboard link/button inside SMTP alert emails. To adjust the check frequency, edit `cron` in [`.github/workflows/status-check.yml`](.github/workflows/status-check.yml) (`*/15 * * * *`); the dashboard reads the cadence automatically from that file.

Test locally without sending alerts:

```bash
python3 .github/scripts/check-health.py \
  --config .github/status-config.json \
  --settings .github/status-settings.json \
  --status-file /tmp/status-preview.json \
  --dry-run
```
