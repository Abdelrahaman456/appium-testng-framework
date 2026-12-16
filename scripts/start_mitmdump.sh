#!/usr/bin/env bash
# One-time user-local mitmproxy bootstrap + CA cert push + mitmdump background launcher.
# Zero sudo required; never fails the CI build if mitmproxy cannot be installed.
set -u

mkdir -p target/network-report

MITM_VENV="$HOME/.mitmproxy-venv"
MITMDUMP_BIN="$(command -v mitmdump 2>/dev/null || true)"
if [ -z "$MITMDUMP_BIN" ] && [ -x "$MITM_VENV/bin/mitmdump" ]; then
  MITMDUMP_BIN="$MITM_VENV/bin/mitmdump"
fi
if [ -z "$MITMDUMP_BIN" ] && [ -x "$HOME/.local/bin/mitmdump" ]; then
  MITMDUMP_BIN="$HOME/.local/bin/mitmdump"
fi

if [ -z "$MITMDUMP_BIN" ]; then
  echo "[NETWORK] mitmdump not found; installing mitmproxy into $MITM_VENV (one-time bootstrap)..."
  python3 -m venv "$MITM_VENV" 2>/dev/null || true
  if [ -x "$MITM_VENV/bin/pip" ]; then
    "$MITM_VENV/bin/pip" install --quiet --upgrade pip 2>/dev/null || true
    "$MITM_VENV/bin/pip" install --quiet mitmproxy || true
    [ -x "$MITM_VENV/bin/mitmdump" ] && MITMDUMP_BIN="$MITM_VENV/bin/mitmdump"
  fi
fi

if [ -z "$MITMDUMP_BIN" ]; then
  echo "[NETWORK] Trying pip --user fallback for mitmproxy..."
  python3 -m pip install --user --quiet mitmproxy 2>/dev/null || true
  [ -x "$HOME/.local/bin/mitmdump" ] && MITMDUMP_BIN="$HOME/.local/bin/mitmdump"
fi

if [ -z "$MITMDUMP_BIN" ] || [ ! -x "$MITMDUMP_BIN" ]; then
  echo "[NETWORK] mitmdump unavailable on this VM; skipping Backend API network capture."
  exit 0
fi

echo "[NETWORK] Using mitmdump: $MITMDUMP_BIN ($("$MITMDUMP_BIN" --version 2>/dev/null | head -1 || true))"

# Ensure ~/.mitmproxy/mitmproxy-ca-cert.cer exists and push it to the emulator's Download folder
CERT_FILE="$HOME/.mitmproxy/mitmproxy-ca-cert.cer"
if [ ! -f "$CERT_FILE" ]; then
  echo "[NETWORK] Generating mitmproxy CA certificate..."
  timeout 4 "$MITMDUMP_BIN" -q -p 18080 >/dev/null 2>&1 || true
fi

DEV="$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}' | head -1 || true)"
if [ -f "$CERT_FILE" ] && [ -n "$DEV" ]; then
  if ! adb -s "$DEV" shell ls /sdcard/Download/mitmproxy-ca-cert.crt >/dev/null 2>&1; then
    echo "[NETWORK] Pushing mitmproxy CA cert to $DEV:/sdcard/Download/mitmproxy-ca-cert.crt ..."
    adb -s "$DEV" push "$CERT_FILE" /sdcard/Download/mitmproxy-ca-cert.crt >/dev/null 2>&1 || true
  else
    echo "[NETWORK] mitmproxy CA cert already staged on $DEV:/sdcard/Download/mitmproxy-ca-cert.crt."
  fi
fi

# Stop any stale mitmdump listener on port 8080 before starting fresh
pkill -f "mitmdump.*8080" 2>/dev/null || true
sleep 1

echo "[NETWORK] Starting mitmdump on port 8080 with scripts/capture_network.py..."
nohup "$MITMDUMP_BIN" -q -p 8080 -s scripts/capture_network.py > .mitmdump.log 2>&1 &
MITM_PID=$!
echo "$MITM_PID" > .mitmdump.pid
sleep 1
if kill -0 "$MITM_PID" 2>/dev/null; then
  echo "[NETWORK] mitmdump started cleanly (PID=$MITM_PID)."
else
  echo "[NETWORK] Warning: mitmdump did not stay running; continuing without network capture."
  cat .mitmdump.log 2>/dev/null | tail -n 15 || true
  rm -f .mitmdump.pid
fi
exit 0
