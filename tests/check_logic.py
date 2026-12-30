"""Logic checks with stubs (no pytest, no network, no credentials). Run:

    .venv\\Scripts\\python.exe tests\\check_logic.py

Covers message formatting, once-per-SGT-day dedupe, retry rules, failure
messages, delivery-failure state handling and Telegram retry behaviour.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import check_credit  # noqa: E402
import evs  # noqa: E402
import notify  # noqa: E402
import settings as cfg  # noqa: E402

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 12, 30, 9, 0, tzinfo=SGT)
TOKEN = "123456:FAKE-TEST-TOKEN"
PASSWORD = "fake-test-password"
CHAT_ID = "12345"
GOOD = evs.CreditReading(Decimal("12.40"), "12.40", "https://nus-utown.evs.com.sg/SUTDMain/credit.jsp;jsessionid=SECRETSESSION?x=1")


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------

passed = 0
failed = 0


def check(name: str, func) -> None:
    global passed, failed
    try:
        func()
    except Exception as exc:
        failed += 1
        print(f"FAIL  {name}\n      {type(exc).__name__}: {exc}")
    else:
        passed += 1
        print(f"PASS  {name}")


@contextmanager
def temp_data_dir():
    old = os.environ.get("EVS_DATA_DIR")
    path = Path(tempfile.mkdtemp(prefix="evs-test-"))
    os.environ["EVS_DATA_DIR"] = str(path)
    try:
        yield path
    finally:
        logger = logging.getLogger("evs_credit")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        if old is None:
            os.environ.pop("EVS_DATA_DIR", None)
        else:
            os.environ["EVS_DATA_DIR"] = old
        shutil.rmtree(path, ignore_errors=True)


def notify_loader(_values):
    return cfg.NotifySettings(bot_token=TOKEN, chat_id=CHAT_ID)


def evs_loader(_values):
    return SimpleNamespace(login_url="https://example.test/", login_id="test-id",
                           password=PASSWORD, headless=True)


def make_fetcher(outcome):
    """outcome: a CreditReading or an exception instance to raise."""
    calls: list[int] = []

    def fetch(_evs_settings, on_event=None):
        calls.append(1)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return fetch, calls


def make_sender(message_id=99, exc=None):
    sent: list[dict] = []

    def send(token, chat_id, text):
        sent.append({"token": token, "chat_id": chat_id, "text": text})
        if exc is not None:
            raise exc
        return message_id

    return send, sent


def run_job(*, fetcher, sender, argv=(), now=NOW, sleep=lambda _s: None,
            nloader=notify_loader, eloader=evs_loader) -> int:
    return check_credit.run(
        list(argv), fetcher=fetcher, sender=sender, now=now,
        notify_loader=nloader, evs_loader=eloader, sleep=sleep,
    )


def read_log(tmp: Path) -> str:
    return (tmp / "check.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def case_format_success() -> None:
    text = check_credit.format_success(Decimal("12.4"), NOW)
    assert text == (
        "⚡ EVS Credit — 30 Dec 2026, 9:00 AM SGT\n"
        "Last Recorded Credit: S$12.40"
    ), repr(text)
    assert check_credit.format_timestamp(datetime(2026, 1, 5, 0, 5, tzinfo=SGT)) == "5 Jan 2026, 12:05 AM SGT"
    assert check_credit.format_timestamp(datetime(2026, 12, 30, 15, 7, tzinfo=SGT)) == "30 Dec 2026, 3:07 PM SGT"
    assert check_credit.format_success(Decimal("0"), NOW).endswith("S$0.00")


def case_format_failure() -> None:
    text = check_credit.format_failure("The EVS portal could not be reached or loaded in time.", NOW)
    assert text == (
        "⚠️ EVS Credit check failed — 30 Dec 2026, 9:00 AM SGT\n"
        "The EVS portal could not be reached or loaded in time.\n"
        "No balance is reported for this run."
    ), repr(text)
    assert "S$" not in text and "0.00" not in text


def case_safe_url() -> None:
    assert check_credit.safe_url("https://h.example/path;jsessionid=SECRET?token=1#frag") == "https://h.example/path"
    assert "SECRET" not in evs.safe_url_for_display("https://h.example/path;jsessionid=SECRET?token=1")


def case_discover_redaction() -> None:
    import discover

    html = (
        '<tr><td>Last Recorded Credit</td><td>S$12.40</td></tr>'
        '<tr><td>Meter ID</td><td>0012345678</td></tr>'
        '<td>student01@example.com</td><a href="/x;jsessionid=ABCDEF123">x</a>'
        '<span>student01</span>'
    )
    redacted = discover.redact_html(html, extra=("student01",))
    assert "S$12.40" in redacted and "Last Recorded Credit" in redacted, "amount and label must survive redaction"
    for leaked in ("0012345678", "student01@example.com", "ABCDEF123", "student01"):
        assert leaked not in redacted, f"redaction missed {leaked!r}"


# ---------------------------------------------------------------------------
# Daily job behaviour
# ---------------------------------------------------------------------------

def case_success_dedupe_force() -> None:
    with temp_data_dir() as tmp:
        fetch, fetch_calls = make_fetcher(GOOD)
        send, sent = make_sender(99)

        assert run_job(fetcher=fetch, sender=send) == 0
        assert len(sent) == 1
        assert sent[0] == {
            "token": TOKEN, "chat_id": CHAT_ID,
            "text": "⚡ EVS Credit — 30 Dec 2026, 9:00 AM SGT\nLast Recorded Credit: S$12.40",
        }, sent[0]
        state = check_credit.load_state(tmp)
        assert state["last_sent_date"] == "2026-12-30" and state["last_status"] == "ok", state

        # Second run on the same SGT day: no browser, no message.
        assert run_job(fetcher=fetch, sender=send) == 0
        assert len(fetch_calls) == 1 and len(sent) == 1, "same-day run must be skipped"

        # A different day sends again.
        next_day = datetime(2026, 12, 31, 9, 0, tzinfo=SGT)
        assert run_job(fetcher=fetch, sender=send, now=next_day) == 0
        assert len(sent) == 2 and check_credit.load_state(tmp)["last_sent_date"] == "2026-12-31"

        # --force bypasses the dedupe for manual re-sends.
        assert run_job(fetcher=fetch, sender=send, now=next_day, argv=["--force"]) == 0
        assert len(sent) == 3

        log = read_log(tmp)
        assert TOKEN not in log and PASSWORD not in log and "SECRETSESSION" not in log, "secret leaked into log"
        assert "status=ok" in log and "message_id=99" in log


def case_dry_run() -> None:
    with temp_data_dir() as tmp:
        fetch, _ = make_fetcher(evs.CreditReading(Decimal("3.5"), "3.50", "https://example.test/c"))
        send, sent = make_sender()
        assert run_job(fetcher=fetch, sender=send, argv=["--dry-run"]) == 0
        assert sent == [], "dry run must not send"
        assert "last_sent_date" not in check_credit.load_state(tmp), "dry run must not change state"
        log = read_log(tmp)
        assert "Dry run" in log and "Last Recorded Credit: S$3.50" in log


def case_login_rejected() -> None:
    with temp_data_dir() as tmp:
        fetch, calls = make_fetcher(evs.LoginRejected("Invalid Login ID or password."))
        send, sent = make_sender()
        assert run_job(fetcher=fetch, sender=send) == 0
        assert len(calls) == 1, "a rejected login must not be retried"
        assert len(sent) == 1
        text = sent[0]["text"]
        assert text.startswith("⚠️ EVS Credit check failed — 30 Dec 2026, 9:00 AM SGT\n"), text
        assert "Login was rejected by the EVS portal." in text
        assert "S$" not in text and "0.00" not in text and "Invalid Login ID" not in text, text
        assert check_credit.load_state(tmp)["last_status"] == "failed"


def case_page_changed() -> None:
    with temp_data_dir() as tmp:
        fetch, calls = make_fetcher(evs.PageChanged("The 'Last Recorded Credit' label was not found on the credit page."))
        send, sent = make_sender()
        assert run_job(fetcher=fetch, sender=send) == 0
        assert len(calls) == 1
        text = sent[0]["text"]
        assert "layout may have changed" in text and "label was not found" in text, text
        assert "S$" not in text


def case_pre_login_transient_retries() -> None:
    with temp_data_dir() as tmp:
        fetch, calls = make_fetcher(evs.TransientError("The EVS portal could not be reached.", before_login=True))
        send, sent = make_sender()
        sleeps: list[float] = []
        assert run_job(fetcher=fetch, sender=send, sleep=sleeps.append) == 0
        assert len(calls) == 3, f"expected 3 attempts, got {len(calls)}"
        assert sleeps == [5.0, 5.0], sleeps
        assert "could not be reached or loaded in time" in sent[0]["text"]


def case_post_login_transient_not_retried() -> None:
    with temp_data_dir():
        fetch, calls = make_fetcher(evs.TransientError("Navigation timed out.", before_login=False))
        send, sent = make_sender()
        sleeps: list[float] = []
        assert run_job(fetcher=fetch, sender=send, sleep=sleeps.append) == 0
        assert len(calls) == 1 and sleeps == [], "must not re-login after a submitted login"
        assert "could not be reached or loaded in time" in sent[0]["text"]


def case_delivery_failure_preserves_retry() -> None:
    with temp_data_dir() as tmp:
        fetch, _ = make_fetcher(GOOD)
        failing_send, _ = make_sender(exc=notify.NotifyError("Telegram message could not be delivered after 5 attempts: network error (ConnectionError)."))
        assert run_job(fetcher=fetch, sender=failing_send) == 3
        assert "last_sent_date" not in check_credit.load_state(tmp), "failed delivery must not mark the day as sent"
        assert "Telegram delivery failed" in read_log(tmp)

        # A later run the same day still delivers.
        working_send, sent = make_sender(100)
        assert run_job(fetcher=fetch, sender=working_send) == 0
        assert len(sent) == 1
        assert check_credit.load_state(tmp)["last_sent_date"] == "2026-12-30"


def case_notify_config_missing() -> None:
    with temp_data_dir() as tmp:
        def broken_loader(_values):
            raise cfg.ConfigError("TELEGRAM_CHAT_ID is not set in .env")

        fetch, calls = make_fetcher(GOOD)
        send, sent = make_sender()
        assert run_job(fetcher=fetch, sender=send, nloader=broken_loader) == 2
        assert calls == [] and sent == []
        assert "Telegram is not configured" in read_log(tmp)


def case_discover_telegram_message() -> None:
    import discover

    sent: list[dict] = []

    def fake_send(token, chat_id, text):
        sent.append({"token": token, "chat_id": chat_id, "text": text})
        return 321

    values = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT_ID}
    ok, detail = discover.send_reading_to_telegram(Decimal("6.60"), NOW, values=values, sender=fake_send)
    expected = "⚡ EVS Credit — 30 Dec 2026, 9:00 AM SGT\nLast Recorded Credit: S$6.60"
    assert ok is True and "message_id=321" in detail, detail
    assert sent == [{"token": TOKEN, "chat_id": CHAT_ID, "text": expected}], sent
    assert detail.splitlines()[-2:] == expected.splitlines(), "printed detail must show the exact message"

    ok, detail = discover.send_reading_to_telegram(Decimal("6.60"), NOW, values={}, sender=fake_send)
    assert ok is False and "skipped" in detail and "TELEGRAM_BOT_TOKEN" in detail, detail

    def failing_send(token, chat_id, text):
        raise notify.NotifyError("Telegram message could not be delivered after 3 attempts: network error (ConnectionError).")

    ok, detail = discover.send_reading_to_telegram(Decimal("6.60"), NOW, values=values, sender=failing_send)
    assert ok is False and "delivery failed" in detail and TOKEN not in detail, detail
    assert len(sent) == 1, "skipped/failed Telegram sends must not call the sender again"


def case_notify_settings_from_env() -> None:
    # Real loader: bot token and chat ID both come from .env values.
    loaded = cfg.load_notify_settings({"TELEGRAM_BOT_TOKEN": f" {TOKEN} ", "TELEGRAM_CHAT_ID": CHAT_ID})
    assert loaded.bot_token == TOKEN and loaded.chat_id == CHAT_ID, loaded
    group = cfg.load_notify_settings({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "-1001234567890"})
    assert group.chat_id == "-1001234567890", group
    cases = [
        ({"TELEGRAM_CHAT_ID": CHAT_ID}, "TELEGRAM_BOT_TOKEN is not set in .env"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN}, "TELEGRAM_CHAT_ID is not set in .env"),
        ({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "abc"}, "must be a numeric Telegram chat ID"),
    ]
    for values, expected in cases:
        try:
            cfg.load_notify_settings(values)
        except cfg.ConfigError as exc:
            assert expected in str(exc), (values, str(exc))
            assert TOKEN not in str(exc), "token leaked into ConfigError"
        else:
            raise AssertionError(f"expected ConfigError for {values}")


def case_evs_settings_from_env() -> None:
    # Real loader: EVS password comes from .env values.
    loaded = cfg.load_evs_settings({"EVS_LOGIN_ID": "student01", "EVS_PASSWORD": "hunter2pass"})
    assert loaded.password == "hunter2pass" and loaded.login_id == "student01", loaded
    assert loaded.login_url == cfg.DEFAULT_LOGIN_URL and loaded.headless is True, loaded
    custom = cfg.load_evs_settings({
        "EVS_LOGIN_ID": "student01", "EVS_PASSWORD": " pass with spaces ",
        "EVS_LOGIN_URL": "https://example.test/SUTD/", "EVS_HEADLESS": "0",
    })
    assert custom.password == " pass with spaces ", "quoted password spaces must survive"
    assert custom.login_url == "https://example.test/SUTD/" and custom.headless is False, custom
    try:
        cfg.load_evs_settings({"EVS_LOGIN_ID": "student01"})
    except cfg.ConfigError as exc:
        assert "EVS_PASSWORD is not set in .env" in str(exc), str(exc)
    else:
        raise AssertionError("missing EVS_PASSWORD must raise ConfigError")


def case_evs_config_missing_notifies() -> None:
    with temp_data_dir():
        def broken_loader(_values):
            raise cfg.ConfigError("EVS_PASSWORD is not set in .env")

        fetch, calls = make_fetcher(GOOD)
        send, sent = make_sender()
        assert run_job(fetcher=fetch, sender=send, eloader=broken_loader) == 0
        assert calls == [] and len(sent) == 1
        text = sent[0]["text"]
        assert "EVS credentials are not set up correctly" in text and "S$" not in text, text


# ---------------------------------------------------------------------------
# Telegram retry behaviour (fake HTTP layer)
# ---------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, url, data=None, timeout=None):
        self.calls.append({"url": url, "data": dict(data or {}), "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def case_telegram_ok() -> None:
    fake = FakePost([FakeResponse(200, {"ok": True, "result": {"message_id": 7}})])
    sleeps: list[float] = []
    mid = notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append)
    assert mid == 7 and len(fake.calls) == 1 and sleeps == []
    call = fake.calls[0]
    assert call["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert call["data"]["chat_id"] == CHAT_ID and call["data"]["text"] == "hello"


def case_telegram_5xx_retry() -> None:
    fake = FakePost([
        FakeResponse(500, {"ok": False}),
        FakeResponse(502, {"ok": False}),
        FakeResponse(200, {"ok": True, "result": {"message_id": 8}}),
    ])
    sleeps: list[float] = []
    mid = notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append, base_delay=0.01)
    assert mid == 8 and len(fake.calls) == 3 and sleeps == [0.01, 0.02], (mid, len(fake.calls), sleeps)


def case_telegram_429_retry_after() -> None:
    fake = FakePost([
        FakeResponse(429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 0.5}}),
        FakeResponse(200, {"ok": True, "result": {"message_id": 9}}),
    ])
    sleeps: list[float] = []
    mid = notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append, base_delay=0.01)
    assert mid == 9 and len(fake.calls) == 2 and sleeps == [0.5], sleeps


def case_telegram_4xx_no_retry() -> None:
    fake = FakePost([FakeResponse(400, {"ok": False, "description": f"Bad Request: chat not found ({TOKEN})"})])
    sleeps: list[float] = []
    try:
        notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append, base_delay=0.01)
    except notify.NotifyError as exc:
        message = str(exc)
    else:
        raise AssertionError("a 400 response must raise NotifyError")
    assert len(fake.calls) == 1 and sleeps == [], "a 4xx response must not be retried"
    assert "HTTP 400" in message and "chat not found" in message, message
    assert TOKEN not in message, "token leaked into NotifyError"


def case_telegram_network_errors_exhausted() -> None:
    errors = [requests.ConnectionError(f"Max retries exceeded with url: /bot{TOKEN}/sendMessage") for _ in range(3)]
    fake = FakePost(errors)
    sleeps: list[float] = []
    try:
        notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append,
                             base_delay=0.01, max_attempts=3)
    except notify.NotifyError as exc:
        message = str(exc)
    else:
        raise AssertionError("exhausted network retries must raise NotifyError")
    assert len(fake.calls) == 3 and sleeps == [0.01, 0.02], (len(fake.calls), sleeps)
    assert "after 3 attempts" in message and "ConnectionError" in message, message
    assert TOKEN not in message, "token leaked into NotifyError"


def case_telegram_5xx_exhausted() -> None:
    fake = FakePost([FakeResponse(503, {"ok": False}) for _ in range(3)])
    sleeps: list[float] = []
    try:
        notify.send_telegram(TOKEN, CHAT_ID, "hello", post=fake, sleep=sleeps.append,
                             base_delay=0.01, max_attempts=3)
    except notify.NotifyError as exc:
        message = str(exc)
    else:
        raise AssertionError("exhausted 5xx retries must raise NotifyError")
    assert len(fake.calls) == 3 and sleeps == [0.01, 0.02]
    assert "HTTP 503" in message and "after 3 attempts" in message, message


def main() -> int:
    cases = [
        ("format: success message", case_format_success),
        ("format: failure message has no amount", case_format_failure),
        ("format: URLs in logs drop session ids", case_safe_url),
        ("discover: fixture redaction strips IDs, keeps amount", case_discover_redaction),
        ("discover: sends the daily success message to Telegram", case_discover_telegram_message),
        ("job: success, once-per-day dedupe, --force", case_success_dedupe_force),
        ("job: --dry-run sends nothing, changes nothing", case_dry_run),
        ("job: rejected login -> one attempt, clear alert", case_login_rejected),
        ("job: page changed -> layout alert, no amount", case_page_changed),
        ("job: pre-login transient -> 3 attempts, 5s apart", case_pre_login_transient_retries),
        ("job: post-login transient -> no re-login", case_post_login_transient_not_retried),
        ("job: Telegram failure -> exit 3, day not consumed", case_delivery_failure_preserves_retry),
        ("job: missing Telegram config -> exit 2, no send", case_notify_config_missing),
        ("config: Telegram token + chat ID read from .env", case_notify_settings_from_env),
        ("config: EVS password read from .env values", case_evs_settings_from_env),
        ("job: missing EVS config -> failure alert sent", case_evs_config_missing_notifies),
        ("telegram: success first try", case_telegram_ok),
        ("telegram: 500, 502 then 200 -> backoff retry", case_telegram_5xx_retry),
        ("telegram: 429 honours retry_after", case_telegram_429_retry_after),
        ("telegram: 400 -> no retry, no token in error", case_telegram_4xx_no_retry),
        ("telegram: network errors -> bounded retries", case_telegram_network_errors_exhausted),
        ("telegram: 503 exhausted -> clear error", case_telegram_5xx_exhausted),
    ]
    print("Logic checks (stubbed browser, stubbed Telegram, temp data dirs)\n")
    for name, func in cases:
        check(name, func)
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
