# SUTD EVS meter credit → Telegram

A small Windows job that logs in to the EVS portal with a headless Chromium
browser, follows **Web Calculator → View Meter Credit**, reads **Last Recorded
Credit**, and sends one Telegram message a day at 16:00 Singapore time by
default (the schedule time is set in `.env`). No AI model, no always-running
server, no Telegram command listener.

```
⚡ EVS Credit — 30 Dec 2026, 4:00 PM SGT
Last Recorded Credit: S$12.40
```

If the check fails, a clearly worded failure message is sent instead — never a
made-up `$0.00`.

## What you need to complete

1. **Telegram bot** — in Telegram, talk to **@BotFather**, run `/newbot`, and
   keep the bot token it gives you. Then send any message (e.g. `hi`) to your
   new bot, so it is allowed to message you back.
2. **EVS Login ID and password** — from your EVS account. The portal's login
   form accepts a Login ID of up to 10 characters and a password of up to 12
   characters.
3. **This PC's Windows password** — only if you choose the
   run-whether-logged-on task option (see [Schedule it](#5-schedule-it)).

Everything — including the EVS password and the Telegram bot token — is stored
in one file, `.env`, in the repository root:

| Secret | Where it is stored |
|---|---|
| EVS password | `.env` (`EVS_PASSWORD`), plain text, gitignored |
| Telegram bot token | `.env` (`TELEGRAM_BOT_TOKEN`), plain text, gitignored |

> **Keep `.env` private.** It contains the EVS password and the Telegram bot
> token in plain text. Do not commit it, paste it, or share the folder with it
> inside. If it leaks, change the EVS password and revoke/replace the bot token
> with @BotFather (`/revoke`).

### What goes in `.env`

Copy `.env.example` to `.env` and fill it in (or let `setup_credentials.py` do
it — see [step 2](#2-configure-env)):

```dotenv
# Local configuration. KEEP PRIVATE: contains the EVS password and
# Telegram bot token in plain text.
EVS_LOGIN_ID=your-evs-login-id
EVS_PASSWORD=your-evs-password
TELEGRAM_BOT_TOKEN=123456789:AA-your-bot-token-from-BotFather
TELEGRAM_CHAT_ID=123456789
EVS_SCHEDULE_TIME=16:00
EVS_LOGIN_URL=https://nus-utown.evs.com.sg/SUTD/
EVS_HEADLESS=1
```

| Key | Required | Meaning |
|---|---|---|
| `EVS_LOGIN_ID` | yes | EVS portal Login ID (max 10 characters on the portal form) |
| `EVS_PASSWORD` | yes | EVS portal password (max 12 characters on the portal form) |
| `TELEGRAM_BOT_TOKEN` | yes | Bot token from @BotFather (format `123456789:AA...`) |
| `TELEGRAM_CHAT_ID` | yes | Numeric chat ID that receives the messages (can be negative for groups) |
| `EVS_SCHEDULE_TIME` | no | Daily run time in local 24-hour `HH:MM`; default `16:00`. Read by `scripts/register_task.ps1`; re-run it after changing this |
| `EVS_LOGIN_URL` | no | Portal entry URL; default `https://nus-utown.evs.com.sg/SUTD/` |
| `EVS_HEADLESS` | no | `1` (default) hides the browser; `0` shows it for debugging |

`.env` is gitignored. Process environment variables with the same names
override it. Format is one `KEY=value` per line; `#` starts a comment. Wrap a
value in double quotes if it begins or ends with a space.

## Files

| Path | Purpose |
|---|---|
| `check_credit.py` | Daily job entry point: lock, dedupe, scrape, format, send, record state |
| `evs.py` | Playwright login, navigation and the label-anchored credit parser |
| `notify.py` | Telegram `sendMessage` with bounded retries and token redaction |
| `settings.py` | Loads `.env`, chooses the data directory |
| `setup_credentials.py` | Optional helper: interactive `.env` writer, `find-chat-id`, `test` |
| `discover.py` | Headed inspection run; saves a redacted HTML fixture of the real credit page and sends the discovered credit to Telegram as a test |
| `scripts/register_task.ps1` | Registers/removes the daily Task Scheduler job at `EVS_SCHEDULE_TIME` (default 16:00) |
| `tests/check_parser.py` | Parser checks against HTML fixtures |
| `tests/check_logic.py` | Job, dedupe, retry, failure-message and Telegram checks with stubs |
| `tests/check_browser.py` | Real headless Chromium against a local mock frameset portal |
| `tests/fixtures/` | Synthetic HTML snippets plus `captured_credit.html`, the redacted real page saved by `discover.py` |

## One-time setup

All commands run from the repository root in PowerShell.

### 1. Virtual environment

Already created as `.venv`. To recreate it elsewhere:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

### 2. Configure `.env`

#### Option A — by hand

1. Create `.env` from the template and open it:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

2. Fill in `EVS_LOGIN_ID`, `EVS_PASSWORD` and `TELEGRAM_BOT_TOKEN`.
3. Find `TELEGRAM_CHAT_ID`: send any message (e.g. `hi`) to your bot in
   Telegram, wait a few seconds, then open this URL in a browser, replacing
   `<TOKEN>` with your bot token:

   ```
   https://api.telegram.org/bot<TOKEN>/getUpdates
   ```

   Copy the number after `"chat":{"id":` and use it as `TELEGRAM_CHAT_ID`.
   (That URL puts the token in the browser's history; the helper below avoids
   that.)
4. Save the file. The optional keys (`EVS_SCHEDULE_TIME`, `EVS_LOGIN_URL`,
   `EVS_HEADLESS`) can be left as in the template; edit `EVS_SCHEDULE_TIME` to
   pick your own daily run time (24-hour `HH:MM`, e.g. `09:30`). After changing
   it, run the registration script in [step 5](#5-schedule-it) to apply it.

#### Option B — helper script (optional)

```powershell
.\.venv\Scripts\python.exe setup_credentials.py
```

It asks for the Login ID, EVS password (hidden prompt), Telegram bot token
(hidden prompt), chat ID and daily run time (24-hour `HH:MM`, default `16:00`),
writes them to `.env`, and offers to send a test Telegram message. Blank input
on a re-run keeps the existing value.

Other helper commands:

```powershell
# List chats that messaged your bot and offer to write the single match to .env
.\.venv\Scripts\python.exe setup_credentials.py find-chat-id

# Validate .env and send a test Telegram message
.\.venv\Scripts\python.exe setup_credentials.py test
```

Either option ends with the same `.env`; the script is a convenience, not a
requirement.

### 3. Confirm the real post-login flow (one headed run)

The public login page is frames-based (`leftFrame` holds the login form and
posts to `/SUTDMain/loginServlet`). The post-login menu is only visible with a
real account, so do one visible run:

```powershell
.\.venv\Scripts\python.exe discover.py
```

It opens a browser, logs in with the credentials from `.env` (or lets you log
in by hand if you pass `--manual-login` or the automatic login does not
complete), tries `Web Calculator → View Meter Credit`, prints every frame and
the DOM around **Last Recorded Credit**, and saves a **redacted** copy to
`tests/fixtures/captured_credit.html`. If the automated menu click does not
work, navigate by hand in that browser window and press Enter in the terminal
when the credit is on screen.

When a credit value is read, `discover.py` also sends the same success message
the daily job would send to your Telegram chat, so you can check bot delivery
and output on the spot. Pass `--no-telegram` to skip that. Discovery never
reads or changes the daily state file, so it does not consume the day's
scheduled message. Apart from the wording of the menu links it clicks
(**Web Calculator**, **View Meter Credit**), discovery does not drive the
daily job; the job repeats the same steps headlessly on its own schedule.

* If discovery reads the value successfully, nothing else is needed.
* `captured_credit.html` is a redacted copy of the real credit page and is
  used by `tests/check_parser.py`. If the portal layout changes and discovery
  stops finding the value, the selectors and parser in `evs.py` can be adjusted
  using the discovery output.

### 4. First live check

```powershell
# Scrape the portal and print the message; sends nothing and changes no state
.\.venv\Scripts\python.exe check_credit.py --dry-run

# Real run: sends the Telegram message and records today's state
.\.venv\Scripts\python.exe check_credit.py
```

`--dry-run` validates the `.env` settings (it exits with code 2 if a required
key is missing) and the portal scrape without calling Telegram. Compare the
real message with what the website shows. A second plain run on the same SGT
day logs “already sent; skipping”; `--force` re-sends.

### 5. Schedule it

```powershell
# Runs daily at EVS_SCHEDULE_TIME from .env (default 16:00 local time)
# while you are logged on (including at the lock screen)
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1

# Or: also run while you are logged off / before anyone logs in.
# Windows stores your password for the task; you are prompted for it securely.
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -RunWhetherLoggedOn

# One-off override without editing .env (24-hour HH:MM):
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -At "09:30"
```

The task runs `.venv\Scripts\python.exe check_credit.py` daily at the time in
`EVS_SCHEDULE_TIME` (default 16:00, local time), with
*wake the computer*, *run as soon as possible after a missed start*, and *allow
running on battery*. It restarts twice, one minute apart, if the script exits
with a failure code.

**Change the daily time later**

1. Edit `EVS_SCHEDULE_TIME` in `.env`, for example `EVS_SCHEDULE_TIME=09:30`.
2. Run `powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1`
   again. It prints where the time came from:
   `Schedule: daily at 09:30 local time (from EVS_SCHEDULE_TIME in .env)`.
3. Check the next run:
   `Get-ScheduledTaskInfo -TaskName "EVS Credit Telegram" | Format-List NextRunTime`.

Passing `-At "HH:MM"` to the script overrides the `.env` value for that one
registration only.

Remove the task with:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Remove
```

Run it once now and check the result:

```powershell
Start-ScheduledTask -TaskName "EVS Credit Telegram"
Get-ScheduledTaskInfo -TaskName "EVS Credit Telegram" | Format-List LastRunTime,LastTaskResult,NextRunTime
```

Background facts for the laptop, once:

* The trigger fires at **`EVS_SCHEDULE_TIME` local time** (default 16:00);
  message timestamps are always SGT. After editing `EVS_SCHEDULE_TIME`, run
  `scripts\register_task.ps1` again to apply it.
* `-WakeToRun` only works if the power plan allows wake timers
  (Control Panel → Power Options → Change plan settings → Advanced → Sleep →
  Allow wake timers = Enable). Many laptops ignore wake timers on battery or
  with the lid closed; if the PC is off or asleep at the scheduled time, the
  task runs as soon as it is next on, and the message arrives late.
* If the PC stays off past midnight SGT, the missed run is skipped rather than
  sending yesterday's figure today (dedupe is by SGT date).

## Behaviour details

**Daily dedupe.** `state.json` stores `last_sent_date` (SGT date). If a message
for today was already delivered, the job exits without opening a browser —
unless `--force` is given. State is written only after Telegram confirms, so a
failed send does not consume the day.

**Retries.**

| Failure | Retry? |
|---|---|
| Portal unreachable before the login form is submitted | 3 attempts, 5 s apart |
| Anything after the login was submitted | Never retried in the same run, to avoid account lockout |
| Login rejected by the portal | Never retried; failure message sent |
| Telegram network error / HTTP 5xx / HTTP 429 | Up to 5 attempts with exponential backoff (429 honours `retry_after`, capped at 30 s) |
| Telegram HTTP 4xx (bad token, wrong chat) | Not retried; logged |

**Failure messages** use the same timestamp format, state what went wrong
(e.g. *Login was rejected…*, *The EVS portal did not show a readable 'Last
Recorded Credit' value…*, *The EVS portal could not be reached…*), and end with
`No balance is reported for this run.` Nothing that looks like an amount is
included.

**Exit codes** of `check_credit.py`: `0` delivered (or skipped / dry run),
`2` Telegram configuration missing so nothing could be sent, `3` Telegram
delivery failed.

**Privacy and logs.** The EVS password and Telegram bot token are read from
`.env` at run time; nothing is stored in Windows Credential Manager. Logs
contain event lines, parsed amount, and URLs with query strings and
`;jsessionid=` stripped; they never contain passwords, tokens, cookies or
session IDs. `discover.py` redacts emails, long digit runs (meter or account
numbers), session IDs, your Login ID and the EVS password before saving a
fixture.

**Where data lives** (not in the repo):

```
%LOCALAPPDATA%\evs-credit-bot\
  state.json   last sent SGT date, status, timestamp
  check.log    rotating log (512 KB × 3 backups)
  run.lock     prevents two runs (e.g. scheduled + manual) overlapping
```

Set `EVS_DATA_DIR` to override that location.

## Rotating credentials

Edit `EVS_PASSWORD` / `TELEGRAM_BOT_TOKEN` in `.env` directly, or re-run
`setup_credentials.py` and enter the new value. For a new bot, find the chat ID
again and update `TELEGRAM_CHAT_ID`. After a password change, confirm the new
password works by hand on the website before the next scheduled run; a
rejected login is reported once and not retried. If the token leaks, revoke it
in @BotFather (`/revoke`) and put the new token in `.env`; other `.env` values
stay as they are.

## Testing

```powershell
.\.venv\Scripts\python.exe tests\check_parser.py   # 22 checks: fixtures + edge cases + real captured page
.\.venv\Scripts\python.exe tests\check_logic.py    # 22 checks: job logic, dedupe, retries, Telegram stubs
.\.venv\Scripts\python.exe tests\check_browser.py  # 5 checks: headless Chromium vs local mock portal
```

`check_parser.py` includes the real page captured by `discover.py`
(`tests\fixtures\captured_credit.html`) plus synthetic edge cases.
`check_logic.py` also covers `discover.py`'s Telegram test message and the
`.env` loaders. `check_browser.py` uses a local mock of the portal's frameset
(no EVS account is touched): successful login and credit read, wrong password
→ one login POST then `LoginRejected`, renamed label → `PageChanged`, blank
value → `PageChanged` (not `S$0.00`), unreachable host → retryable
`TransientError`.

## Limitations

* The PC must be on and the user session available (unless you registered with
  `-RunWhetherLoggedOn`, in which case Windows can start it at the logon
  screen after a reboot).
* Website changes, CAPTCHA or MFA on the portal will stop unattended login;
  the job reports the failure instead of guessing.
* "Last Recorded Credit" is the meter's last recorded figure, not a live
  reading.
* The automation visits only the portal entry, the calculator and the meter
  credit page, once a day; make sure that fits the portal's terms of use.
* For exactly-on-time delivery independent of this PC, move the same folder to
  an always-on VPS and run `check_credit.py` from cron/Task Scheduler there.
