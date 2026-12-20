#!/usr/bin/env bash
# Watches for Antigravity launching and automatically opens Jarvis Brain once per launch.
set -euo pipefail

NATIVE_APP="$HOME/.gemini/config/skills/jarvis-brain/native/Jarvis Brain.app"
APP_SCRIPT="$HOME/.gemini/config/skills/jarvis-brain/scripts/jarvis_brain_app.py"
WAS_RUNNING=0

while true; do
  if pgrep -fi "Antigravity" >/dev/null 2>&1; then
    if [ "$WAS_RUNNING" -eq 0 ]; then
      if [ -d "$NATIVE_APP" ]; then
        open "$NATIVE_APP" >/dev/null 2>&1 &
      else
        python3 "$APP_SCRIPT" --open >/dev/null 2>&1 &
      fi
      WAS_RUNNING=1
    fi
  else
    WAS_RUNNING=0
  fi
  sleep 4
done
