#!/usr/bin/env bash
# One-time user-local mitmproxy standalone binary bootstrap + CA cert push + mitmdump launcher.
# Zero sudo, zero pip/venv required; never fails the CI build if download is unavailable.
set -u

mkdir -p target/network-report

MITM_BIN_DIR="$HOME/.local/bin"
MITM_VERSION="${MITMPROXY_VERSION:-11.0.2}"

MITMDUMP_BIN="$(command -v mitmdump 2>/dev/null || true)"
if [ -z "$MITMDUMP_BIN" ] && [ -x "$MITM_BIN_DIR/mitmdump" ]; then
  MITMDUMP_BIN="$MITM_BIN_DIR/mitmdump"
fi

if [ -z "$MITMDUMP_BIN" ]; then
  ARCH="$(uname -m 2>/dev/null || echo x86_64)"
  if [ "$ARCH" = "x86_64" ] || [ "$ARCH" = "aarch64" ]; then
    TAR_URL="https://downloads.mitmproxy.org/${MITM_VERSION}/mitmproxy-${MITM_VERSION}-linux-${ARCH}.tar.gz"
    TMP_TAR="/tmp/mitmproxy-${MITM_VERSION}-linux-${ARCH}.tar.gz"
    echo "[NETWORK] Downloading standalone mitmproxy ${MITM_VERSION} (${ARCH}) to ${MITM_BIN_DIR}..."
    mkdir -p "$MITM_BIN_DIR"
    if curl -fsSL --max-time 60 "$TAR_URL" -o "$TMP_TAR"; then
      tar -xzf "$TMP_TAR" -C "$MITM_BIN_DIR" 2>/dev/null || true
      rm -f "$TMP_TAR"
      chmod +x "$MITM_BIN_DIR/mitmdump" "$MITM_BIN_DIR/mitmweb" "$MITM_BIN_DIR/mitmproxy" 2>/dev/null || true
      [ -x "$MITM_BIN_DIR/mitmdump" ] && MITMDUMP_BIN="$MITM_BIN_DIR/mitmdump"
    else
      rm -f "$TMP_TAR"
    fi
  fi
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

DEV="${ANDROID_SERIAL:-$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}' | head -1 || true)}"
if [ -f "$CERT_FILE" ] && [ -n "$DEV" ]; then
  if ! adb -s "$DEV" shell ls /sdcard/Download/mitmproxy-ca-cert.crt >/dev/null 2>&1; then
    echo "[NETWORK] Pushing mitmproxy CA cert to $DEV:/sdcard/Download/mitmproxy-ca-cert.crt ..."
    adb -s "$DEV" push "$CERT_FILE" /sdcard/Download/mitmproxy-ca-cert.crt >/dev/null 2>&1 || true
  else
    echo "[NETWORK] mitmproxy CA cert already staged on $DEV:/sdcard/Download/mitmproxy-ca-cert.crt."
  fi
fi

MITM_PORT="${MITM_PORT:-8080}"
# Stop any stale mitmdump listener on this slot's port before starting fresh
pkill -f "mitmdump.*${MITM_PORT}" 2>/dev/null || true
sleep 1

echo "[NETWORK] Starting mitmdump (SOCKS5 on port ${MITM_PORT}) with scripts/capture_network.py..."
nohup "$MITMDUMP_BIN" --mode "socks5@${MITM_PORT}" -q -s scripts/capture_network.py > .mitmdump.log 2>&1 &
MITM_PID=$!
echo "$MITM_PID" > .mitmdump.pid
sleep 1
if kill -0 "$MITM_PID" 2>/dev/null; then
  echo "[NETWORK] mitmdump started cleanly (PID=$MITM_PID)."
  # Auto-start PCAPdroid VPN capture ONLY when explicitly opted-in (ENABLE_PCAPDROID=true).
  # Flutter's Dart/BoringSSL engine rejects user-installed CA certs in standard release/UAT builds,
  # which breaks HTTPS API calls if traffic is MITM-intercepted without a user-CA-trusting build.
  TARGET_PKG="${1:-sa.com.tree.digital.insurance.uat}"
  if [ "${ENABLE_PCAPDROID:-false}" = "true" ] && [ -n "$DEV" ] && adb -s "$DEV" shell pm path com.emanuelef.remote_capture 2>/dev/null | grep -q "package:"; then
    echo "[NETWORK] Starting PCAPdroid SOCKS5 capture for $TARGET_PKG -> 10.0.2.2:8080..."
    adb -s "$DEV" shell am start \
      -e action start \
      -e app_filter "$TARGET_PKG" \
      -e dump_mode none \
      --ez socks5_enabled true \
      -e socks5_proxy_ip_address 10.0.2.2 \
      -e socks5_proxy_port 8080 \
      -n com.emanuelef.remote_capture/.activities.CaptureCtrl >/dev/null 2>&1 || true
    # Auto-tap PCAPdroid "ALLOW" / Android VPN "OK" dialog dynamically via UIAutomator XML
    for _attempt in 1 2 3; do
      sleep 1
      COORDS="$(adb -s "$DEV" exec-out uiautomator dump /dev/tty 2>/dev/null | python3 -c "
import re, sys, xml.etree.ElementTree as ET
raw = sys.stdin.read()
start = raw.find('<?xml')
end = raw.rfind('</hierarchy>')
if start < 0 or end < 0: sys.exit(0)
root = ET.fromstring(raw[start:end+12])
for n in root.iter('node'):
    pkg = (n.attrib.get('package') or '').lower()
    txt = (n.attrib.get('text') or '').strip().upper()
    if pkg in ('com.emanuelef.remote_capture', 'com.android.vpndialogs') and txt in ('ALLOW', 'OK'):
        m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.attrib.get('bounds', ''))
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            print((x1+x2)//2, (y1+y2)//2)
            break
" 2>/dev/null || true)"
      [ -z "$COORDS" ] && break
      echo "[NETWORK] Auto-tapping PCAPdroid consent button at ($COORDS)..."
      adb -s "$DEV" shell input tap $COORDS >/dev/null 2>&1 || true
    done
    if adb -s "$DEV" shell ip addr show tun0 >/dev/null 2>&1; then
      echo "[NETWORK] PCAPdroid VPN (tun0) is UP and capturing $TARGET_PKG -> 10.0.2.2:8080."
    else
      echo "[NETWORK] Warning: PCAPdroid VPN (tun0) did not come up; continuing without capture."
    fi
  fi
else
  echo "[NETWORK] Warning: mitmdump did not stay running; continuing without network capture."
  cat .mitmdump.log 2>/dev/null | tail -n 15 || true
  rm -f .mitmdump.pid
fi
exit 0
