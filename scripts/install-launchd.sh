#!/bin/bash
# Install a launchd agent that runs the monitor every 10 minutes on this Mac.
#
# This is Option B2 in docs/self-hosted-runner.md: no GitHub Actions, no
# runner registration. Credentials come from the macOS keychain; see
# scripts/run_monitor.sh for the items it expects.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.pmsuryaghar.monitor"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/pm-surya-ghar-monitor.log"
INTERVAL="${PMSG_INTERVAL_SECONDS:-600}"

if [ ! -x "$REPO_DIR/.venv/bin/python" ]; then
  echo "error: $REPO_DIR/.venv is missing." >&2
  echo "  python3.12 -m venv .venv" >&2
  echo "  .venv/bin/pip install -r requirements.txt" >&2
  echo "  .venv/bin/playwright install chromium" >&2
  exit 1
fi

chmod +x "$REPO_DIR/scripts/run_monitor.sh"
mkdir -p "$HOME/Library/LaunchAgents" "$(dirname "$LOG")"

cat > "$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>

  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$REPO_DIR/scripts/run_monitor.sh</string>
  </array>

  <key>StartInterval</key>
  <integer>$INTERVAL</integer>

  <!-- Check once as soon as the agent loads, rather than waiting a full
       interval, so a reboot does not leave a silent gap. -->
  <key>RunAtLoad</key>
  <true/>

  <key>StandardOutPath</key>
  <string>$LOG</string>
  <key>StandardErrorPath</key>
  <string>$LOG</string>

  <key>WorkingDirectory</key>
  <string>$REPO_DIR</string>

  <!-- No secrets here. run_monitor.sh reads them from the keychain. -->
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string>
    <key>PYTHONUNBUFFERED</key>
    <string>1</string>
  </dict>

  <key>ProcessType</key>
  <string>Background</string>
</dict>
</plist>
PLIST_EOF

# bootout is idempotent-ish: ignore "not loaded" on a first install.
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
launchctl enable "gui/$(id -u)/$LABEL"

echo "installed: $PLIST"
echo "interval:  every ${INTERVAL}s"
echo "log:       $LOG"
echo
echo "status:"
launchctl list | grep -E "PID|$LABEL" || launchctl list | grep "$LABEL" || true
echo
echo "Follow it with:  tail -f $LOG"
echo "Remove it with:  launchctl bootout gui/$(id -u)/$LABEL && rm $PLIST"
