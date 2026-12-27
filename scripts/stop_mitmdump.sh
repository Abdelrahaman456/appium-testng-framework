#!/usr/bin/env bash
# Stops PCAPdroid VPN capture (restoring normal emulator internet) + mitmdump,
# then builds target/network-report/network_tab.html and network_summary.json.
set -u

DEV="${ANDROID_SERIAL:-$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device" {print $1}' | head -1 || true)}"
if [ -n "$DEV" ] && adb -s "$DEV" shell pm path com.emanuelef.remote_capture 2>/dev/null | grep -q "package:"; then
  echo "[NETWORK] Stopping PCAPdroid capture on $DEV..."
  adb -s "$DEV" shell am start -e action stop -n com.emanuelef.remote_capture/.activities.CaptureCtrl >/dev/null 2>&1 || true
  for _attempt in 1 2; do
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
    if pkg == 'com.emanuelef.remote_capture' and txt in ('ALLOW', 'OK'):
        m = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', n.attrib.get('bounds', ''))
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            print((x1+x2)//2, (y1+y2)//2)
            break
" 2>/dev/null || true)"
    [ -z "$COORDS" ] && break
    echo "[NETWORK] Auto-tapping PCAPdroid stop consent button at ($COORDS)..."
    adb -s "$DEV" shell input tap $COORDS >/dev/null 2>&1 || true
  done
fi

if [ -f .mitmdump.pid ]; then
  MITM_PID="$(cat .mitmdump.pid 2>/dev/null || true)"
  if [ -n "$MITM_PID" ] && kill -0 "$MITM_PID" 2>/dev/null; then
    echo "[NETWORK] Stopping mitmdump (PID=$MITM_PID)..."
    kill "$MITM_PID" 2>/dev/null || true
    sleep 1
    kill -9 "$MITM_PID" 2>/dev/null || true
  fi
  rm -f .mitmdump.pid
fi

mkdir -p target/network-report
if [ -f scripts/build_network_report.py ]; then
  python3 scripts/build_network_report.py || echo "[NETWORK] Warning: build_network_report.py exited non-zero; continuing."
else
  echo "[NETWORK] scripts/build_network_report.py not found; skipping report generation."
fi
exit 0
