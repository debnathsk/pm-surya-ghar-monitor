# Running the monitor from India

## Why this is necessary

`pmsuryaghar.gov.in` sits behind Amazon CloudFront with a **geographic
restriction**. From a GitHub-hosted runner, both hosts return:

```
403 ERROR
The request could not be satisfied.
The Amazon CloudFront distribution is configured to block access from your country.
```

That is a deliberate access control, so routing around it with a proxy or VPN
is out of scope. The monitor has to run from inside India.

GitHub-hosted runners live in US Azure regions. Region selection exists only
for larger runners with Azure private networking, which is an enterprise
feature. **There is no way to get a GitHub-hosted runner in India**, so the
runner has to be yours.

Nothing else about the design changes. The detection logic, the
`monitor-state` branch, the compare-and-swap concurrency guard and both
notification channels are identical. Only the machine executing the check
moves.

---

## Option A — a free VM in an Indian region (recommended for 24×7)

**Oracle Cloud Always Free** includes Arm-based Ampere A1 instances and has
regions in **Mumbai** and **Hyderabad**. It is free indefinitely, not a
12-month trial, and a 1 OCPU / 6 GB shape is ample for a headless browser
every 10 minutes.

Alternatives if you prefer: any small Indian VPS, or an AWS/Azure/GCP instance
in `ap-south-1` / `Central India` / `asia-south1`. Those are not free.

### 1. Create the instance

- Region: **Mumbai (ap-mumbai-1)** or **Hyderabad (ap-hyderabad-1)**.
- Shape: **VM.Standard.A1.Flex**, 1 OCPU, 6 GB (within Always Free).
- Image: **Ubuntu 24.04**. Pin the LTS; Playwright does not support Ubuntu
  26.04 yet, which is the bug that broke the first GitHub-hosted attempt.
- Add your SSH key, then connect:

  ```bash
  ssh ubuntu@<instance-public-ip>
  ```

### 2. Install the prerequisites

```bash
sudo apt-get update
sudo apt-get install -y python3-venv git curl

# Confirm the portal is actually reachable from this machine BEFORE going on.
curl -s -o /dev/null -w '%{http_code}\n' https://pmsuryaghar.gov.in/
```

A `200` means you are good. A `403` means the instance is not in an Indian
region; stop and fix that first.

### 3. Register the runner

In the repository: **Settings → Actions → Runners → New self-hosted runner**,
pick **Linux / ARM64**, and follow the commands GitHub shows you. They look
like this, with a token that is valid for one hour:

```bash
mkdir -p ~/actions-runner && cd ~/actions-runner
curl -o actions-runner-linux-arm64.tar.gz -L \
  https://github.com/actions/runner/releases/download/v2.XXX.X/actions-runner-linux-arm64-2.XXX.X.tar.gz
tar xzf actions-runner-linux-arm64.tar.gz

./config.sh --url https://github.com/debnathsk/pm-surya-ghar-monitor \
            --token <TOKEN_FROM_THE_PAGE> \
            --name pmsg-india-mumbai \
            --labels pmsg-india \
            --unattended
```

The **`--labels pmsg-india`** part matters: `monitor.yml` targets
`runs-on: [self-hosted, pmsg-india]`.

### 4. Install the browser's system libraries, once

```bash
cd ~/actions-runner/_work/pm-surya-ghar-monitor/pm-surya-ghar-monitor 2>/dev/null || cd ~
python3 -m venv ~/.pmsg-venv
~/.pmsg-venv/bin/pip install playwright
sudo ~/.pmsg-venv/bin/python -m playwright install-deps chromium
~/.pmsg-venv/bin/python -m playwright install chromium
```

The workflow refreshes the venv and the browser itself on every run, but
`install-deps` needs root, so it is done here rather than in the workflow.

### 5. Run the runner as a service

```bash
cd ~/actions-runner
sudo ./svc.sh install
sudo ./svc.sh start
sudo ./svc.sh status
```

It now survives reboots. Check it appears as **Idle** under
**Settings → Actions → Runners**.

---

## Option B — your own Mac

Works today and costs nothing, but only while the machine is awake, so it is a
stopgap rather than 24×7 monitoring. Two ways:

### B1. As a self-hosted runner (what is installed today)

Same as above, but choose **macOS / arm64** on the runner page and use
`--labels pmsg-india`.

**`./svc.sh install` is broken for some accounts.** It builds the LaunchAgent
with `sed` using `/` as the delimiter while substituting a path, so any home
directory containing characters it does not escape fails with:

```
sed: 1: "s/{{User}}/...": bad flag in substitute command: 'n'
Failed: failed to create replacement temp file
```

Write the agent yourself instead. After `./config.sh` has registered the
runner:

```bash
RUNNER_DIR="$HOME/actions-runner"
LABEL="actions.runner.<owner>-pm-surya-ghar-monitor.<runner-name>"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOGDIR="$HOME/Library/Logs/$LABEL"
mkdir -p "$HOME/Library/LaunchAgents" "$LOGDIR"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$RUNNER_DIR/bin/runsvc.sh</string></array>
  <key>WorkingDirectory</key><string>$RUNNER_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOGDIR/stdout.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/stderr.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>ProcessType</key><string>Interactive</string>
  <key>SessionCreate</key><true/>
</dict>
</plist>
EOF

plutil -lint "$PLIST"
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL"
```

`KeepAlive` restarts the listener if it dies; `RunAtLoad` starts it at login.
The explicit `PATH` matters: a launchd service does **not** inherit your shell
environment, and without `/opt/homebrew/bin` the workflow would find macOS's
system Python 3.9 instead of 3.12.

Check it with:

```bash
launchctl list | grep actions.runner
tail -f "$HOME/Library/Logs/$LABEL/stdout.log"
```

Everything else — secrets, state branch, logs, the Actions UI — behaves
exactly as it would on a cloud runner.

### B2. Straight from launchd, no GitHub Actions

Simpler, but you lose the Actions run history and the step summaries.
`scripts/run_monitor.sh` reads its credentials from the macOS keychain, so
nothing secret touches disk. Store them once:

```bash
security add-generic-password -a "$USER" -s pmsg_telegram_bot_token    -w
security add-generic-password -a "$USER" -s pmsg_telegram_chat_id      -w
security add-generic-password -a "$USER" -s pmsg_whatsapp_access_token -w
security add-generic-password -a "$USER" -s pmsg_whatsapp_phone_id     -w
security add-generic-password -a "$USER" -s pmsg_whatsapp_recipient    -w
```

Each prompts for the value. Add `-U` to the same command to replace one later.
The script reuses the existing `github_pat` item for state access.

Then install the schedule:

```bash
./scripts/install-launchd.sh
```

To check on it:

```bash
launchctl list | grep pmsuryaghar
tail -f ~/Library/Logs/pm-surya-ghar-monitor.log
```

To remove it:

```bash
launchctl bootout "gui/$(id -u)/com.pmsuryaghar.monitor"
rm ~/Library/LaunchAgents/com.pmsuryaghar.monitor.plist
```

Note that launchd will not wake a sleeping Mac for this. Checks resume when
the machine does.

---

## Security: self-hosted runners and repository visibility

GitHub's own guidance is to use self-hosted runners **only with private
repositories**. The risk is that anyone can fork a public repository, open a
pull request containing arbitrary code, and have your machine execute it.

Two things protect this setup:

1. **`monitor.yml` never triggers on `pull_request`.** It only runs on
   `schedule` and `workflow_dispatch`, neither of which a fork can trigger.
   `tests.yml` is the only workflow that responds to pull requests, and it
   runs on GitHub-hosted runners. **Do not add `pull_request` to a workflow
   that targets `self-hosted`.**
2. Under **Settings → Actions → General → Fork pull request workflows**, set
   *Require approval for all external contributors*.

That said, the original reason for making this repository public was free
GitHub-hosted Actions minutes, and self-hosted runner minutes are **free and
unlimited on private repositories too**. Since the monitor no longer uses
GitHub-hosted runners at all, going private costs nothing and removes the
fork-execution risk entirely:

```bash
gh repo edit debnathsk/pm-surya-ghar-monitor --visibility private --accept-visibility-change-consequences
```

`tests.yml` would still use GitHub-hosted minutes, at roughly 30 seconds per
push against the 2,000 free minutes a month. Not a constraint.

---

## Verifying it works

1. **Settings → Actions → Runners** shows your runner as **Idle**.
2. **Actions → PM Surya Ghar availability monitor → Run workflow**, with
   **check_only** ticked. The summary should show:

   ```json
   {
     "status": "CLOSED",
     "confidence": 1.0,
     "evidence": {
       "closure_signals": ["home_marquee", "consumer_marquee", "announcements"],
       "missing_markers": [],
       "registration_form_complete": true
     }
   }
   ```

   Three closure signals and no missing markers means the runner sees the
   portal properly.
3. Run it again with **check_only** unticked. A Telegram message should
   arrive, and `monitor-state` should show a fresh commit.
4. Wait 10 minutes and confirm a scheduled run appears on its own.

If step 2 reports `UNKNOWN` with a 403, the runner is not in India.
Run the **Portal diagnostics** workflow to see the exact response.
