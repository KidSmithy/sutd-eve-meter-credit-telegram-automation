"""Daily job: read the EVS credit and send exactly one Telegram message per SGT day.

Run manually:      .venv\\Scripts\\python.exe check_credit.py
Force a re-send:   .venv\\Scripts\\python.exe check_credit.py --force
No Telegram send:  .venv\\Scripts\\python.exe check_credit.py --dry-run

Exit codes: 0 = delivered (or nothing to do / dry run), 2 = Telegram not
configured, 3 = Telegram delivery failed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime
from decimal import Decimal
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import settings as cfg
from evs import (
    CreditReading,
    LoginRejected,
    PageChanged,
    TransientError,
    fetch_credit,
)
from notify import NotifyError, send_telegram

SGT = ZoneInfo("Asia/Singapore")
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_DELIVERY_FAILED = 3

PRE_LOGIN_ATTEMPTS = 3
PRE_LOGIN_RETRY_DELAY_S = 5.0
LOG_MAX_BYTES = 512 * 1024
LOG_BACKUPS = 3


# ---------------------------------------------------------------------------
# Message formatting
# ---------------------------------------------------------------------------

def format_timestamp(when: datetime) -> str:
    hour12 = when.hour % 12 or 12
    meridiem = "AM" if when.hour < 12 else "PM"
    return f"{when.day} {when:%b %Y}, {hour12}:{when:%M} {meridiem} SGT"


def format_success(value: Decimal, when: datetime) -> str:
    return (
        f"⚡ EVS Credit — {format_timestamp(when)}\n"
        f"Last Recorded Credit: S${value:,.2f}"
    )


def format_failure(reason: str, when: datetime) -> str:
    return (
        f"⚠️ EVS Credit check failed — {format_timestamp(when)}\n"
        f"{reason}\n"
        "No balance is reported for this run."
    )


def describe_failure(exc: BaseException) -> str:
    """A short, safe explanation for the Telegram failure message."""
    if isinstance(exc, LoginRejected):
        return "Login was rejected by the EVS portal. Check the EVS Login ID and password."
    if isinstance(exc, PageChanged):
        return (
            "The EVS portal did not show a readable 'Last Recorded Credit' value. "
            f"The page layout may have changed. ({exc})"
        )
    if isinstance(exc, TransientError):
        return "The EVS portal could not be reached or loaded in time."
    if isinstance(exc, cfg.ConfigError):
        return f"EVS credentials are not set up correctly: {exc}"
    return f"Unexpected error while checking the credit ({type(exc).__name__})."


# ---------------------------------------------------------------------------
# Local state, lock and logging (all under %LOCALAPPDATA%\evs-credit-bot)
# ---------------------------------------------------------------------------

def state_path(data_dir: Path) -> Path:
    return data_dir / "state.json"


def load_state(data_dir: Path) -> dict:
    try:
        data = json.loads(state_path(data_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}


def mark_sent(data_dir: Path, day: str, status: str, sent_at: datetime) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "last_sent_date": day,
        "last_status": status,
        "last_sent_at": sent_at.isoformat(),
    }
    target = state_path(data_dir)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(temp, target)


def acquire_lock(data_dir: Path):
    """Non-blocking single-instance lock. Returns an open file or None if busy."""
    data_dir.mkdir(parents=True, exist_ok=True)
    handle = open(data_dir / "run.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            if handle.tell() == 0:
                handle.write(b"1")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def release_lock(handle) -> None:
    if handle is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        handle.close()


def setup_logging(data_dir: Path) -> logging.Logger:
    data_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("evs_credit")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")

    file_handler = RotatingFileHandler(
        data_dir / "check.log", maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # The messages contain ⚡/⚠️. Windows consoles default to cp1252 and would
    # fail to print them, so log to the console as UTF-8 with replacement.
    stream = sys.stdout
    if stream is not None:
        try:
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
        console = logging.StreamHandler(stream)
        console.setFormatter(formatter)
        logger.addHandler(console)
    return logger


def safe_url(url: str) -> str:
    """Strip query strings and ;jsessionid=... before a URL ever reaches the log."""
    try:
        parts = urlsplit(url)
        path = parts.path.split(";")[0]
        return f"{parts.scheme}://{parts.netloc}{path}" if parts.scheme else path
    except ValueError:
        return ""


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def fetch_with_retry(evs_settings, logger: logging.Logger, fetcher=fetch_credit,
                     sleep=time.sleep, attempts: int = PRE_LOGIN_ATTEMPTS,
                     delay: float = PRE_LOGIN_RETRY_DELAY_S) -> CreditReading:
    """Retry only failures that happened before the login was submitted.

    Once credentials have been submitted, a failure is reported instead of
    retried, so a rejected login never triggers repeated attempts.
    """
    for attempt in range(1, attempts + 1):
        try:
            return fetcher(evs_settings, on_event=logger.info)
        except TransientError as exc:
            if not exc.before_login or attempt == attempts:
                raise
            logger.warning(
                "EVS portal not reachable before login (attempt %d/%d); retrying in %.0fs",
                attempt, attempts, delay,
            )
            sleep(delay)
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check the EVS meter credit and send a Telegram message.")
    parser.add_argument("--force", action="store_true", help="send even if today's message was already sent")
    parser.add_argument("--dry-run", action="store_true", help="check the portal and print the message; send nothing, change no state")
    return parser


def run(
    argv: list[str] | None = None,
    *,
    fetcher=fetch_credit,
    sender=send_telegram,
    now: datetime | None = None,
    notify_loader=None,
    evs_loader=None,
    sleep=time.sleep,
) -> int:
    args = build_parser().parse_args(argv)
    moment = (now or datetime.now(SGT)).astimezone(SGT)
    today = moment.date().isoformat()
    data_dir = cfg.data_dir()
    logger = setup_logging(data_dir)
    notify_loader = notify_loader or cfg.load_notify_settings
    evs_loader = evs_loader or cfg.load_evs_settings

    lock = acquire_lock(data_dir)
    if lock is None:
        logger.info("Another run is already in progress; exiting without sending.")
        return EXIT_OK

    try:
        values = cfg.read_settings()

        try:
            notify_settings = notify_loader(values)
        except cfg.ConfigError as exc:
            logger.error("Telegram is not configured, so no message can be sent: %s", exc)
            return EXIT_CONFIG

        state = load_state(data_dir)
        if state.get("last_sent_date") == today and not args.force:
            logger.info("A message for %s SGT was already sent; skipping. Use --force to send again.", today)
            return EXIT_OK

        reading: CreditReading | None = None
        try:
            evs_settings = evs_loader(values)
            reading = fetch_with_retry(evs_settings, logger, fetcher=fetcher, sleep=sleep)
        except (cfg.ConfigError, LoginRejected, PageChanged, TransientError) as exc:
            reason = describe_failure(exc)
            logger.warning("Credit check failed: %s", reason)
        except Exception as exc:  # never let an unexpected bug silence the alert
            logger.exception("Unexpected error while checking the credit")
            reason = describe_failure(exc)

        if reading is not None:
            status = "ok"
            message = format_success(reading.value, moment)
            logger.info(
                "Credit read: S$%s (raw %r from %s)",
                f"{reading.value:,.2f}", reading.raw, safe_url(reading.frame_url),
            )
        else:
            status = "failed"
            message = format_failure(reason, moment)

        if args.dry_run:
            logger.info("Dry run: nothing sent, state unchanged. Message would be:\n%s", message)
            return EXIT_OK

        try:
            message_id = sender(notify_settings.bot_token, notify_settings.chat_id, message)
        except NotifyError as exc:
            logger.error("Telegram delivery failed: %s", exc)
            return EXIT_DELIVERY_FAILED
        except Exception as exc:
            logger.error("Telegram delivery failed unexpectedly (%s).", type(exc).__name__)
            return EXIT_DELIVERY_FAILED

        mark_sent(data_dir, today, status, moment)
        logger.info("Telegram message delivered (message_id=%s, status=%s, day=%s).", message_id, status, today)
        return EXIT_OK
    finally:
        release_lock(lock)


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
