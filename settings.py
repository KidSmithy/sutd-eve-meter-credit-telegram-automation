"""Configuration: everything comes from .env (or EVS_*/TELEGRAM_* process environment variables).

.env holds the EVS password and the Telegram bot token in plain text, so it is
gitignored and must be kept private. Nothing in this module logs or prints
secret values.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
ENV_PATH = REPO_ROOT / ".env"

DEFAULT_LOGIN_URL = "https://nus-utown.evs.com.sg/SUTD/"
FALSY = {"0", "false", "no", "off"}


class ConfigError(Exception):
    """A user-fixable configuration problem. Messages never contain secret values."""


@dataclass(frozen=True)
class NotifySettings:
    bot_token: str
    chat_id: str


@dataclass(frozen=True)
class EvsSettings:
    login_url: str
    login_id: str
    password: str
    headless: bool


def parse_env_file(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines. Comments, blank lines, optional quotes and `export ` are allowed."""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def read_settings() -> dict[str, str]:
    """Values from .env, with process environment variables taking precedence."""
    values = parse_env_file(ENV_PATH)
    for key, value in os.environ.items():
        if key.startswith(("EVS_", "TELEGRAM_")):
            values[key] = value
    return values


def data_dir() -> Path:
    """Where state, logs and the run lock live. Override with EVS_DATA_DIR."""
    override = os.environ.get("EVS_DATA_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "evs-credit-bot"
    return Path.home() / ".local" / "share" / "evs-credit-bot"


def load_notify_settings(values: dict[str, str] | None = None) -> NotifySettings:
    values = read_settings() if values is None else values
    problems: list[str] = []

    token = (values.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        problems.append("TELEGRAM_BOT_TOKEN is not set in .env; run setup_credentials.py")

    chat_id = (values.get("TELEGRAM_CHAT_ID") or "").strip()
    if not chat_id:
        problems.append("TELEGRAM_CHAT_ID is not set in .env")
    elif not re.fullmatch(r"-?\d+", chat_id):
        problems.append("TELEGRAM_CHAT_ID in .env must be a numeric Telegram chat ID")

    if problems:
        raise ConfigError("; ".join(problems))
    return NotifySettings(bot_token=token, chat_id=chat_id)


def load_evs_settings(values: dict[str, str] | None = None) -> EvsSettings:
    values = read_settings() if values is None else values
    problems: list[str] = []

    login_id = (values.get("EVS_LOGIN_ID") or "").strip()
    if not login_id:
        problems.append("EVS_LOGIN_ID is not set in .env")

    # Kept verbatim (not stripped) so a quoted password with spaces survives.
    password = values.get("EVS_PASSWORD") or ""
    if not password:
        problems.append("EVS_PASSWORD is not set in .env")

    if problems:
        raise ConfigError("; ".join(problems))

    login_url = (values.get("EVS_LOGIN_URL") or "").strip() or DEFAULT_LOGIN_URL
    headless = (values.get("EVS_HEADLESS") or "1").strip().lower() not in FALSY
    return EvsSettings(
        login_url=login_url,
        login_id=login_id,
        password=password,
        headless=headless,
    )
