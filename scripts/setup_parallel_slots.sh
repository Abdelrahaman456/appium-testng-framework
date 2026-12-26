#!/usr/bin/env bash
# ==============================================================================
# One-time DevOps helper to add a 2nd (or 3rd) parallel Android Emulator +
# Appium server slot on vm-cmn-appium-01 for horizontal GitHub Actions UAT runs.
#
# Usage (on vm-cmn-appium-01 as root / sudo):
#   sudo bash scripts/setup_parallel_slots.sh --slot 2
#   sudo bash scripts/setup_parallel_slots.sh --slot 3
# ==============================================================================
set -euo pipefail

SLOT=2
BASE_AVD="${BASE_AVD:-pixel_api34}"
AVD_USER="${AVD_USER:-${SUDO_USER:-$(whoami)}}"
AVD_HOME=$(eval echo "~${AVD_USER}")
ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-/opt/android-sdk}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --slot) SLOT="$2"; shift 2 ;;
    --base-avd) BASE_AVD="$2"; shift 2 ;;
    --user) AVD_USER="$2"; AVD_HOME=$(eval echo "~${AVD_USER}"); shift 2 ;;
    *) echo "Unknown arg: $1"; exit 1 ;;
  esac
done

if ! [[ "$SLOT" =~ ^[2-4]$ ]]; then
  echo "ERROR: --slot must be 2, 3, or 4 (Slot 1 is the existing default emulator-5554 / port 4723)."
  exit 1
fi

EMU_PORT=$((5554 + (SLOT - 1) * 2))
APPIUM_PORT=$((4723 + (SLOT - 1) * 2))
NEW_AVD="${BASE_AVD}_slot${SLOT}"
APPIUM_LOG="/var/log/appium/appium-slot${SLOT}.log"

echo "=== Preflight Hardware Check ==="
CPUS=$(nproc)
MEM_GB=$(free -g | awk '/^Mem:/ {print $2}')
echo "Detected: ${CPUS} vCPU, ${MEM_GB} GB RAM"
REQ_CPUS=$((SLOT * 3))
REQ_RAM=$((SLOT * 6))
if [ "$CPUS" -lt "$REQ_CPUS" ] || [ "$MEM_GB" -lt "$REQ_RAM" ]; then
  echo "WARNING: Recommended minimum for ${SLOT} parallel emulators is ${REQ_CPUS} vCPU and ${REQ_RAM} GB RAM."
  echo "         Current VM has ${CPUS} vCPU / ${MEM_GB} GB RAM. Continue only if testing or after resizing VM."
fi

echo "=== 1. Cloning AVD ${BASE_AVD} -> ${NEW_AVD} (port ${EMU_PORT}) ==="
AVD_DIR="${AVD_HOME}/.android/avd"
if [ ! -d "${AVD_DIR}/${BASE_AVD}.avd" ]; then
  echo "ERROR: Base AVD directory not found at ${AVD_DIR}/${BASE_AVD}.avd"
  exit 1
fi

if [ ! -d "${AVD_DIR}/${NEW_AVD}.avd" ]; then
  cp -a "${AVD_DIR}/${BASE_AVD}.avd" "${AVD_DIR}/${NEW_AVD}.avd"
  rm -f "${AVD_DIR}/${NEW_AVD}.avd"/*.lock "${AVD_DIR}/${NEW_AVD}.avd"/hardware-qemu.ini.lock
  sed "s/${BASE_AVD}/${NEW_AVD}/g" "${AVD_DIR}/${BASE_AVD}.ini" > "${AVD_DIR}/${NEW_AVD}.ini"
  sed -i "s/${BASE_AVD}/${NEW_AVD}/g" "${AVD_DIR}/${NEW_AVD}.avd/config.ini" || true
  chown -R "${AVD_USER}:${AVD_USER}" "${AVD_DIR}/${NEW_AVD}.avd" "${AVD_DIR}/${NEW_AVD}.ini"
  echo "Cloned AVD ${NEW_AVD} cleanly."
else
  echo "AVD ${NEW_AVD} already exists; skipping clone."
fi

echo "=== 2. Creating systemd service: android-emulator-slot${SLOT}.service ==="
cat > "/etc/systemd/system/android-emulator-slot${SLOT}.service" <<EOF
[Unit]
Description=Android Emulator Slot ${SLOT} (${NEW_AVD} on port ${EMU_PORT})
After=network.target

[Service]
Type=simple
User=${AVD_USER}
Environment=ANDROID_SDK_ROOT=${ANDROID_SDK_ROOT}
Environment=ANDROID_HOME=${ANDROID_SDK_ROOT}
ExecStart=${ANDROID_SDK_ROOT}/emulator/emulator -avd ${NEW_AVD} -port ${EMU_PORT} -no-window -no-audio -gpu swiftshader_indirect -no-boot-anim -no-snapshot-save
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

echo "=== 3. Creating systemd service: appium-slot${SLOT}.service (port ${APPIUM_PORT}) ==="
mkdir -p /var/log/appium
touch "${APPIUM_LOG}"
chown "${AVD_USER}:${AVD_USER}" "${APPIUM_LOG}"

APPIUM_BIN=$(command -v appium || echo "/usr/local/bin/appium")
cat > "/etc/systemd/system/appium-slot${SLOT}.service" <<EOF
[Unit]
Description=Appium Server Slot ${SLOT} (port ${APPIUM_PORT})
After=network.target android-emulator-slot${SLOT}.service

[Service]
Type=simple
User=${AVD_USER}
Environment=ANDROID_SDK_ROOT=${ANDROID_SDK_ROOT}
Environment=ANDROID_HOME=${ANDROID_SDK_ROOT}
ExecStart=${APPIUM_BIN} --address 127.0.0.1 --port ${APPIUM_PORT} --log ${APPIUM_LOG} --log-timestamp
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now "android-emulator-slot${SLOT}.service"
systemctl enable --now "appium-slot${SLOT}.service"

echo ""
echo "=============================================================================="
echo "  Slot ${SLOT} Emulator (emulator-${EMU_PORT}) & Appium (:${APPIUM_PORT}) started!"
echo "=============================================================================="
echo ""
echo "FINAL STEP — Register GitHub Actions Runner #${SLOT} with label 'appium-vm':"
echo "  1. Create runner directory:  mkdir -p /opt/actions-runner-slot${SLOT} && cd /opt/actions-runner-slot${SLOT}"
echo "  2. Copy runner binary & configure with a fresh GitHub registration token:"
echo "       ./config.sh --url https://github.com/TreeDigitalInsurance/Mobile_Automation_Testing \\"
echo "         --token <RUNNER_TOKEN> --name vm-cmn-appium-01-slot${SLOT} --labels appium-vm --unattended"
echo "  3. Add slot isolation to /opt/actions-runner-slot${SLOT}/.env:"
echo "       ANDROID_SERIAL=emulator-${EMU_PORT}"
echo "       APPIUM_SERVER_URL=http://127.0.0.1:${APPIUM_PORT}"
echo "       APPIUM_LOG_FILE=${APPIUM_LOG}"
echo "  4. Install & start service:  sudo ./svc.sh install && sudo ./svc.sh start"
echo ""
echo "Once started, Daily Appium Mobile Tests will automatically run ${SLOT} modules in parallel!"
