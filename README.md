# PM Surya Ghar application availability monitor

Watches the Government of India's
[PM Surya Ghar: Muft Bijli Yojana](https://pmsuryaghar.gov.in/) portal and tells
you the moment it stops saying *"Portal is now closed for accepting new
Applications"*.

Telegram gets every status update. WhatsApp gets exactly one message, ever:
the portal opening.

Runs on GitHub Actions, on a self-hosted runner, at no infrastructure cost.

> **The runner must be in India.** `pmsuryaghar.gov.in` geo-blocks non-Indian
> traffic at CloudFront, so GitHub-hosted runners get a flat `403` and can
> never monitor it. This is confirmed, not theoretical - see
> [Where it runs](#where-it-runs). Everything else about the design is
> unaffected.

---

## Contents

- [What it actually checks](#what-it-actually-checks)
- [What it cannot tell you](#what-it-cannot-tell-you)
- [How it decides](#how-it-decides)
- [Notification rules](#notification-rules)
- [Where it runs](#where-it-runs)
- [Architecture](#architecture)
- [Deployment](#deployment)
  - [1. Create the repository](#1-create-the-repository)
  - [2. Create the Telegram bot](#2-create-the-telegram-bot)
  - [3. Set up WhatsApp Cloud API](#3-set-up-whatsapp-cloud-api-optional)
  - [4. Add the GitHub secrets](#4-add-the-github-secrets)
  - [5. Verify with a manual run](#5-verify-with-a-manual-run)
  - [6. Let the schedule take over](#6-let-the-schedule-take-over)
- [Running locally](#running-locally)
- [Configuration](#configuration)
- [Cost breakdown](#cost-breakdown)
- [Known limitations](#known-limitations)

---

## What it actually checks

This is not an uptime checker. `pmsuryaghar.gov.in` has been up the whole time
the portal has been refusing new applications.

Every run loads two real pages in a headless Chromium browser and reads four
signals:

| Signal | Source | What it proves |
|---|---|---|
| **A** Header `<marquee>` text | rendered DOM on both the public site and the consumer host | The closure banner is **compiled into the Angular bundle**. Removing it requires a front end redeploy. |
| **B** Announcements feed | `api/announcements`, as the page itself fetches it | Admin-editable content, so it can change before a redeploy. Independent of A. |
| **C** Registration entry form | "Apply For Rooftop Solar" heading, mobile input, CAPTCHA, Verify button on the consumer login page | The entry point is reachable. |
| **D** Sanity markers | navigation hydrated, announcements non-empty, scheme counters numeric | We are looking at a working portal, not a WAF block or a half-rendered page. |

A and B are genuinely independent channels: one is a build artifact, the other
is database content. That is what makes a corroborated reading meaningful.

Full research notes, including the exact strings, API paths and the bundle
grep that proved the banner is hardcoded, are in
[`docs/phase1-research.md`](docs/phase1-research.md).

## What it cannot tell you

**It cannot prove a new application will submit successfully.**

The step that is actually blocked is "Apply for Solar Rooftop", which sits
behind mobile-OTP login. Reaching it would mean defeating a CAPTCHA,
automating authentication, and storing a consumer's phone number and session
as secrets. This monitor deliberately does none of that.

So treat the OPEN alert as **"go try now"**, not as a guarantee. The portal
could drop the banner slightly before or slightly after the backend starts
accepting applications. Either way you get told to go look.

It also does not reverse-engineer the portal's API authentication. Every API
call on the site carries a bearer token derived from an encrypted `crd` blob
plus a signed `x-ts` header, both computed by obfuscated client-side
JavaScript. Reimplementing those would be circumventing an access control, so
instead the monitor loads the real pages in a real browser and reads the
responses the site requests on its own. One page load per host, per run.

## How it decides

```
transport or render failure, or any sanity marker missing   ->  UNKNOWN
closure phrase found in the banner or the announcements      ->  CLOSED
all markers present and no closure phrase anywhere           ->  OPEN
anything else                                                ->  UNKNOWN
```

Three properties this buys:

- **OPEN requires positive evidence.** The sanity markers must be *found*
  before OPEN is reachable, so a blank page, a WAF block or a redesign that
  breaks a selector yields UNKNOWN. A UI change can never produce a false
  opening alert.
- **Closure phrases are a pattern list, not one exact string.** A reworded
  banner still reads CLOSED. Each pattern ties a closure word to *new
  applications* specifically, so "New vendor registration has been closed"
  does not match.
- **A new opening is re-verified** by a second page load about 20 seconds
  later in a fresh browser context. Both readings must say OPEN before the
  critical alert fires. Re-verification is skipped when the portal was already
  known to be open, since there is nothing to confirm.

Every decision records its evidence into the state file, so any alert can be
audited after the fact.

## Notification rules

| Event | Telegram | WhatsApp |
|---|---|---|
| First run, portal CLOSED | Yes | No |
| First run, portal already OPEN | Yes | **Yes** |
| CLOSED, every ~10 min | Yes | No |
| CLOSED → OPEN | **Immediately, repeated 50×** | **Immediately, once** |
| OPEN, every ~10 min | Yes | No |
| OPEN → CLOSED | Immediately | No |
| UNKNOWN, below the failure threshold | Silent | No |
| 3 consecutive UNKNOWN results | Yes (then 3 h cooldown) | No |
| Checks recovered after a failure alert | Yes | No |
| Portal front end redeployed | Yes | No |

The two channels are fully independent. A WhatsApp outage cannot stop the
Telegram alert, and a Telegram outage cannot stop WhatsApp.

### Why the opening alert repeats 50 times on Telegram

This is the one message the entire system exists to deliver, and a single
push notification is easy to miss: phone on silent, Do Not Disturb, a glance
that lands a second too late. So instead of sending it once, the monitor
sends it **50 times** on Telegram (`telegram.opening_alert_repeat_count` in
`config/settings.yaml`), paced one message per second to stay clear of
Telegram's per-chat flood limits.

**WhatsApp is deliberately never repeated** — it stays at exactly one
message. Two reasons: it is billed per message, so 50 sends is 50× the cost
for no real benefit once the first one lands; and Meta's template/quality
policies can flag or throttle a number that bursts the same template
dozens of times in a few seconds. One WhatsApp message plus 50 Telegram
messages is the balance this monitor ships with.

The result is reported as `ok` the moment even one of the 50 gets through —
the whole point is redundancy, so one delivered message means you were
actually notified, and a few dropped sends alongside it should not make the
run look like a failure.

### Night mode

Between **23:00 and 08:00 IST** the routine messages are held so repeated
updates do not wake you. The portal opening is the one thing worth waking
for, so that always gets through.

| Message | 23:00 to 08:00 | 08:00 to 23:00 |
|---|---|---|
| Opening alert (Telegram repeated, plus WhatsApp) | **Sent** | Sent |
| Retry of a failed WhatsApp opening alert | **Sent** | Sent |
| First-run "monitor is now running" | **Sent** | Sent |
| 10-minute status update (CLOSED or OPEN) | Held | Sent |
| Closing alert (open to closed) | Held | Sent |
| Failure alert, recovery notice, redeploy notice | Held | Sent |

Held is not lost. Checks keep running every 10 minutes all night, so
detecting an opening is exactly as fast as by day. The monitor still records
what it sees, but does not mark a held message as sent, so the first run at
08:00 delivers it: a normal status update with the current counters, plus any
failure alert or redeploy notice that came up overnight. If the portal closed
overnight, that first run sends the real "closed again" alert, stamped with the
time it actually closed, in place of the status update.

A few details worth knowing:

- The window includes 23:00 and excludes 08:00, and it wraps midnight.
- While the portal stays open overnight there are no 10-minute reminders. The
  burst when it first opened is the alert.
- If the portal closes at night and reopens the same night, the reopening
  alerts again.
- The "monitor is now running" message only appears when the monitor has no
  saved state. After the first run it will not repeat, so a night-mode
  rollout on a monitor that is already running sends no confirmation.
- Times are quoted strings in `config/settings.yaml`. An unquoted `23:00` is
  read by YAML as the number 1380, and the loader rejects that with an error
  instead of guessing. A malformed time fails when the config loads, never
  silently at 23:00.

### Duplicate alert prevention

Three mechanisms, layered:

1. The workflow uses a `concurrency` group with `cancel-in-progress: false`,
   so at most one run touches state at a time.
2. State is written with **compare-and-swap** before anything is sent. If an
   overlapping run already claimed this check, our write is rejected with 409
   and we send nothing. Claim first, then send.
3. `open_alert_episode` marks an open window as already announced. It is only
   cleared when the portal closes again, so a reopening can alert afresh.

The one thing claim-first can lose is a message whose send fails after the
claim succeeded. For the critical WhatsApp alert that is handled explicitly:
`whatsapp_open_alert_pending` stays set until a send actually succeeds, so the
next run retries the WhatsApp leg **without** resending the Telegram message.

## Where it runs

The portal is behind Amazon CloudFront with a geographic restriction. From a
GitHub-hosted runner, both hosts answer:

```
403 ERROR
The request could not be satisfied.
The Amazon CloudFront distribution is configured to block access from your country.
```

That is a deliberate access control, so routing around it with a proxy or a
VPN is out of scope. GitHub-hosted runners are in US Azure regions and cannot
be relocated on any free plan, so the runner has to be yours and it has to be
in India.

`monitor.yml` therefore targets `runs-on: [self-hosted, pmsg-india]`. Two
supported ways to provide that, both free:

| | Where | 24x7? |
|---|---|---|
| **A** | An Oracle Cloud **Always Free** Arm VM in **Mumbai** or **Hyderabad** | Yes |
| **B** | Your own Mac, as a runner or straight from launchd | Only while it is awake |

Full setup for both, including the one-time browser dependency install and
the runner service, is in
[`docs/self-hosted-runner.md`](docs/self-hosted-runner.md).

The detection logic, the state branch, the concurrency guard and both
notification channels are identical either way. Only the executing machine
changes.

### A note on self-hosted runners and visibility

GitHub advises using self-hosted runners only with private repositories,
because anyone can fork a public repo and open a pull request whose code your
machine would then execute.

`monitor.yml` is triggered only by `schedule` and `workflow_dispatch`, neither
of which a fork can trigger, and `tests.yml` - the only workflow listening to
`pull_request` - runs on GitHub-hosted runners. **Do not add `pull_request` to
any workflow that targets `self-hosted`.**

Since the monitor no longer consumes GitHub-hosted minutes, the original
reason for making this repository public is gone, and self-hosted minutes are
free and unlimited on private repos too. Going private costs nothing and
removes the risk outright:

```bash
gh repo edit <owner>/pm-surya-ghar-monitor --visibility private \
  --accept-visibility-change-consequences
```

## Architecture

```
src/
├── monitor.py               orchestration + CLI entry point
├── website_checker.py       Playwright page loads  ->  Observation
├── availability_detector.py Observation            ->  CheckResult
├── notification_manager.py  routing rules (pure) + delivery
├── messages.py              message bodies
├── telegram_notifier.py     Telegram Bot API
├── whatsapp_notifier.py     Meta WhatsApp Cloud API
├── notification_channel.py  shared retry / backoff / redaction
├── state_manager.py         MonitorState + two stores
├── config.py                YAML settings, env credentials
├── models.py                PortalStatus, Observation, CheckResult
└── logger.py                logging with secret scrubbing
```

Only `website_checker.py` touches a browser and only the notifiers and
`state_manager.py` touch the network. Everything else is pure, which is why
the offline suite covers the whole decision surface in under a second.

### Why state lives on a branch

Each Actions run is a fresh process, so the last confirmed status, the last
notification timestamps and the alert-already-sent flags have to be stored
somewhere. The options, and why this one:

| Option | Verdict |
|---|---|
| **Actions cache** | Evictable and branch-scoped. Losing state silently re-arms the opening alert. Wrong tool. |
| **Artifacts** | Expire, and there is no read-modify-write primitive. |
| **A Gist** | Works, but needs a personal access token with account-wide `gist` scope. More privilege than the job needs. |
| **`git push` from the runner** | Works, but races are resolved by retry rather than rejection. |
| **Contents API on a dedicated branch** ✅ | Real compare-and-swap: a `PUT` carrying a stale blob sha is rejected with 409. Needs only the built-in `GITHUB_TOKEN` with `contents: write`. |

Security and reliability notes you should be aware of:

- On a **public** repository the `monitor-state` branch is world-readable. The
  file holds statuses, timestamps and detection evidence. No credentials, no
  phone numbers, nothing personal. Keep it that way.
- The workflow requests `permissions: contents: write` and nothing else.
- `GITHUB_STATE_TOKEN` is **not required**. It exists only as an override if
  you ever want to store state in a different repository.
- The branch is created automatically on first run as an orphan commit, so
  it carries no history from `main`.
- Commits by `GITHUB_TOKEN` do not trigger workflows, so there is no loop.

---

## Deployment

### 1. Create the repository

```bash
cd pm-surya-ghar-monitor
git init -b main
git add .
git commit -m "PM Surya Ghar availability monitor"
gh repo create pm-surya-ghar-monitor --public --source=. --push
```

No `gh`? Create an empty **public** repo named `pm-surya-ghar-monitor` on
github.com, then:

```bash
git remote add origin https://github.com/<your-username>/pm-surya-ghar-monitor.git
git push -u origin main
```

Public matters: Actions minutes are only unlimited on public repositories.

### 2. Create the Telegram bot

1. In Telegram, message [`@BotFather`](https://t.me/BotFather).
2. Send `/newbot`. Give it any name, and a username ending in `bot`.
3. BotFather replies with a token like `8123456789:AAH...`. That is
   **`TELEGRAM_BOT_TOKEN`**.
4. Open a chat with your new bot and send it anything, for example `hi`.
   A bot cannot message you until you have messaged it first.
5. Get your chat ID:

   ```bash
   curl -s "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates" \
     | python3 -c 'import json,sys; print(json.load(sys.stdin)["result"][0]["message"]["chat"]["id"])'
   ```

   That number is **`TELEGRAM_CHAT_ID`**. If `result` is empty, send your bot
   another message and retry.

Verify both before going further:

```bash
curl -s -X POST "https://api.telegram.org/bot<YOUR_TOKEN>/sendMessage" \
  -H 'Content-Type: application/json' \
  -d '{"chat_id":"<YOUR_CHAT_ID>","text":"PM Surya Ghar monitor: test"}'
```

### 3. Set up WhatsApp Cloud API (optional)

Telegram alone is fully functional. Skip this and set
`notifications.whatsapp.enabled: false` if you do not want it.

1. Go to [developers.facebook.com](https://developers.facebook.com/) →
   **My Apps** → **Create App** → type **Business**.
2. Add the **WhatsApp** product. This provisions a test phone number and a
   test business account.
3. Under **WhatsApp → API Setup**:
   - Copy the **Phone number ID** → **`WHATSAPP_PHONE_NUMBER_ID`**.
   - Add your own number under **To**, and complete the verification code
     step. A test number can only message verified recipients.
   - Your number in international format without `+` or spaces, for example
     `919812345678` → **`WHATSAPP_RECIPIENT_NUMBER`**.
4. Get a **permanent** access token → **`WHATSAPP_ACCESS_TOKEN`**:
   - The token shown on the API Setup page expires in 24 hours. Do not use it
     for the monitor.
   - Go to **Business Settings → Users → System Users**, create a system user
     with the **Admin** role, assign it your WhatsApp app with full control,
     then **Generate new token** with the `whatsapp_business_messaging` and
     `whatsapp_business_management` scopes and no expiry.
5. Create the message template. The exact body, category, sample value and
   button are in [`docs/whatsapp-template.md`](docs/whatsapp-template.md).
   Approval usually takes minutes.
6. **Send yourself a test message** using the snippet at the end of that
   document. Finding out the template is broken at the moment the portal
   opens defeats the entire purpose.

### 4. Add the GitHub secrets

**Settings → Secrets and variables → Actions → New repository secret.**

| Secret | Required | Value |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Yes | From BotFather, e.g. `8123456789:AAH...` |
| `TELEGRAM_CHAT_ID` | Yes | Your numeric chat ID |
| `WHATSAPP_ACCESS_TOKEN` | For WhatsApp | Permanent system user token |
| `WHATSAPP_PHONE_NUMBER_ID` | For WhatsApp | From WhatsApp → API Setup |
| `WHATSAPP_RECIPIENT_NUMBER` | For WhatsApp | e.g. `919812345678` |
| `GITHUB_STATE_TOKEN` | **No** | Only if you store state in another repo |

`GITHUB_TOKEN` is provided by Actions automatically. Do not create it.

Nothing else is needed. No credential belongs in `config/settings.yaml`, and
there is no code path that reads one from there.

### 5. Set up the India runner

**This is the step without which nothing works.** Follow
[`docs/self-hosted-runner.md`](docs/self-hosted-runner.md), then confirm the
runner shows as **Idle** under **Settings → Actions → Runners**.

Before registering it, verify the machine can actually reach the portal:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://pmsuryaghar.gov.in/
```

`200` means go ahead. `403` means that machine is not in India.

### 6. Verify with a manual run

**Step 1 — a dry run that sends nothing and writes nothing.**

1. Repository → **Actions** tab.
2. If you see *"Workflows aren't being run on this forked repository"* or a
   prompt to enable workflows, click **I understand my workflows, go ahead and
   enable them**.
3. Pick **PM Surya Ghar availability monitor** in the left sidebar.
4. **Run workflow** → tick **check_only** → **Run workflow**.
5. Wait about two minutes, open the run, and read the job summary.

You want to see:

```json
{
  "status": "CLOSED",
  "confidence": 1.0,
  "evidence": {
    "closure_signals": ["home_marquee", "consumer_marquee", "announcements"],
    "missing_markers": [],
    "registration_form_complete": true,
    "application_count": 9531102
  }
}
```

Three closure signals, no missing markers, and a real application count means
the runner can see the portal properly. That is a pass.

If instead you get `"status": "UNKNOWN"` with `home_error` mentioning a timeout
or a 403, the runner is being blocked. See
[Known limitations](#known-limitations) for what to do.

**Step 2 — a real run that notifies and persists.**

1. **Run workflow** again, this time with **check_only** unticked.
2. Within a minute you should get a Telegram message beginning
   *"✅ PM Surya Ghar monitor is now running."*
3. Check that the `monitor-state` branch now exists, with `state.json` showing
   `"last_status": "CLOSED"`.

No WhatsApp message should arrive. That is correct: WhatsApp only fires on an
opening.

**Step 3 — prove the critical path.** Send yourself the test WhatsApp message
from [`docs/whatsapp-template.md`](docs/whatsapp-template.md). This is the only
way to know the template is approved and the token works.

### 7. Let the schedule take over

Nothing more to do. The cron in `.github/workflows/monitor.yml` fires every
10 minutes from then on.

To confirm it is alive: the Actions tab should show runs appearing, and you
should get a Telegram status update roughly every 10 minutes - in practice,
on every successful check.

---

## Running locally

```bash
cd pm-surya-ghar-monitor
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/playwright install chromium
```

Check the portal right now, without state or notifications:

```bash
.venv/bin/python -m src.monitor --check-only
```

A full run against a local state file:

```bash
export TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=...
.venv/bin/python -m src.monitor --state-backend local
```

Tests:

```bash
.venv/bin/python -m pytest tests/ -v              # offline, ~0.5 s
PMSG_LIVE=1 .venv/bin/python -m pytest tests/test_website_checker_live.py -v
```

The live suite hits the real portal and takes about 50 seconds.

## Configuration

Behaviour lives in [`config/settings.yaml`](config/settings.yaml). The values
worth knowing about:

| Key | Default | Meaning |
|---|---|---|
| `monitoring.interval_minutes` | `10` | Wording in messages only. The real cadence is the cron in `monitor.yml`. |
| `monitoring.failure_threshold` | `3` | Consecutive UNKNOWN results before a failure alert. |
| `monitoring.page_retries` | `2` | Retries per page load, with exponential backoff. |
| `monitoring.reverify_open` | `true` | Confirm a new opening with a second page load. |
| `telegram.periodic_interval_minutes` | `10` | Routine status cadence. Matches `monitoring.interval_minutes`, so in practice every successful check sends one. |
| `telegram.failure_cooldown_minutes` | `180` | Silence after a failure alert. |
| `telegram.opening_alert_repeat_count` | `50` | How many times the opening alert is sent on Telegram. WhatsApp is never repeated, regardless of this value. |
| `telegram.opening_alert_repeat_delay_seconds` | `1.0` | Pause between each repeat, to stay clear of Telegram's flood limits. |
| `telegram.quiet_hours_enabled` | `true` | Night mode on or off. |
| `telegram.quiet_hours_start` | `"23:00"` | Start of the quiet window, IST, quoted `HH:MM`. |
| `telegram.quiet_hours_end` | `"08:00"` | End of the quiet window, IST, quoted `HH:MM`. Messages resume at this minute. |
| `telegram.notify_on_build_change` | `true` | Heads-up when the portal front end is redeployed. Set `false` if it gets noisy. |
| `whatsapp.enabled` | `true` | Set `false` to run Telegram-only. |
| `state.backend` | `github` | `local` for a plain file. |

Changing the schedule means editing the `cron` in the workflow, not this file.

## Cost breakdown

| Item | Cost |
|---|---|
| GitHub Actions, self-hosted runner | **₹0.** Self-hosted minutes are free and unlimited on public *and* private repos. |
| The runner machine, option A | **₹0.** Oracle Cloud Always Free Arm VM in Mumbai or Hyderabad, free indefinitely rather than a 12-month trial. |
| The runner machine, option B | **₹0.** Your own Mac, plus a little electricity. |
| `tests.yml` on GitHub-hosted runners | **₹0.** ~30 s per push, against 2,000 free minutes a month even when private. |
| Repository storage | **₹0.** The state branch is a few KB. |
| Playwright, Python, every dependency | **₹0.** Open source. |
| Telegram Bot API | **₹0.** No charge, no template approval, no sending allowance to worry about. |
| **WhatsApp Cloud API** | **Not free.** See below. |
| **Total recurring** | **₹0 for the monitoring itself** + a fraction of a rupee if WhatsApp ever fires. |

### The honest WhatsApp position

I am not going to tell you WhatsApp messaging is free, because it is not.

- Meta **removed** the old allowance of 1,000 free service conversations per
  month in late 2025 and moved to **per-message pricing**, billed by template
  category and recipient country.
- A business-initiated message **requires an approved template**. There is no
  way around that outside a 24-hour customer service window.
- For India, a **UTILITY** template costs a small fraction of a rupee per
  message. **MARKETING** costs more. Rates change, so check the current
  number on Meta's
  [WhatsApp pricing page](https://developers.facebook.com/docs/whatsapp/pricing/)
  before you enable it.
- The WhatsApp Business Platform also needs a Meta Business account, and a
  **test** phone number can only message recipients you have verified. Moving
  to a production sender requires business verification.

Because this channel fires on one event — the portal opening — your realistic
lifetime WhatsApp spend is one message. Call it a rounding error, but it is
not zero, and the setup effort is real. Telegram stays primary for a reason.

### GitHub Actions limits worth knowing

- **Self-hosted runner minutes are never metered**, on any repository
  visibility. The 2,000-minute free tier applies only to GitHub-hosted
  runners, which this monitor no longer uses for checks. At ~90 seconds every
  10 minutes, a GitHub-hosted schedule would have consumed roughly 6,500
  minutes a month, so this is just as well.
- **Scheduled workflows are best-effort.** GitHub queues them and routinely
  delays them, worst of all on the hour when everyone's crons collide. A
  `*/10` schedule realistically means a check every 10–20 minutes. This is
  documented GitHub behaviour, not a bug in the monitor. Nothing here claims
  real-time monitoring.
- **Schedules are disabled after 60 days of repository inactivity** on public
  repos. GitHub emails you first. The monitor commits to the state branch on
  most runs, which is repository activity and should keep it alive, but do not
  bet the whole thing on that — if the Telegram updates go quiet, check the
  Actions tab.
- `concurrency` queues overlapping runs rather than cancelling them, so a slow
  run delays the next one instead of corrupting state.

## Known limitations

**It only works from India, and that is now a hard dependency.** CloudFront
geo-blocks the portal, so the monitor is only as reliable as the Indian
machine running it. On a Mac that means no checks while it sleeps; on a free
cloud VM it means your checks stop if the provider reclaims the instance.
Oracle's Always Free tier can reclaim idle Arm capacity, so if the Telegram
updates go quiet, check the runner before suspecting the code. The monitor
cannot alert you that it is itself down — that is what the status heartbeat
is for: silence is the signal.

**A browser is mandatory.** The site is an Angular SPA whose HTML shell is
5.7 KB of `<app-root></app-root>`, so there is no lightweight `requests` path.
Each check launches Chromium, which is why the runner needs ~1 GB free and a
few seconds of CPU.

**Detection is national, not per-state.** The closure banner is a single
national notice on every page for every visitor, and DISCOM selection happens
after OTP login. If MNRE ever reopens state by state, this monitor sees the
national messaging change, which is still the right trigger for "go look".

**The portal is sometimes just slow.** During testing the homepage took over
45 seconds to hydrate on one occasion while the consumer host stayed fast.
`request_timeout_seconds` is set to 75 for that reason. A run that still times
out reports UNKNOWN, which is the correct answer, and the next run is 10
minutes away. Three such runs in a row produce one Telegram failure alert.

**A healthy homepage is required before OPEN is possible.** The scheme
counters come only from the homepage, and they are one of the markers that
must be present for an OPEN verdict. So if the homepage is degraded at the
exact moment the portal reopens, that run reports UNKNOWN and the alert waits
for the next one. This is deliberate: a delayed alert is recoverable, a false
one is not.

**The periodic update can drift.** It is sent on the first check at or after
the interval, so with cron jitter and the self-hosted runner's own startup
overhead, expect "roughly every 10 minutes" rather than exactly 10.

**Build-change notices can be chatty.** The portal front end is redeployed
reasonably often — the fingerprint changed from `main.677b5b4f67c9eea8.js` to
`main.7807b3287934c56d.js` during a single afternoon of research. Each one
produces one Telegram message. Set `notify_on_build_change: false` if you
would rather not know.

**A reworded banner could, in principle, slip through.** The patterns in
`availability_detector.py` cover the current wording plus the obvious
variants. If MNRE invents wording none of them match while the sanity markers
all still pass, the monitor would report OPEN when it should report CLOSED.
That is a false positive on the safe side — you would go look at the portal
and find it closed — but it is the real residual risk in this design.

**No alert is instant.** Between cron jitter, a ~90 second run and the
20-second re-verification, expect to hear about an opening within roughly
10–25 minutes of the portal changing. That is the honest number.

---

## Acceptable use

This monitor makes two ordinary page loads per run against a public government
website, roughly 288 page loads a day in total, with timeouts, bounded retries
and exponential backoff. It does not bypass CAPTCHA, authentication, rate
limits or any other protection mechanism, and it does not automate the
application workflow itself. If you change the cadence, keep it polite.

## Licence

[MIT](LICENSE).
