#!/usr/bin/env python3
"""Lightweight healthcheck runner and state-change alerter using Python stdlib only."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr
import html
import json
import os
import re
import smtplib
import socket
import ssl
import string
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


DEFAULT_SETTINGS: dict[str, Any] = {
    "siteTitle": "System Status",
    "siteSubtitle": "Live Service Telemetry",
    "statusPageUrl": "",
    "maxHistory": 500,
    "timelineSlots": 50,
    "autoRefreshSeconds": 60,
    "defaultTimeoutSeconds": 10.0,
    "maxWorkers": 10,
    "userAgent": "status-page-healthcheck/1.0",
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that stops on 3xx so callers can inspect redirect codes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_DEFAULT_OPENER = urllib.request.build_opener()
_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(value: str) -> str:
    """Convert a string into a lowercase URL-safe identifier."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "service"


def load_settings(path: str) -> dict[str, Any]:
    """Load tunable settings from JSON, falling back to DEFAULT_SETTINGS if absent."""
    merged = dict(DEFAULT_SETTINGS)
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError(f"Settings file at {path} must be a JSON object.")
        merged.update({k: v for k, v in raw.items() if v is not None})

    merged["siteTitle"] = str(merged.get("siteTitle") or DEFAULT_SETTINGS["siteTitle"]).strip() or DEFAULT_SETTINGS["siteTitle"]
    merged["siteSubtitle"] = str(merged.get("siteSubtitle") or DEFAULT_SETTINGS["siteSubtitle"]).strip() or DEFAULT_SETTINGS["siteSubtitle"]
    raw_status_url = str(merged.get("statusPageUrl") or "").strip()
    if raw_status_url.startswith(("http://", "https://")):
        merged["statusPageUrl"] = raw_status_url
    elif raw_status_url and "://" not in raw_status_url and ":" not in raw_status_url.split("/", 1)[0]:
        merged["statusPageUrl"] = f"https://{raw_status_url}"
    else:
        merged["statusPageUrl"] = ""
    merged["maxHistory"] = max(1, int(merged.get("maxHistory", 500)))
    merged["timelineSlots"] = max(1, min(500, int(merged.get("timelineSlots", 50))))
    merged["autoRefreshSeconds"] = max(5, int(merged.get("autoRefreshSeconds", 60)))
    merged["defaultTimeoutSeconds"] = max(1.0, float(merged.get("defaultTimeoutSeconds", 10.0)))
    merged["maxWorkers"] = max(1, int(merged.get("maxWorkers", 10)))
    merged["userAgent"] = str(merged.get("userAgent") or DEFAULT_SETTINGS["userAgent"]).strip() or DEFAULT_SETTINGS["userAgent"]
    return merged


def parse_workflow_schedule(workflow_path: str) -> dict[str, str | None]:
    """Read the cron schedule from a GitHub Actions workflow and derive human labels."""
    fallback: dict[str, str | None] = {
        "cron": None,
        "cadenceShort": "Scheduled",
        "cadenceLong": "on a schedule",
    }
    if not workflow_path or not os.path.exists(workflow_path):
        return fallback

    try:
        with open(workflow_path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return fallback

    match = re.search(r"^\s*-\s*cron:\s*['\"]?([^'\"#\r\n]+?)['\"]?\s*(?:#.*)?$", text, re.MULTILINE)
    if not match:
        return fallback

    expr = match.group(1).strip()
    parts = expr.split()
    if len(parts) != 5:
        return {"cron": expr, "cadenceShort": expr, "cadenceLong": f"on schedule ({expr})"}

    minute, hour, dom, month, dow = parts
    if dom == "*" and month == "*" and dow == "*":
        m_min = re.fullmatch(r"\*/(\d+)", minute)
        if m_min and hour == "*":
            n = max(1, int(m_min.group(1)))
            return {
                "cron": expr,
                "cadenceShort": f"{n} min",
                "cadenceLong": "every minute" if n == 1 else f"every {n} minutes",
            }
        if re.fullmatch(r"\d+", minute):
            if hour == "*":
                return {"cron": expr, "cadenceShort": "1 hr", "cadenceLong": "every hour"}
            m_hr = re.fullmatch(r"\*/(\d+)", hour)
            if m_hr:
                n = max(1, int(m_hr.group(1)))
                return {
                    "cron": expr,
                    "cadenceShort": f"{n} hr",
                    "cadenceLong": "every hour" if n == 1 else f"every {n} hours",
                }
            if re.fullmatch(r"\d+", hour):
                return {"cron": expr, "cadenceShort": "24 hr", "cadenceLong": "daily"}

    return {"cron": expr, "cadenceShort": expr, "cadenceLong": f"on schedule ({expr})"}


def load_config(path: str, default_timeout: float = 10.0) -> list[dict[str, Any]]:
    """Load and validate the endpoint configuration array."""
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"Config at {path} must be a JSON array.")
    validated: list[dict[str, Any]] = []
    for idx, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"Config entry at index {idx} must be an object.")
        name = str(item.get("name", "")).strip()
        url = str(item.get("url", "")).strip()
        if not name or not url:
            raise ValueError(f"Config entry at index {idx} requires 'name' and 'url'.")
        section = str(item.get("section", "Services")).strip() or "Services"
        expected_status = int(item.get("expectedStatus", 200))
        timeout_seconds = float(item.get("timeoutSeconds", default_timeout))
        validated.append(
            {
                "name": name,
                "section": section,
                "url": url,
                "expectedStatus": expected_status,
                "timeoutSeconds": max(1.0, timeout_seconds),
            }
        )
    return validated


def load_previous_status(path: str) -> dict[str, Any]:
    """Load prior status.json if present and valid; return empty dict otherwise."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[warn] Could not read existing status file {path}: {exc}", file=sys.stderr)
        return {}


def check_endpoint(endpoint: dict[str, Any], user_agent: str = "status-page-healthcheck/1.0") -> dict[str, Any]:
    """Probe a single HTTP endpoint and measure response status and latency."""
    url = endpoint["url"]
    expected = endpoint["expectedStatus"]
    timeout = endpoint["timeoutSeconds"]
    checked_at = utc_now_iso()

    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": user_agent,
            "Accept": "*/*",
        },
    )
    opener = _NO_REDIRECT_OPENER if 300 <= expected < 400 else _DEFAULT_OPENER

    http_code = 0
    error_msg: str | None = None
    started = time.perf_counter()

    try:
        with opener.open(req, timeout=timeout) as resp:
            http_code = int(resp.getcode() or 0)
    except urllib.error.HTTPError as exc:
        http_code = int(exc.code or 0)
        if http_code != expected:
            error_msg = f"HTTP {http_code}: {exc.reason}"
    except urllib.error.URLError as exc:
        error_msg = str(exc.reason)
    except (TimeoutError, OSError) as exc:
        error_msg = str(exc)

    elapsed_ms = max(1, round((time.perf_counter() - started) * 1000))
    status = "up" if http_code == expected else "down"
    if status == "down" and error_msg is None:
        error_msg = f"Expected HTTP {expected}, got {http_code}"

    return {
        "endpoint": endpoint,
        "status": status,
        "httpCode": http_code,
        "responseMs": elapsed_ms,
        "error": error_msg,
        "checkedAt": checked_at,
    }


def write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    """Atomically write JSON payload to path, creating parent directories if needed."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    os.replace(tmp_path, path)


def build_alert_text(transition: dict[str, Any]) -> str:
    """Format a concise single-line summary for webhook chat integrations."""
    tag = "DOWN" if transition["status"] == "down" else "RECOVERED"
    code_str = str(transition["httpCode"]) if transition["httpCode"] else "ERR"
    return (
        f"[{tag}] {transition['section']} — {transition['name']} "
        f"(HTTP {code_str}, {transition['responseMs']}ms) {transition['url']}"
    )


def send_webhook_alert(
    webhook_url: str,
    transition: dict[str, Any],
    user_agent: str = "status-page-healthcheck/1.0",
) -> None:
    """POST a JSON state-change payload to ALERT_WEBHOOK_URL."""
    summary = build_alert_text(transition)
    payload = {
        "service": transition["name"],
        "section": transition["section"],
        "status": transition["status"].upper(),
        "previousStatus": transition["previousStatus"].upper(),
        "httpCode": transition["httpCode"],
        "expectedStatus": transition["expectedStatus"],
        "responseMs": transition["responseMs"],
        "timestamp": transition["checkedAt"],
        "url": transition["url"],
        "error": transition["error"],
        "content": summary,
        "text": summary,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": user_agent,
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"Webhook returned HTTP {resp.status}")


def render_alert_email(
    transition: dict[str, Any],
    settings: dict[str, Any] | None = None,
    template_dir: str = ".github/templates",
) -> tuple[str, str, str | None]:
    """Render subject, plain-text body, and optional HTML body from email templates."""
    cfg = settings or DEFAULT_SETTINGS
    is_down = transition["status"] == "down"
    tag = "DOWN" if is_down else "RECOVERED"
    headline = "Service Outage Detected" if is_down else "Service Recovered"
    subject = f"[{tag}] {transition['section']} — {transition['name']}"

    http_code_str = str(transition["httpCode"]) if transition["httpCode"] else "Connection Error"
    error_val = str(transition.get("error") or "").strip()
    status_page_url = str(cfg.get("statusPageUrl") or "").strip()

    error_line = f"Error:    {error_val}\n" if error_val else ""
    status_page_line = f"\nStatus Page: {status_page_url}\n" if status_page_url else ""

    text_vars = {
        "site_title": str(cfg.get("siteTitle") or DEFAULT_SETTINGS["siteTitle"]),
        "headline": headline,
        "tag": tag,
        "service": str(transition["name"]),
        "section": str(transition["section"]),
        "status": str(transition["status"]).upper(),
        "previous_status": str(transition["previousStatus"]).upper(),
        "url": str(transition["url"]),
        "http_code": http_code_str,
        "expected_status": str(transition["expectedStatus"]),
        "response_ms": str(transition["responseMs"]),
        "timestamp": str(transition["checkedAt"]),
        "error": error_val,
        "error_line": error_line,
        "status_page_url": status_page_url,
        "status_page_line": status_page_line,
    }

    txt_path = os.path.join(template_dir, "alert-email.txt") if template_dir else ""
    if txt_path and os.path.exists(txt_path):
        with open(txt_path, "r", encoding="utf-8") as fh:
            text_body = string.Template(fh.read()).safe_substitute(text_vars)
    else:
        fallback_tpl = (
            "${site_title} — ${headline}\n\n"
            "Service:  ${service}\n"
            "Section:  ${section}\n"
            "Status:   ${previous_status} -> ${status}\n"
            "URL:      ${url}\n"
            "HTTP:     ${http_code} (expected ${expected_status})\n"
            "Latency:  ${response_ms} ms\n"
            "Time:     ${timestamp}\n"
            "${error_line}${status_page_line}"
        )
        text_body = string.Template(fallback_tpl).safe_substitute(text_vars)

    html_body: str | None = None
    html_path = os.path.join(template_dir, "alert-email.html") if template_dir else ""
    if html_path and os.path.exists(html_path):
        accent_color = "#ef4444" if is_down else "#10b981"
        pill_bg = "#2c1418" if is_down else "#0d2922"
        pill_border = "#7f1d1d" if is_down else "#065f46"

        error_block = ""
        if error_val:
            error_block = (
                '<div style="margin-top:14px;padding:12px 14px;border-radius:8px;'
                'background-color:#2c1418;border:1px solid #7f1d1d;color:#fecaca;'
                "font-size:13px;font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;\">"
                f"<strong>Error:</strong> {html.escape(error_val, quote=True)}</div>"
            )

        status_page_block = ""
        if status_page_url:
            escaped_page_url = html.escape(status_page_url, quote=True)
            status_page_block = (
                '<div style="margin-top:18px;">'
                f'<a href="{escaped_page_url}" style="display:inline-block;padding:10px 16px;'
                "border-radius:8px;background-color:#151b26;border:1px solid #334155;"
                "color:#f1f5f9;font-size:13px;font-weight:600;text-decoration:none;\">"
                "View Status Dashboard &rarr;</a></div>"
            )

        html_vars = {
            key: html.escape(val, quote=True)
            for key, val in text_vars.items()
        }
        html_vars.update(
            {
                "accent_color": accent_color,
                "pill_bg": pill_bg,
                "pill_border": pill_border,
                "error_block": error_block,
                "status_page_block": status_page_block,
            }
        )
        with open(html_path, "r", encoding="utf-8") as fh:
            html_body = string.Template(fh.read()).safe_substitute(html_vars)

    return subject, text_body, html_body


def is_valid_email(value: str, allow_localhost: bool = False) -> bool:
    """Return True if value parses as a syntactically valid email address."""
    _, addr = parseaddr(value.strip())
    if not addr or any(ch.isspace() for ch in addr) or addr.count("@") != 1:
        return False
    local, domain = addr.split("@", 1)
    if not local or not domain:
        return False
    if allow_localhost and domain.lower() == "localhost":
        return True
    return "." in domain and not domain.startswith(".") and not domain.endswith(".")


def load_smtp_config() -> tuple[dict[str, Any] | None, bool, str | None]:
    """Load and validate SMTP settings from env without logging secrets."""
    smtp_host = os.environ.get("SMTP_HOST", "").strip()
    smtp_user = os.environ.get("SMTP_USER", "").strip()
    smtp_pass = os.environ.get("SMTP_PASS", "").strip()
    email_to_raw = os.environ.get("ALERT_EMAIL_TO", "").strip()

    configured = any([smtp_host, smtp_user, smtp_pass, email_to_raw])
    if not configured:
        return None, False, None

    if not smtp_host:
        return None, True, "SMTP_HOST unset"

    recipients = [addr.strip() for addr in email_to_raw.split(",") if addr.strip()]
    if not recipients or not all(is_valid_email(addr) for addr in recipients):
        return None, True, "ALERT_EMAIL_TO missing or invalid"

    port_raw = os.environ.get("SMTP_PORT", "").strip()
    if port_raw:
        try:
            smtp_port = int(port_raw)
        except ValueError:
            return None, True, "SMTP_PORT invalid"
        if not (1 <= smtp_port <= 65535):
            return None, True, "SMTP_PORT invalid"
    else:
        smtp_port = 587

    if bool(smtp_user) != bool(smtp_pass):
        return None, True, "incomplete SMTP_USER/SMTP_PASS"

    email_from = os.environ.get("ALERT_EMAIL_FROM", "").strip() or smtp_user or "status-page@localhost"
    if not is_valid_email(email_from, allow_localhost=True):
        return None, True, "ALERT_EMAIL_FROM invalid"

    return (
        {
            "host": smtp_host,
            "port": smtp_port,
            "user": smtp_user,
            "password": smtp_pass,
            "recipients": recipients,
            "email_from": email_from,
        },
        True,
        None,
    )


def open_smtp_connection(cfg: dict[str, Any], timeout: float = 15.0) -> smtplib.SMTP:
    """Open an authenticated TLS SMTP connection using validated settings."""
    context = ssl.create_default_context()
    if cfg["port"] == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=timeout, context=context)
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=timeout)

    try:
        server.ehlo()
        if cfg["port"] != 465:
            server.starttls(context=context)
            server.ehlo()
        if cfg["user"] and cfg["password"]:
            server.login(cfg["user"], cfg["password"])
    except Exception:
        try:
            server.close()
        except Exception:
            pass
        raise
    return server


def validate_smtp_channel(timeout: float = 10.0) -> dict[str, Any]:
    """Verify SMTP configuration and credentials via a read-only NOOP handshake."""
    cfg, configured, reason = load_smtp_config()
    if not configured:
        return {"label": "SMTP", "configured": False, "valid": False}
    if cfg is None:
        print(f"[warn] SMTP configuration invalid ({reason}).", file=sys.stderr)
        return {"label": "SMTP", "configured": True, "valid": False}

    try:
        with open_smtp_connection(cfg, timeout=timeout) as server:
            code, _ = server.noop()
            if not (200 <= int(code) < 300):
                raise smtplib.SMTPException(f"Unexpected NOOP response {code}")
        print("[info] SMTP notification channel verified.")
        return {"label": "SMTP", "configured": True, "valid": True}
    except smtplib.SMTPAuthenticationError:
        print("[warn] SMTP validation failed: authentication error.", file=sys.stderr)
    except (smtplib.SMTPException, ssl.SSLError, OSError, TimeoutError) as exc:
        print(f"[warn] SMTP validation failed ({type(exc).__name__}).", file=sys.stderr)
    return {"label": "SMTP", "configured": True, "valid": False}


def validate_webhook_channel(
    user_agent: str = "status-page-healthcheck/1.0",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Verify ALERT_WEBHOOK_URL without sending a webhook alert payload."""
    webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return {"label": "Webhook", "configured": False, "valid": False}

    try:
        parsed = urllib.parse.urlparse(webhook_url)
        port = parsed.port
    except ValueError:
        print("[warn] Webhook configuration invalid (malformed URL).", file=sys.stderr)
        return {"label": "Webhook", "configured": True, "valid": False}

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        print("[warn] Webhook configuration invalid (malformed URL).", file=sys.stderr)
        return {"label": "Webhook", "configured": True, "valid": False}

    host = parsed.hostname.lower()
    if host in ("discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com") and re.match(
        r"^/api(?:/v\d+)?/webhooks/\d+/[^/\s]+/?$", parsed.path
    ):
        req = urllib.request.Request(
            webhook_url,
            method="GET",
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if int(resp.status) == 200:
                    print("[info] Webhook notification channel verified.")
                    return {"label": "Webhook", "configured": True, "valid": True}
                print(f"[warn] Webhook validation failed (HTTP {resp.status}).", file=sys.stderr)
        except urllib.error.HTTPError as exc:
            print(f"[warn] Webhook validation failed (HTTP {exc.code}).", file=sys.stderr)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            print(f"[warn] Webhook validation failed ({type(exc).__name__}).", file=sys.stderr)
        return {"label": "Webhook", "configured": True, "valid": False}

    if host == "hooks.slack.com" and not re.match(r"^/services/[^/\s]+/[^/\s]+/[^/\s]+/?$", parsed.path):
        print("[warn] Webhook configuration invalid (Slack webhook path).", file=sys.stderr)
        return {"label": "Webhook", "configured": True, "valid": False}

    target_port = port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((parsed.hostname, target_port), timeout=timeout) as sock:
            if parsed.scheme == "https":
                context = ssl.create_default_context()
                with context.wrap_socket(sock, server_hostname=parsed.hostname):
                    pass
        print("[info] Webhook notification channel verified.")
        return {"label": "Webhook", "configured": True, "valid": True}
    except (ssl.SSLError, OSError, TimeoutError) as exc:
        print(f"[warn] Webhook validation failed ({type(exc).__name__}).", file=sys.stderr)
        return {"label": "Webhook", "configured": True, "valid": False}


def is_valid_telegram_chat_id(value: str) -> bool:
    """Return True if value is a valid Telegram numeric chat ID or @username."""
    return (
        re.fullmatch(r"-?[1-9]\d*", value) is not None
        or re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,}", value) is not None
    )


def load_telegram_config() -> tuple[dict[str, Any] | None, bool, str | None]:
    """Load and validate Telegram bot token and chat IDs from env without logging secrets."""
    token = os.environ.get("STATUS_BOT_TELEGRAM_TOKEN", "").strip()
    chat_id_raw = (
        os.environ.get("TELEGRAM_CHAT_ID", "")
        or os.environ.get("STATUS_BOT_TELEGRAM_CHAT_ID", "")
    ).strip()

    configured = bool(token or chat_id_raw)
    if not configured:
        return None, False, None

    if not token:
        return None, True, "STATUS_BOT_TELEGRAM_TOKEN unset"

    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
        return None, True, "STATUS_BOT_TELEGRAM_TOKEN format invalid"

    chat_ids = [cid.strip() for cid in chat_id_raw.split(",") if cid.strip()]
    if not chat_ids or not all(is_valid_telegram_chat_id(cid) for cid in chat_ids):
        return None, True, "TELEGRAM_CHAT_ID missing or invalid"

    return {"token": token, "chat_ids": chat_ids}, True, None


def telegram_api_call(
    token: str,
    method: str,
    payload: dict[str, Any] | None = None,
    user_agent: str = "status-page-healthcheck/1.0",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Call a Telegram Bot API method and return the decoded JSON payload."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    if payload is None:
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
            },
        )
    else:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": user_agent,
                "Accept": "application/json",
            },
        )

    with urllib.request.urlopen(req, timeout=timeout) as resp:
        parsed = json.loads(resp.read().decode("utf-8"))
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        raise RuntimeError(f"Telegram API {method} returned error")
    return parsed


def validate_telegram_channel(
    user_agent: str = "status-page-healthcheck/1.0",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Verify Telegram bot token and chat IDs via read-only getMe/getChat calls."""
    cfg, configured, reason = load_telegram_config()
    if not configured:
        return {"label": "Telegram", "configured": False, "valid": False}
    if cfg is None:
        print(f"[warn] Telegram configuration invalid ({reason}).", file=sys.stderr)
        return {"label": "Telegram", "configured": True, "valid": False}

    try:
        telegram_api_call(cfg["token"], "getMe", payload=None, user_agent=user_agent, timeout=timeout)
        for chat_id in cfg["chat_ids"]:
            telegram_api_call(
                cfg["token"],
                "getChat",
                payload={"chat_id": chat_id},
                user_agent=user_agent,
                timeout=timeout,
            )
        print("[info] Telegram notification channel verified.")
        return {"label": "Telegram", "configured": True, "valid": True}
    except urllib.error.HTTPError as exc:
        print(f"[warn] Telegram validation failed (HTTP {exc.code}).", file=sys.stderr)
    except (urllib.error.URLError, json.JSONDecodeError, RuntimeError, OSError, TimeoutError) as exc:
        print(f"[warn] Telegram validation failed ({type(exc).__name__}).", file=sys.stderr)
    return {"label": "Telegram", "configured": True, "valid": False}


def validate_notification_channels(user_agent: str = "status-page-healthcheck/1.0") -> dict[str, Any]:
    """Validate all supported alerting channels and return public-safe status metadata."""
    channels = {
        "smtp": validate_smtp_channel(),
        "telegram": validate_telegram_channel(user_agent=user_agent),
        "webhook": validate_webhook_channel(user_agent=user_agent),
    }
    active = [name for name, info in channels.items() if info["valid"]]
    return {
        "active": active,
        "channels": channels,
    }


def build_telegram_html(transition: dict[str, Any], settings: dict[str, Any] | None = None) -> str:
    """Format an HTML-escaped state-change alert message for Telegram."""
    cfg = settings or DEFAULT_SETTINGS
    is_down = transition["status"] == "down"
    icon = "\U0001f534" if is_down else "\U0001f7e2"
    tag = "DOWN" if is_down else "RECOVERED"
    http_code_str = str(transition["httpCode"]) if transition["httpCode"] else "Connection Error"
    error_val = str(transition.get("error") or "").strip()
    status_page_url = str(cfg.get("statusPageUrl") or "").strip()

    lines = [
        f"{icon} <b>[{tag}] {html.escape(str(transition['section']), quote=True)} — {html.escape(str(transition['name']), quote=True)}</b>",
        f"<b>Status:</b> {html.escape(str(transition['previousStatus']).upper(), quote=True)} \u2192 {html.escape(str(transition['status']).upper(), quote=True)}",
        f"<b>HTTP:</b> <code>{html.escape(http_code_str, quote=True)}</code> (expected <code>{html.escape(str(transition['expectedStatus']), quote=True)}</code>)",
        f"<b>Latency:</b> <code>{html.escape(str(transition['responseMs']), quote=True)} ms</code>",
        f"<b>URL:</b> {html.escape(str(transition['url']), quote=True)}",
    ]
    if error_val:
        lines.append(f"<b>Error:</b> <code>{html.escape(error_val, quote=True)}</code>")
    lines.append(f"<b>Time:</b> <code>{html.escape(str(transition['checkedAt']), quote=True)}</code>")
    if status_page_url:
        escaped_page_url = html.escape(status_page_url, quote=True)
        lines.append(f'<a href="{escaped_page_url}">View Status Dashboard</a>')
    return "\n".join(lines)


def send_telegram_alerts(
    transitions: list[dict[str, Any]],
    user_agent: str = "status-page-healthcheck/1.0",
    settings: dict[str, Any] | None = None,
) -> None:
    """Send state-change messages via Telegram Bot API if token and chat ID are set."""
    cfg, configured, reason = load_telegram_config()
    if not configured:
        print("[info] Telegram alerting skipped (STATUS_BOT_TELEGRAM_TOKEN or TELEGRAM_CHAT_ID unset).")
        return
    if cfg is None:
        print(f"[info] Telegram alerting skipped ({reason}).")
        return

    for tr in transitions:
        tag = "DOWN" if tr["status"] == "down" else "RECOVERED"
        text_html = build_telegram_html(tr, settings=settings)
        for chat_id in cfg["chat_ids"]:
            try:
                telegram_api_call(
                    cfg["token"],
                    "sendMessage",
                    payload={
                        "chat_id": chat_id,
                        "text": text_html,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                    user_agent=user_agent,
                    timeout=15.0,
                )
                print(f"[alert] Telegram message sent for {tr['name']} ({tag}).")
            except urllib.error.HTTPError as exc:
                print(f"[error] Telegram alert failed for {tr['name']} (HTTP {exc.code}).", file=sys.stderr)
            except Exception as exc:
                print(f"[error] Telegram alert failed for {tr['name']} ({type(exc).__name__}).", file=sys.stderr)


def send_smtp_alerts(
    transitions: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
    template_dir: str = ".github/templates",
) -> None:
    """Send state-change emails via SMTP if SMTP_HOST and ALERT_EMAIL_TO are set."""
    cfg, configured, reason = load_smtp_config()
    if not configured:
        print("[info] SMTP alerting skipped (SMTP_HOST or ALERT_EMAIL_TO unset).")
        return
    if cfg is None:
        print(f"[info] SMTP alerting skipped ({reason}).")
        return

    try:
        with open_smtp_connection(cfg, timeout=15.0) as server:
            for tr in transitions:
                tag = "DOWN" if tr["status"] == "down" else "RECOVERED"
                subject, text_body, html_body = render_alert_email(
                    tr,
                    settings=settings,
                    template_dir=template_dir,
                )
                msg = EmailMessage()
                msg["Subject"] = subject
                msg["From"] = cfg["email_from"]
                msg["To"] = ", ".join(cfg["recipients"])
                msg.set_content(text_body)
                if html_body is not None:
                    msg.add_alternative(html_body, subtype="html")
                server.send_message(msg)
                print(f"[alert] SMTP email sent for {tr['name']} ({tag}).")
    except Exception as exc:
        print(f"[error] SMTP alert delivery failed: {exc}", file=sys.stderr)


def dispatch_alerts(
    transitions: list[dict[str, Any]],
    dry_run: bool,
    user_agent: str = "status-page-healthcheck/1.0",
    settings: dict[str, Any] | None = None,
    template_dir: str = ".github/templates",
) -> None:
    """Send notifications for UP<->DOWN transitions via configured channels."""
    if not transitions:
        return
    if dry_run:
        for tr in transitions:
            print(
                f"[dry-run] Would alert: {tr['section']} / {tr['name']} "
                f"{tr['previousStatus'].upper()} -> {tr['status'].upper()}"
            )
        return

    webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        for tr in transitions:
            try:
                send_webhook_alert(webhook_url, tr, user_agent=user_agent)
                print(
                    f"[alert] Webhook sent for {tr['name']} "
                    f"({tr['previousStatus'].upper()} -> {tr['status'].upper()})."
                )
            except Exception as exc:
                print(f"[error] Webhook alert failed for {tr['name']}: {exc}", file=sys.stderr)
    else:
        print("[info] Webhook alerting skipped (ALERT_WEBHOOK_URL unset).")

    try:
        send_smtp_alerts(transitions, settings=settings, template_dir=template_dir)
    except Exception as exc:
        print(f"[error] SMTP alert delivery failed ({type(exc).__name__}).", file=sys.stderr)

    try:
        send_telegram_alerts(transitions, user_agent=user_agent, settings=settings)
    except Exception as exc:
        print(f"[error] Telegram alert delivery failed ({type(exc).__name__}).", file=sys.stderr)


def run_checks(
    config_path: str,
    status_path: str,
    settings_path: str = ".github/status-settings.json",
    max_history: int | None = None,
    dry_run: bool = False,
    email_template_dir: str = ".github/templates",
    workflow_path: str = ".github/workflows/status-check.yml",
) -> int:
    """Execute health checks, update history in status_path, and alert on transitions."""
    settings = load_settings(settings_path)
    schedule = parse_workflow_schedule(workflow_path)
    effective_max_history = max(1, max_history) if max_history is not None else settings["maxHistory"]
    endpoints = load_config(config_path, default_timeout=settings["defaultTimeoutSeconds"])

    prev_data = load_previous_status(status_path)
    prev_list = prev_data.get("endpoints", []) if isinstance(prev_data.get("endpoints"), list) else []

    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    by_url: dict[str, dict[str, Any]] = {}
    for item in prev_list:
        if not isinstance(item, dict):
            continue
        sec = str(item.get("section", "Services"))
        name = str(item.get("name", ""))
        url = str(item.get("url", ""))
        if name:
            by_key[(sec, name)] = item
        if url:
            by_url[url] = item

    workers = min(settings["maxWorkers"], max(1, len(endpoints)))
    user_agent = settings["userAgent"]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda ep: check_endpoint(ep, user_agent=user_agent), endpoints))

    updated_endpoints: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []

    for res in results:
        ep = res["endpoint"]
        prev_ep = by_key.get((ep["section"], ep["name"])) or by_url.get(ep["url"]) or {}
        prev_status = prev_ep.get("status")
        prev_history = prev_ep.get("history", [])
        if not isinstance(prev_history, list):
            prev_history = []

        entry: dict[str, Any] = {
            "t": res["checkedAt"],
            "s": res["status"],
            "c": res["httpCode"],
            "ms": res["responseMs"],
        }
        if res["error"]:
            entry["e"] = res["error"]

        history = (prev_history + [entry])[-effective_max_history:]
        up_count = sum(1 for item in history if isinstance(item, dict) and item.get("s") == "up")
        uptime_pct = round(100.0 * up_count / len(history), 2) if history else 0.0

        changed = prev_status in ("up", "down") and prev_status != res["status"]
        last_change_at = res["checkedAt"] if changed else (prev_ep.get("lastChangeAt") or res["checkedAt"])

        if changed:
            transitions.append(
                {
                    "section": ep["section"],
                    "name": ep["name"],
                    "url": ep["url"],
                    "status": res["status"],
                    "previousStatus": prev_status,
                    "httpCode": res["httpCode"],
                    "expectedStatus": ep["expectedStatus"],
                    "responseMs": res["responseMs"],
                    "error": res["error"],
                    "checkedAt": res["checkedAt"],
                }
            )

        updated_endpoints.append(
            {
                "id": slugify(f"{ep['section']}-{ep['name']}"),
                "section": ep["section"],
                "name": ep["name"],
                "url": ep["url"],
                "expectedStatus": ep["expectedStatus"],
                "status": res["status"],
                "httpCode": res["httpCode"],
                "responseMs": res["responseMs"],
                "error": res["error"],
                "checkedAt": res["checkedAt"],
                "lastChangeAt": last_change_at,
                "uptimePercent": uptime_pct,
                "history": history,
            }
        )

    up_total = sum(1 for item in updated_endpoints if item["status"] == "up")
    if updated_endpoints and up_total == len(updated_endpoints):
        overall = "operational"
    elif updated_endpoints and up_total == 0:
        overall = "outage"
    else:
        overall = "degraded"

    notifications = validate_notification_channels(user_agent=user_agent)

    payload = {
        "schemaVersion": 1,
        "generatedAt": utc_now_iso(),
        "overallStatus": overall,
        "schedule": schedule,
        "notifications": notifications,
        "settings": {
            "siteTitle": settings["siteTitle"],
            "siteSubtitle": settings["siteSubtitle"],
            "maxHistory": effective_max_history,
            "timelineSlots": settings["timelineSlots"],
            "autoRefreshSeconds": settings["autoRefreshSeconds"],
        },
        "endpoints": updated_endpoints,
    }
    write_json_atomic(status_path, payload)

    active_labels = [notifications["channels"][k]["label"] for k in notifications["active"]]
    print(f"Active notifications: {', '.join(active_labels) if active_labels else 'none'}")
    print(f"Health check summary ({overall}): {up_total}/{len(updated_endpoints)} operational")
    for item in updated_endpoints:
        marker = " [CHANGED]" if any(t["name"] == item["name"] and t["section"] == item["section"] for t in transitions) else ""
        print(
            f"  - [{item['status'].upper():4s}] {item['section']} / {item['name']} "
            f"(HTTP {item['httpCode']}, {item['responseMs']}ms){marker}"
        )

    dispatch_alerts(
        transitions,
        dry_run=dry_run,
        user_agent=user_agent,
        settings=settings,
        template_dir=email_template_dir,
    )
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description="Run endpoint health checks and update status.json.")
    parser.add_argument("--config", default=".github/status-config.json", help="Path to status-config.json")
    parser.add_argument("--settings", default=".github/status-settings.json", help="Path to status-settings.json")
    parser.add_argument("--email-template-dir", default=".github/templates", help="Directory containing alert-email.txt and alert-email.html")
    parser.add_argument("--workflow", default=".github/workflows/status-check.yml", help="Path to GitHub Actions workflow YAML to read cron schedule")
    parser.add_argument("--status-file", default="status.json", help="Path to output status.json")
    parser.add_argument("--max-history", type=int, default=None, help="Override maxHistory from status-settings.json")
    parser.add_argument("--dry-run", action="store_true", help="Write status file without sending alerts")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    args = parse_args(argv if argv is not None else sys.argv[1:])
    return run_checks(
        config_path=args.config,
        status_path=args.status_file,
        settings_path=args.settings,
        max_history=args.max_history,
        dry_run=args.dry_run,
        email_template_dir=args.email_template_dir,
        workflow_path=args.workflow,
    )


if __name__ == "__main__":
    raise SystemExit(main())
