"""Telegram delivery: one send-only message, bounded retries, no secret leakage."""

from __future__ import annotations

import time

import requests

API_BASE = "https://api.telegram.org"
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BASE_DELAY_S = 2.0
MAX_RETRY_AFTER_S = 30.0
REQUEST_TIMEOUT_S = 15.0


class NotifyError(Exception):
    """Telegram delivery failed. The message never contains the bot token."""


def _redact(text: str, token: str) -> str:
    if token:
        text = text.replace(token, "***")
    return text


def send_telegram(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    base_delay: float = DEFAULT_BASE_DELAY_S,
    max_retry_after: float = MAX_RETRY_AFTER_S,
    timeout: float = REQUEST_TIMEOUT_S,
    post=requests.post,
    sleep=time.sleep,
) -> int:
    """Send one Telegram message. Returns the Telegram message_id.

    Retries network errors, HTTP 429 (honouring retry_after) and HTTP 5xx with
    exponential backoff. Other 4xx responses are permanent and raise at once.
    """
    url = f"{API_BASE}/bot{bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    last_error = "unknown error"

    for attempt in range(1, max_attempts + 1):
        backoff = base_delay * (2 ** (attempt - 1))

        try:
            response = post(url, data=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"network error ({type(exc).__name__})"
            if attempt == max_attempts:
                break
            sleep(backoff)
            continue

        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}

        if response.status_code == 200 and body.get("ok"):
            result = body.get("result") or {}
            try:
                return int(result.get("message_id", 0))
            except (TypeError, ValueError):
                return 0

        description = _redact(str(body.get("description") or ""), bot_token)[:200]

        if response.status_code == 429:
            last_error = "rate limited by Telegram (HTTP 429)"
            if attempt == max_attempts:
                break
            retry_after = 0.0
            parameters = body.get("parameters")
            if isinstance(parameters, dict):
                try:
                    retry_after = float(parameters.get("retry_after", 0))
                except (TypeError, ValueError):
                    retry_after = 0.0
            sleep(min(max(retry_after, backoff), max_retry_after))
            continue

        if response.status_code >= 500:
            last_error = f"Telegram server error (HTTP {response.status_code})"
            if attempt == max_attempts:
                break
            sleep(backoff)
            continue

        detail = f": {description}" if description else ""
        raise NotifyError(f"Telegram rejected the message (HTTP {response.status_code}{detail}).")

    raise NotifyError(
        f"Telegram message could not be delivered after {max_attempts} attempts: {last_error}."
    )
