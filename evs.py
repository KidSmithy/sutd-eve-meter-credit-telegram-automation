"""EVS portal automation: log in, follow Web Calculator -> View Meter Credit, read the values.

Both "Last Recorded Credit" (the primary value) and "Total Balance" (when the
page shows it) are parsed.

Only read-only navigation is performed. Nothing is ever purchased or topped up.

Outcome types:
  CreditReading  - a numeric credit value was read
  LoginRejected  - the portal did not accept the login; never retried automatically
  PageChanged    - logged in, but the expected controls/value were not found
  TransientError - before the login was submitted: may be retried; after: not retried
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urlsplit

STATUS_OK = "ok"
STATUS_LABEL_MISSING = "label_missing"
STATUS_VALUE_MISSING = "value_missing"
STATUS_VALUE_INVALID = "value_invalid"

MAX_PLAUSIBLE_CREDIT = Decimal("100000")
MAX_SITE_MESSAGE_LEN = 200

PAGE_TIMEOUT_MS = 20_000
NAV_TIMEOUT_MS = 30_000
LOGIN_WAIT_S = 20.0
STEP_WAIT_S = 20.0
POLL_MS = 400


class EvsError(Exception):
    code = "evs_error"


class LoginRejected(EvsError):
    code = "login_rejected"


class PageChanged(EvsError):
    code = "page_changed"


class TransientError(EvsError):
    code = "transient"

    def __init__(self, message: str, *, before_login: bool = False):
        super().__init__(message)
        self.before_login = before_login


@dataclass(frozen=True)
class CreditReading:
    value: Decimal
    raw: str
    frame_url: str
    total_balance: Decimal | None = None
    total_balance_raw: str | None = None


@dataclass(frozen=True)
class ParseResult:
    status: str
    value: Decimal | None = None
    raw: str | None = None
    total_balance: Decimal | None = None
    total_balance_raw: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK and self.value is not None


# ---------------------------------------------------------------------------
# Parsing (pure text/HTML, no browser needed)
# ---------------------------------------------------------------------------

LABEL_RE = re.compile(r"last\s+recorded\s+credit", re.IGNORECASE)
TOTAL_BALANCE_RE = re.compile(r"total\s+balance", re.IGNORECASE)
_SEPARATORS_RE = re.compile(r"^[\s:：\-–—=]*")
_CURRENCY_PREFIX = r"(?:S\$|SGD|\$)?"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
VALUE_RE = re.compile(
    rf"^\s*{_CURRENCY_PREFIX}\s*({_NUMBER})"
    # The digit run must end the token; reject 12.4x, 30/12/2026, 1,23 and similar.
    r"(?![0-9A-Za-z]|[.,/\-][0-9])",
    re.IGNORECASE,
)
_VALUEISH_RE = re.compile(r"^(?:S\$|SGD|\$|\d)", re.IGNORECASE)


def _to_decimal(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value > MAX_PLAUSIBLE_CREDIT:
        return None
    if value.as_tuple().exponent < -2:  # more than 2 decimal places
        return None
    return value


def _classify(tail: str) -> tuple[str, Decimal | None, str | None]:
    """Classify text following the label. Returns (status, value, raw)."""
    stripped = _SEPARATORS_RE.sub("", tail)
    if not stripped:
        return "empty", None, None
    match = VALUE_RE.match(stripped)
    if match:
        raw = match.group(1).strip()
        value = _to_decimal(raw)
        if value is not None:
            return STATUS_OK, value, raw
        return STATUS_VALUE_INVALID, None, None
    if _VALUEISH_RE.match(stripped):
        return STATUS_VALUE_INVALID, None, None
    return "not_value", None, None


def _amount_after_label(lines: list[str], label_re: re.Pattern) -> tuple[str, Decimal | None, str | None]:
    """Find a label and the amount paired with it.

    The amount may be on the same line ("Total Balance: S$6.60") or on the
    next non-empty line (the usual two-cell table row).
    """
    label_index = next((i for i, line in enumerate(lines) if label_re.search(line)), None)
    if label_index is None:
        return STATUS_LABEL_MISSING, None, None

    label_line = lines[label_index]
    match = label_re.search(label_line)
    assert match is not None
    status, value, raw = _classify(label_line[match.end():])
    if status == STATUS_OK:
        return STATUS_OK, value, raw
    if status == STATUS_VALUE_INVALID:
        return STATUS_VALUE_INVALID, None, None

    next_line = next((line for line in lines[label_index + 1:] if line), None)
    if next_line is None:
        return STATUS_VALUE_MISSING, None, None

    status, value, raw = _classify(next_line)
    if status == STATUS_OK:
        return STATUS_OK, value, raw
    if status == STATUS_VALUE_INVALID:
        return STATUS_VALUE_INVALID, None, None
    return STATUS_VALUE_MISSING, None, None


def parse_credit_text(text: str) -> ParseResult:
    """Find 'Last Recorded Credit' and, when present, 'Total Balance'.

    The primary value is the one paired with "Last Recorded Credit": a missing
    label, an empty value cell and junk each produce a distinct non-ok status,
    and a legitimate $0.00 produces ok with value 0. Total Balance is included
    when it can be read; it never changes the primary status.
    """
    normalised = text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in normalised.split("\n")]

    status, value, raw = _amount_after_label(lines, LABEL_RE)
    total_status, total_value, total_raw = _amount_after_label(lines, TOTAL_BALANCE_RE)
    return ParseResult(
        status,
        value,
        raw,
        total_value if total_status == STATUS_OK else None,
        total_raw if total_status == STATUS_OK else None,
    )


_BLOCK_TAGS = {
    "address", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "fieldset",
    "form", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "label", "li", "ol", "option",
    "p", "pre", "section", "select", "table", "tbody", "td", "textarea", "tfoot",
    "th", "thead", "tr", "ul",
}
_SKIP_TAGS = {"script", "style", "head", "noscript", "template"}


class _TextExtractor(HTMLParser):
    """Turn HTML into line-oriented visible-ish text. Input values become their own line."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "input":
            value = dict(attrs).get("value")
            if value:
                self.parts.append("\n" + value + "\n")
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in "".join(extractor.parts).splitlines()]
    return "\n".join(line for line in lines if line)


def parse_credit_html(html: str) -> ParseResult:
    return parse_credit_text(html_to_text(html))


# ---------------------------------------------------------------------------
# Browser automation
# ---------------------------------------------------------------------------

EventLog = Callable[[str], None] | None


def _log(on_event: EventLog, message: str) -> None:
    if on_event is not None:
        on_event(message)


def safe_url_for_display(url: str) -> str:
    """Strip query strings and ;jsessionid=... so URLs are safe to print or log."""
    try:
        parts = urlsplit(url)
        path = parts.path.split(";")[0]
        return f"{parts.scheme}://{parts.netloc}{path}" if parts.scheme else path
    except ValueError:
        return ""


def _playwright_errors():
    from playwright.sync_api import Error, TimeoutError
    return Error, TimeoutError


def _login_form_state(page) -> tuple[bool, str]:
    """(form present, message text) across all current frames, tolerant of detaching frames."""
    form_present = False
    message = ""
    for frame in list(page.frames):
        try:
            fields = frame.locator("#txtPassword")
            if fields.count() > 0 and fields.first.is_visible():
                form_present = True
                msg = frame.locator("#lblMsg")
                if msg.count() > 0:
                    message = (msg.first.text_content() or "").strip()
        except Exception:
            continue
    return form_present, message


def _frame_text(frame) -> str:
    try:
        text = frame.evaluate("() => (document.body ? document.body.innerText : '') || ''")
        return text if isinstance(text, str) else ""
    except Exception:
        return ""


def _has_web_calculator(page) -> bool:
    pattern = re.compile(r"web\s+calculator", re.IGNORECASE)
    for frame in list(page.frames):
        if pattern.search(_frame_text(frame)):
            return True
    return False


def _wait_for_login_frame(page, timeout_s: float = 15.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for frame in list(page.frames):
            try:
                fields = frame.locator("#txtPassword")
                if fields.count() > 0 and fields.first.is_visible():
                    return frame
            except Exception:
                continue
        page.wait_for_timeout(POLL_MS)
    return None


def _sanitise_site_message(message: str) -> str:
    cleaned = re.sub(r"\s+", " ", message).strip()
    return cleaned[:MAX_SITE_MESSAGE_LEN]


def login(page, login_id: str, password: str, on_event: EventLog = None) -> None:
    """Log in through the portal's frames-based login form.

    Raises LoginRejected when the portal shows a login error or keeps showing
    the form. Only the very first navigation is the caller's responsibility.
    """
    Error, _ = _playwright_errors()

    frame = _wait_for_login_frame(page)
    if frame is None:
        raise PageChanged("The EVS login form was not found on the page.")

    try:
        frame.locator("#txtLoginId").fill(login_id)
        frame.locator("#txtPassword").fill(password)
        _log(on_event, "Submitting login form")
        frame.locator("#btnLogin").click(timeout=8_000)
    except Error:
        raise PageChanged("The EVS login form could not be submitted.") from None

    deadline = time.monotonic() + LOGIN_WAIT_S
    form_gone_since: float | None = None
    while time.monotonic() < deadline:
        page.wait_for_timeout(POLL_MS)
        form_present, message = _login_form_state(page)
        if form_present:
            form_gone_since = None
            if message:
                raise LoginRejected(_sanitise_site_message(message) or "Login was rejected.")
            continue
        if form_gone_since is None:
            form_gone_since = time.monotonic()
            continue
        # The form disappears during the frameset reload, so require either the
        # post-login menu or a short stable period before declaring success.
        if _has_web_calculator(page) or time.monotonic() - form_gone_since >= 2.5:
            _log(on_event, "Login accepted")
            return

    form_present, message = _login_form_state(page)
    if form_present:
        detail = _sanitise_site_message(message)
        raise LoginRejected(detail or "The EVS portal did not accept the login.")
    raise LoginRejected("The EVS portal did not confirm the login in time.")


def _iter_frames(context):
    for page in list(context.pages):
        for frame in list(page.frames):
            yield frame


def _find_clickable(context, name: str):
    pattern = re.compile(r"^\s*" + r"\s+".join(re.escape(p) for p in name.split()) + r"\s*$", re.IGNORECASE)
    for frame in _iter_frames(context):
        for role in ("link", "button"):
            try:
                locator = frame.get_by_role(role, name=pattern)
                if locator.count() > 0:
                    return locator.first
            except Exception:
                continue
        try:
            locator = frame.get_by_text(pattern)
            if locator.count() > 0:
                return locator.first
        except Exception:
            continue
    return None


def click_control(context, page, name: str, on_event: EventLog = None, timeout_s: float | None = None) -> None:
    """Click a link/button by its visible name in any frame of any open page."""
    Error, _ = _playwright_errors()
    if timeout_s is None:
        timeout_s = STEP_WAIT_S

    deadline = time.monotonic() + timeout_s
    locator = None
    while time.monotonic() < deadline:
        locator = _find_clickable(context, name)
        if locator is not None:
            break
        page.wait_for_timeout(POLL_MS)
    if locator is None:
        raise PageChanged(f"Could not find the '{name}' control on the EVS portal.")

    _log(on_event, f"Clicking '{name}'")
    try:
        # Do not wait for a popup here: the click may navigate the current frame,
        # open a new tab, or reveal a submenu. The following step polls every
        # frame of every open page, so a new tab is picked up automatically.
        locator.click(timeout=8_000)
    except Error:
        raise PageChanged(f"Could not click the '{name}' control on the EVS portal.") from None
    page.wait_for_timeout(600)


def scan_for_credit(context) -> tuple[CreditReading | None, ParseResult, object | None]:
    """Search every frame of every open page for the credit label.

    Returns (reading or None, best parse result, frame where the label was seen).
    """
    best = ParseResult(STATUS_LABEL_MISSING)
    best_frame = None
    for frame in _iter_frames(context):
        result = parse_credit_text(_frame_text(frame))
        if result.ok:
            assert result.value is not None
            return CreditReading(
                result.value,
                result.raw or "",
                frame.url,
                result.total_balance,
                result.total_balance_raw,
            ), result, frame
        if result.status != STATUS_LABEL_MISSING:
            best, best_frame = result, frame
    return None, best, best_frame


def read_credit(context, page, on_event: EventLog = None, timeout_s: float | None = None) -> tuple[CreditReading, object]:
    """Poll until a credit value appears, or raise PageChanged with a precise reason."""
    if timeout_s is None:
        timeout_s = STEP_WAIT_S
    deadline = time.monotonic() + timeout_s
    while True:
        reading, result, frame = scan_for_credit(context)
        if reading is not None:
            _log(on_event, "Credit value found")
            return reading, frame
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(POLL_MS)

    if result.status == STATUS_LABEL_MISSING:
        raise PageChanged("The 'Last Recorded Credit' label was not found on the credit page.")
    if result.status == STATUS_VALUE_MISSING:
        raise PageChanged("The 'Last Recorded Credit' label was found, but its value was empty.")
    raise PageChanged("The 'Last Recorded Credit' value was found, but it was not a readable amount.")


def open_credit_page(page, login_url: str, on_event: EventLog = None) -> None:
    """Load the portal. Failing here happens before login and is safe to retry."""
    Error, _ = _playwright_errors()
    try:
        page.goto(login_url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    except Error:
        raise TransientError("The EVS portal could not be reached.", before_login=True) from None


def goto_credit_page(context, page, on_event: EventLog = None) -> None:
    click_control(context, page, "Web Calculator", on_event)
    click_control(context, page, "View Meter Credit", on_event)


def fetch_credit(evs_settings, on_event: EventLog = None) -> CreditReading:
    """Full read-only run: open portal, log in, navigate to View Meter Credit, read value."""
    from playwright.sync_api import sync_playwright

    Error, _ = _playwright_errors()
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=evs_settings.headless)
        except Error:
            raise TransientError("The browser could not be started.", before_login=True) from None
        try:
            context = browser.new_context(locale="en-SG", timezone_id="Asia/Singapore")
            page = context.new_page()
            page.set_default_timeout(PAGE_TIMEOUT_MS)
            page.set_default_navigation_timeout(NAV_TIMEOUT_MS)

            open_credit_page(page, evs_settings.login_url, on_event)
            login(page, evs_settings.login_id, evs_settings.password, on_event)
            goto_credit_page(context, page, on_event)
            reading, _ = read_credit(context, page, on_event)
            return reading
        finally:
            try:
                browser.close()
            except Exception:
                pass
