"""One-time headed discovery run.

    .venv\\Scripts\\python.exe discover.py
    .venv\\Scripts\\python.exe discover.py --manual-login
    .venv\\Scripts\\python.exe discover.py --no-telegram

Opens a visible browser, logs in (automatically with the credentials from
.env, or manually if you prefer), tries the Web Calculator -> View Meter Credit flow,
prints the frame structure and the DOM around "Last Recorded Credit", and saves
a REDACTED HTML copy to captured_credit.html in the repository root (gitignored).

When a credit value is read, it also sends the same success message the daily
job would send to your Telegram chat, so bot delivery and output can be tested
on the spot. Use --no-telegram to skip that. Discovery does not read or change
the daily state file, so the scheduled job still sends its own message for the day.

The browser window stays open while you press Enter in this terminal, so you
can navigate or log in by hand if the automated step does not work.
"""

from __future__ import annotations

import argparse
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import check_credit
import evs
import notify
import settings as cfg

DEFAULT_OUTPUT = cfg.REPO_ROOT / "captured_credit.html"
SGT = ZoneInfo("Asia/Singapore")


def send_reading_to_telegram(value, total_balance=None, when: datetime | None = None, *,
                             values: dict | None = None) -> tuple[bool, str]:
    """Send the same success message the daily job sends. Returns (sent, detail)."""
    try:
        notify_settings = cfg.load_notify_settings(values if values is not None else cfg.read_settings())
    except cfg.ConfigError as exc:
        return False, f"Telegram message skipped: {exc}"
    text = check_credit.format_success(value, when or datetime.now(SGT), total_balance)
    try:
        message_id = notify.send_telegram(notify_settings.bot_token, notify_settings.chat_id, text)
    except notify.NotifyError as exc:
        return False, f"Telegram delivery failed: {exc}"
    return True, f"Telegram message sent (message_id={message_id}):\n{text}"


def redact_html(html: str, extra: tuple[str, ...] = ()) -> str:
    text = html
    for value in extra:
        if value:
            text = text.replace(value, "[redacted]")
    text = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"(?i)(;jsessionid=)[A-Za-z0-9._-]+", r"\1[redacted]", text)
    # Long digit runs are meter/account/invoice numbers. Balance values keep a decimal point.
    text = re.sub(r"\b\d{6,}\b", "[redacted-number]", text)
    return text


def print_frames(context) -> None:
    print("\n--- Open pages and frames ---")
    for page_index, page in enumerate(context.pages):
        print(f"page[{page_index}] {evs.safe_url_for_display(page.url)}")
        for frame in page.frames:
            text = evs._frame_text(frame)
            preview = re.sub(r"\s+", " ", text).strip()[:240]
            print(f"  frame name={frame.name!r} url={evs.safe_url_for_display(frame.url)} chars={len(text)}")
            if preview:
                print(f"    text: {preview}")


def _clean_attr(value: str) -> str:
    value = re.sub(r"(?i)(;jsessionid=)[A-Za-z0-9._-]+", r"\1[redacted]", value or "")
    return re.sub(r"\s+", " ", value).strip()[:160]


def print_links(context) -> None:
    """Show clickable controls (text, tag, target) so menu names and popups are visible."""
    print("\n--- Links / buttons currently on screen ---")
    total = 0
    script = """els => els.map(e => ({
        tag: e.tagName,
        text: (e.innerText || e.value || '').trim(),
        target: e.getAttribute('target') || '',
        href: e.getAttribute('href') || '',
        onclick: e.getAttribute('onclick') || ''
    }))"""
    for page in context.pages:
        for frame in page.frames:
            try:
                items = frame.eval_on_selector_all("a, button, input[type=submit], input[type=button]", script)
            except Exception:
                continue
            for item in items or []:
                total += 1
                if total > 40:
                    continue
                label = _clean_attr(item.get("text", ""))
                if not label:
                    continue
                extra = []
                if item.get("target"):
                    extra.append("target=" + _clean_attr(item["target"]))
                if item.get("href") and not str(item["href"]).lower().startswith("javascript"):
                    extra.append("href=" + evs.safe_url_for_display(str(item["href"])))
                if item.get("onclick"):
                    extra.append("onclick=" + _clean_attr(str(item["onclick"])))
                suffix = ("  [" + "; ".join(extra) + "]") if extra else ""
                print(f"  {frame.name or 'main'}: <{item.get('tag', '?').lower()}> {label}{suffix}")
    if total == 0:
        print("  (none found)")
    elif total > 40:
        print(f"  ... {total - 40} more not shown")


def frame_previews(context) -> None:
    print("\n--- Frame text previews ---")
    for page in context.pages:
        for frame in page.frames:
            text = re.sub(r"\s+", " ", evs._frame_text(frame)).strip()
            if text:
                print(f"[{frame.name or 'main'}] {text[:400]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect the EVS portal after login and capture a redacted fixture.")
    parser.add_argument("--manual-login", action="store_true",
                        help="do not use stored credentials; type the login in the browser window yourself")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="where to save the redacted HTML fixture")
    parser.add_argument("--no-telegram", action="store_true",
                        help="do not send the discovered credit to Telegram (it is sent by default when a value is read)")
    args = parser.parse_args()

    values = cfg.read_settings()
    login_url = (values.get("EVS_LOGIN_URL") or "").strip() or cfg.DEFAULT_LOGIN_URL
    login_id = (values.get("EVS_LOGIN_ID") or "").strip()

    from playwright.sync_api import sync_playwright

    password = None
    if not args.manual_login:
        password = values.get("EVS_PASSWORD") or None
    if not (login_id and password) and not args.manual_login:
        print("EVS_LOGIN_ID / EVS_PASSWORD are not both set in .env; falling back to manual login in the browser window.")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context(locale="en-SG", timezone_id="Asia/Singapore",
                                      viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.set_default_timeout(evs.PAGE_TIMEOUT_MS)
        page.set_default_navigation_timeout(evs.NAV_TIMEOUT_MS)
        try:
            page.goto(login_url, wait_until="load")
            logged_in = False
            if login_id and password:
                try:
                    evs.login(page, login_id, password, on_event=print)
                    logged_in = True
                except evs.EvsError as exc:
                    print(f"Automatic login did not complete: {exc}")
            if not logged_in:
                print("\nLog in to the EVS portal in the browser window (your password is typed only in the browser).")
                input("Press Enter here once you are logged in... ")

            print_frames(context)
            print_links(context)

            captured = None
            reading = None
            if input("\nTry the automated flow (Web Calculator -> View Meter Credit)? [Y/n]: ").strip().lower() in ("", "y", "yes"):
                try:
                    evs.goto_credit_page(context, page, on_event=print)
                    deadline = time.monotonic() + max(evs.STEP_WAIT_S, 30.0)
                    reading, result, frame = None, None, None
                    while True:
                        reading, result, frame = evs.scan_for_credit(context)
                        if reading is not None or time.monotonic() >= deadline:
                            break
                        page.wait_for_timeout(evs.POLL_MS)
                    if reading is not None and frame is not None:
                        total = f", total balance S${reading.total_balance:,.2f}" if reading.total_balance is not None else ""
                        print(f"SUCCESS: read credit S${reading.value:,.2f}{total} from frame {frame.name or 'main'!r}")
                        captured = frame
                    else:
                        print(f"Automated read did not find a value (status: {result.status if result else 'unknown'}).")
                except evs.EvsError as exc:
                    print(f"Automated navigation stopped: {exc}")
                print_frames(context)
                print_links(context)

            if captured is None:
                print("\nIn the browser window, open: Web Calculator -> View Meter Credit so the credit is visible.")
                if input("Press Enter here when the credit page is on screen (or 's' to skip capturing): ").strip().lower() == "s":
                    frame_previews(context)
                    return 1
                reading, result, frame = evs.scan_for_credit(context)
                detail = f", value S${reading.value:,.2f}" if reading else ""
                if reading is not None and reading.total_balance is not None:
                    detail += f", total balance S${reading.total_balance:,.2f}"
                print(f"Parse status on screen: {result.status}{detail}")
                if frame is None:
                    frame_previews(context)
                    print("\n'Last Recorded Credit' was not found in any frame. Nothing saved.")
                    return 1
                captured = frame

            html = captured.content()
            redacted = redact_html(html, extra=(login_id, password or ""))
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            output.write_text(
                f"<!-- Captured by discover.py on {stamp}; redacted. Frame: {evs.safe_url_for_display(captured.url)} -->\n"
                + redacted,
                encoding="utf-8",
            )
            print(f"\nSaved redacted HTML fixture ({len(redacted)} chars) to {output}")

            match = evs.LABEL_RE.search(redacted)
            if match:
                start = max(0, match.start() - 600)
                end = min(len(redacted), match.end() + 1200)
                print("\n--- DOM around 'Last Recorded Credit' (redacted) ---")
                print(redacted[start:end])
            else:
                print("\nLabel text was not found in the saved HTML (it may be split across tags); inspect the saved file.")

            if args.no_telegram:
                print("\nTelegram: skipped (--no-telegram).")
            elif reading is None:
                print("\nTelegram: no numeric credit was parsed, so no test message was sent.")
            else:
                print("\n--- Telegram ---")
                _, detail = send_reading_to_telegram(reading.value, reading.total_balance, values=values)
                print(detail)
            return 0
        finally:
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted. No fixture was saved.")
        raise SystemExit(130)
