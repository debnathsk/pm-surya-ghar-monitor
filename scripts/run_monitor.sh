#!/bin/bash
# Run one availability check from this machine.
#
# Credentials come from the macOS keychain, never from a file on disk, so
# nothing secret is ever written into the repository or a plist.
#
# Store them once (you will be prompted for each value):
#
#   security add-generic-password -a "$USER" -s pmsg_telegram_bot_token      -w
#   security add-generic-password -a "$USER" -s pmsg_telegram_chat_id        -w
#   security add-generic-password -a "$USER" -s pmsg_whatsapp_access_token   -w
#   security add-generic-password -a "$USER" -s pmsg_whatsapp_phone_id       -w
#   security add-generic-password -a "$USER" -s pmsg_whatsapp_recipient      -w
#
# To replace a value later, add -U to the same command.

set -uo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR" || exit 1

keychain() {
  security find-generic-password -s "$1" -w 2>/dev/null || true
}

export TELEGRAM_BOT_TOKEN="$(keychain pmsg_telegram_bot_token)"
export TELEGRAM_CHAT_ID="$(keychain pmsg_telegram_chat_id)"
export WHATSAPP_ACCESS_TOKEN="$(keychain pmsg_whatsapp_access_token)"
export WHATSAPP_PHONE_NUMBER_ID="$(keychain pmsg_whatsapp_phone_id)"
export WHATSAPP_RECIPIENT_NUMBER="$(keychain pmsg_whatsapp_recipient)"

# State lives on the monitor-state branch, exactly as it would in Actions, so
# the audit trail survives reboots and you can read it from any machine.
export GITHUB_STATE_TOKEN="$(keychain github_pat)"
if [ -z "${GITHUB_REPOSITORY:-}" ]; then
  origin="$(git config --get remote.origin.url 2>/dev/null)"
  GITHUB_REPOSITORY="$(printf '%s' "$origin" \
    | sed -E 's#^(https://github\.com/|git@github\.com:)##; s#\.git$##')"
  export GITHUB_REPOSITORY
fi

# No GitHub token available? Fall back to a local state file rather than
# failing the whole check.
BACKEND="github"
if [ -z "${GITHUB_STATE_TOKEN:-}" ] || [ -z "${GITHUB_REPOSITORY:-}" ]; then
  BACKEND="local"
fi

PYTHON="$REPO_DIR/.venv/bin/python"
if [ ! -x "$PYTHON" ]; then
  echo "virtualenv missing: run 'python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt'" >&2
  exit 1
fi

echo "--- $(date '+%Y-%m-%d %H:%M:%S %Z') | state backend: $BACKEND ---"
exec "$PYTHON" -m src.monitor --state-backend "$BACKEND"
