"""One-time local setup helper.

    .venv\\Scripts\\python.exe setup_credentials.py               interactive setup
    .venv\\Scripts\\python.exe setup_credentials.py find-chat-id  list chats that messaged your bot
    .venv\\Scripts\\python.exe setup_credentials.py test          send a test Telegram message

All settings and secrets (EVS password, Telegram bot token) are written to
.env, which is gitignored and must be kept private. The password and token
prompts use hidden input so they are not shown on screen.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys

import requests

import settings as cfg
from notify import NotifyError, send_telegram

ENV_ORDER = (
    "EVS_LOGIN_ID",
    "EVS_PASSWORD",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "EVS_SCHEDULE_TIME",
    "EVS_LOGIN_URL",
    "EVS_HEADLESS",
)
SCHEDULE_TIME_RE = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")


def _prompt(label: str, default: str = "") -> str:
    shown = f" [{default}]" if default else ""
    while True:
        answer = input(f"{label}{shown}: ").strip()
        if answer or default:
            return answer or default
        print("  A value is required.")


def _secret_prompt(label: str, has_existing: bool) -> str:
    hint = "leave blank to keep the current value" if has_existing else "input is hidden"
    while True:
        answer = getpass.getpass(f"{label} ({hint}): ")
        if answer:
            return answer
        if has_existing:
            return ""
        print("  A value is required.")


def _env_value(value: str) -> str:
    """Quote values with leading/trailing whitespace or quotes so they survive parsing."""
    if value != value.strip() or value[:1] in "\"'":
        return '"' + value + '"'
    return value


def write_env(values: dict[str, str]) -> None:
    lines = [
        "# Local configuration for the EVS credit bot. KEEP THIS FILE PRIVATE.",
        "# Gitignored. Contains the EVS password and Telegram bot token in plain text.",
        "# Do not commit, paste or share this file.",
        "",
    ]
    for key in ENV_ORDER:
        value = values.get(key)
        if value:
            lines.append(f"{key}={_env_value(value)}")
    cfg.ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _send_test(token: str, chat_id: str) -> bool:
    try:
        message_id = send_telegram(
            token, chat_id,
            "✅ EVS credit bot: setup test message. Daily credit updates will arrive here.",
            max_attempts=3,
        )
    except NotifyError as exc:
        print(f"Test message FAILED: {exc}")
        return False
    print(f"Test message delivered (message_id={message_id}).")
    return True


def cmd_setup(_args) -> int:
    existing = cfg.parse_env_file(cfg.ENV_PATH)
    print("EVS credit bot setup. Press Enter to accept a shown default or keep an existing value.\n")

    login_id = _prompt("EVS Login ID", existing.get("EVS_LOGIN_ID", ""))
    print("EVS password and Telegram bot token are written to .env (plain text, gitignored). Prompts are hidden.")
    password = _secret_prompt("EVS password", bool(existing.get("EVS_PASSWORD")))
    print("Telegram bot token: create a bot with BotFather in Telegram and paste the token here.")
    token = _secret_prompt("Telegram bot token", bool(existing.get("TELEGRAM_BOT_TOKEN")))
    print("Telegram chat ID: send any message to your bot, then run")
    print("  .venv\\Scripts\\python.exe setup_credentials.py find-chat-id")
    print("to see your numeric chat ID.")
    chat_id = _prompt("Telegram numeric chat ID", existing.get("TELEGRAM_CHAT_ID", ""))
    if not re.fullmatch(r"-?\d+", chat_id):
        print("ERROR: the chat ID must contain digits only (it can start with a minus sign).")
        return 1

    schedule_time = _prompt("Daily run time, local 24-hour HH:MM", existing.get("EVS_SCHEDULE_TIME", "") or "16:00")
    if not SCHEDULE_TIME_RE.fullmatch(schedule_time):
        print("ERROR: the run time must be 24-hour HH:MM, for example 16:00 or 09:30.")
        return 1
    hour, minute = schedule_time.split(":")
    schedule_time = f"{int(hour):02d}:{minute}"

    final = {
        "EVS_LOGIN_ID": login_id,
        "EVS_PASSWORD": password or existing.get("EVS_PASSWORD", ""),
        "TELEGRAM_BOT_TOKEN": token or existing.get("TELEGRAM_BOT_TOKEN", ""),
        "TELEGRAM_CHAT_ID": chat_id,
        "EVS_SCHEDULE_TIME": schedule_time,
        "EVS_LOGIN_URL": existing.get("EVS_LOGIN_URL", "") or cfg.DEFAULT_LOGIN_URL,
        "EVS_HEADLESS": existing.get("EVS_HEADLESS", "") or "1",
    }
    write_env(final)
    print(f"Wrote settings to {cfg.ENV_PATH}")
    print("Remember: .env is plain text. Do not commit, paste or share it.")
    print("After changing the run time later, re-run scripts\\register_task.ps1 to apply it to Task Scheduler.")

    if input("Send a test Telegram message now? [Y/n]: ").strip().lower() in ("", "y", "yes"):
        _send_test(final["TELEGRAM_BOT_TOKEN"], chat_id)
    return 0


def cmd_find_chat_id(_args) -> int:
    values = cfg.parse_env_file(cfg.ENV_PATH)
    token = (values.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        print("No Telegram bot token is set in .env yet. Run setup_credentials.py first.")
        return 1
    print("Send any message (for example 'hi') to your bot in Telegram, then wait a few seconds.")
    input("Press Enter once you have sent the message...")

    try:
        response = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20)
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"Could not read Telegram updates ({type(exc).__name__}). Check the network and bot token.")
        return 1
    if not isinstance(body, dict) or not body.get("ok"):
        detail = body.get("description") if isinstance(body, dict) else "unexpected response"
        print(f"Telegram refused getUpdates: {str(detail).replace(token, '***')[:200]}")
        return 1

    chats: dict[str, dict] = {}
    for update in body.get("result") or []:
        for key in ("message", "edited_message", "channel_post", "my_chat_member"):
            item = update.get(key)
            if isinstance(item, dict) and isinstance(item.get("chat"), dict):
                chat = item["chat"]
                chats[str(chat.get("id"))] = chat

    if not chats:
        print("No chats found. Send a message to your bot in Telegram, then run find-chat-id again.")
        return 1

    print("\nChats that have messaged your bot:")
    for chat_id, chat in chats.items():
        name = chat.get("title") or " ".join(
            p for p in (chat.get("first_name"), chat.get("last_name")) if p
        ) or chat.get("username") or ""
        print(f"  chat_id={chat_id}  type={chat.get('type')}  name={name}")

    if len(chats) == 1:
        chat_id = next(iter(chats))
        if input(f"\nWrite chat ID {chat_id} to .env? [Y/n]: ").strip().lower() in ("", "y", "yes"):
            existing = cfg.parse_env_file(cfg.ENV_PATH)
            existing["TELEGRAM_CHAT_ID"] = chat_id
            write_env(existing)
            print(f"Saved TELEGRAM_CHAT_ID={chat_id} to {cfg.ENV_PATH}")
    else:
        print("\nMore than one chat was found. Copy the intended chat_id into .env or re-run setup_credentials.py.")
    return 0


def cmd_test(_args) -> int:
    try:
        notify_settings = cfg.load_notify_settings()
        cfg.load_evs_settings()  # validate EVS settings too
    except cfg.ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 1
    print("Configuration complete: EVS Login ID and password, Telegram bot token and chat ID are all set in .env.")
    if not _send_test(notify_settings.bot_token, notify_settings.chat_id):
        return 1
    print("Now run: .venv\\Scripts\\python.exe check_credit.py --dry-run")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Store EVS/Telegram settings and secrets in .env.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("setup", help="interactive setup (default)")
    sub.add_parser("find-chat-id", help="list Telegram chats that messaged your bot")
    sub.add_parser("test", help="verify configuration and send a test Telegram message")
    args = parser.parse_args()
    if args.command in (None, "setup"):
        return cmd_setup(args)
    if args.command == "find-chat-id":
        return cmd_find_chat_id(args)
    if args.command == "test":
        return cmd_test(args)
    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
