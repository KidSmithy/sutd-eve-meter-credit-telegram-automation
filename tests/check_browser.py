"""Headless-browser checks against a LOCAL MOCK of the portal (no real EVS account used).

    .venv\\Scripts\\python.exe tests\\check_browser.py

The mock copies the real public portal's shape: a frameset whose left frame
holds a login form posting to /loginServlet with target="_parent", a post-login
menu with "Web Calculator", then "View Meter Credit", then a credit table.
This verifies the Playwright flow end to end; the real post-login DOM is
confirmed separately with discover.py once credentials are set up.
"""

from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import evs  # noqa: E402
from settings import EvsSettings  # noqa: E402

LOGIN_ID = "student01"
# The portal's password input has maxlength=12 (as on the real login page), so keep this <= 12.
PASSWORD = "hunter2pass"

# ---------------------------------------------------------------------------
# Mock portal pages
# ---------------------------------------------------------------------------

FRAMESET = """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">
<html><head><title>EVS Main Portal</title></head>
<frameset rows="60,*,25" cols="1010px">
  <frame src="/SUTD/top" name="topFrame">
  <frameset cols="226,*" frameborder="no">
    <frame src="/SUTD/left" name="leftFrame">
    <frame src="/SUTD/home" name="mainFrame">
  </frameset>
  <frame src="/SUTD/footer" name="botFrame">
</frameset></html>"""

TOP = "<html><body><h1>Mock EVS</h1></body></html>"
FOOTER = "<html><body>Mock footer</body></html>"
HOME = "<html><head><title>EVS : Home</title></head><body><p>Welcome to the mock portal.</p></body></html>"


def login_form(error: str = "") -> str:
    return f"""<html><body>
<form name="frmLogin" id="frmLogin" method="post" action="/loginServlet" target="_parent">
  <table>
    <tr><td>Login ID</td></tr>
    <tr><td><input type="text" name="txtLoginId" id="txtLoginId" maxlength="10" /></td></tr>
    <tr><td>Password</td></tr>
    <tr><td><input type="password" name="txtPassword" id="txtPassword" maxlength="12" /></td></tr>
    <tr><td><input type="submit" name="btnLogin" id="btnLogin" value="Login" /></td></tr>
    <tr><td><span id="lblMsg">{error}</span></td></tr>
  </table>
</form></body></html>"""


MENU_LEFT = """<html><body>
<div>&nbsp;&nbsp;&nbsp;<a href="/SUTD/calculator" target="mainFrame" class="menuLink">Web Calculator</a></div>
<div>&nbsp;&nbsp;&nbsp;<a href="/SUTD/logout" target="_top">Logout</a></div>
</body></html>"""

CALCULATOR = """<html><body>
<h1>Web Calculator</h1>
<p><a href="/SUTD/credit" target="mainFrame">View Meter Credit</a></p>
</body></html>"""

CREDIT_OK = """<html><body><table>
<tr><th>Meter ID</th><td>0012345678</td></tr>
<tr><th>Last Recorded Credit</th><td>S$12.40</td></tr>
<tr><th>Last Updated</th><td>30/12/2026 08:45</td></tr>
</table></body></html>"""

CREDIT_EMPTY = """<html><body><table>
<tr><th>Last Recorded Credit</th><td>&nbsp;</td></tr>
<tr><th>Meter ID</th><td>0012345678</td></tr>
</table></body></html>"""

CREDIT_CHANGED = """<html><body><table>
<tr><th>Meter Credit</th><td>S$12.40</td></tr>
</table></body></html>"""


class Portal:
    def __init__(self) -> None:
        self.error = ""
        self.mode = "ok"
        self.login_posts = 0


class Handler(BaseHTTPRequestHandler):
    server_version = "MockEVS/1.0"

    def log_message(self, *args) -> None:  # keep test output clean
        pass

    def _send(self, status: int, body: str, headers: dict[str, str] | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _logged_in(self) -> bool:
        return "sid=ok" in (self.headers.get("Cookie") or "")

    def do_GET(self) -> None:
        portal: Portal = self.server.portal  # type: ignore[attr-defined]
        path = urlsplit(self.path).path
        if path == "/SUTD/":
            self._send(200, FRAMESET)
        elif path == "/SUTD/top":
            self._send(200, TOP)
        elif path == "/SUTD/footer":
            self._send(200, FOOTER)
        elif path == "/SUTD/home":
            self._send(200, HOME)
        elif path == "/SUTD/left":
            self._send(200, MENU_LEFT if self._logged_in() else login_form(portal.error))
        elif path == "/SUTD/calculator":
            self._send(200, CALCULATOR if self._logged_in() else login_form(""))
        elif path == "/SUTD/credit":
            if not self._logged_in():
                self._send(200, login_form(""))
            elif portal.mode == "ok":
                self._send(200, CREDIT_OK)
            elif portal.mode == "empty":
                self._send(200, CREDIT_EMPTY)
            else:
                self._send(200, CREDIT_CHANGED)
        else:
            self._send(404, "not found")

    def do_POST(self) -> None:
        portal: Portal = self.server.portal  # type: ignore[attr-defined]
        if urlsplit(self.path).path != "/loginServlet":
            self._send(404, "not found")
            return
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        portal.login_posts += 1
        login_id = (form.get("txtLoginId") or [""])[0]
        password = (form.get("txtPassword") or [""])[0]
        if login_id == LOGIN_ID and password == PASSWORD:
            portal.error = ""
            self._send(200, FRAMESET, {"Set-Cookie": "sid=ok; Path=/"})
        else:
            portal.error = "Invalid Login ID or password."
            self._send(200, FRAMESET)


@contextmanager
def mock_portal():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.portal = Portal()  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.portal, f"http://127.0.0.1:{server.server_address[1]}/SUTD/"  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def settings_for(login_url: str, password: str = PASSWORD) -> EvsSettings:
    return EvsSettings(login_url=login_url, login_id=LOGIN_ID, password=password, headless=True)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

passed = 0
failed = 0


def check(name: str, func) -> None:
    global passed, failed
    try:
        detail = func()
    except Exception as exc:
        failed += 1
        print(f"FAIL  {name}\n      {type(exc).__name__}: {exc}")
    else:
        passed += 1
        print(f"PASS  {name}" + (f" -> {detail}" if detail else ""))


def case_success() -> str:
    with mock_portal() as (portal, url):
        events: list[str] = []
        reading = evs.fetch_credit(settings_for(url), on_event=events.append)
        assert reading.value == Decimal("12.40"), reading
        assert reading.raw == "12.40", reading
        assert reading.frame_url.endswith("/SUTD/credit"), reading.frame_url
        assert portal.login_posts == 1, portal.login_posts
        assert "Clicking 'Web Calculator'" in events and "Clicking 'View Meter Credit'" in events, events
        return f"S${reading.value:,.2f} read from {reading.frame_url} (events: {len(events)}, login POSTs: {portal.login_posts})"


def case_wrong_password() -> str:
    with mock_portal() as (portal, url):
        try:
            evs.fetch_credit(settings_for(url, password="wrong-password"))
        except evs.LoginRejected as exc:
            assert "Invalid Login ID or password" in str(exc), str(exc)
            assert portal.login_posts == 1, "login must be submitted exactly once"
            return f"LoginRejected('{exc}'), login POSTs: {portal.login_posts}"
        raise AssertionError("expected LoginRejected")


def case_layout_changed() -> str:
    with mock_portal() as (portal, url):
        portal.mode = "changed"
        try:
            evs.fetch_credit(settings_for(url))
        except evs.PageChanged as exc:
            assert "label was not found" in str(exc), str(exc)
            return f"PageChanged('{exc}')"
        raise AssertionError("expected PageChanged")


def case_empty_value() -> str:
    with mock_portal() as (portal, url):
        portal.mode = "empty"
        try:
            evs.fetch_credit(settings_for(url))
        except evs.PageChanged as exc:
            assert "value was empty" in str(exc), str(exc)
            return f"PageChanged('{exc}')"
        raise AssertionError("expected PageChanged")


def case_unreachable_before_login() -> str:
    config = EvsSettings(login_url="http://127.0.0.1:9/SUTD/", login_id=LOGIN_ID, password=PASSWORD, headless=True)
    started = time.monotonic()
    try:
        evs.fetch_credit(config)
    except evs.TransientError as exc:
        assert exc.before_login is True, "connection failure before login must be retryable"
        return f"TransientError(before_login=True) after {time.monotonic() - started:.1f}s"
    raise AssertionError("expected TransientError")


def main() -> int:
    # Shorter polling windows for the intentional-failure cases.
    evs.STEP_WAIT_S = 1.5
    print("Browser checks (headless Chromium against a local mock frameset portal)\n")
    for name, func in [
        ("login -> Web Calculator -> View Meter Credit -> S$12.40", case_success),
        ("wrong password -> LoginRejected, exactly one login POST", case_wrong_password),
        ("renamed label -> PageChanged (no amount invented)", case_layout_changed),
        ("blank value -> PageChanged (not S$0.00)", case_empty_value),
        ("unreachable portal -> TransientError before_login", case_unreachable_before_login),
    ]:
        check(name, func)
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
