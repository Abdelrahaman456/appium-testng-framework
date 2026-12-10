#!/usr/bin/env python3
"""
Checks Firebase App Tester (dev.firebase.appdistribution) on the connected
Android emulator for a newer UAT build of Tree (sa.com.tree.digital.insurance.uat),
downloads and installs it if available, and reports the installed version/build.

Zero hardcoded coordinates: parses live UIAutomator XML bounds dynamically.
Important safety invariant: compares the vertical position (y1) of the topmost
"Open"/"Installed" CTA against the topmost "Download"/"Update" CTA so it NEVER
taps "Download" on an older release below an already-installed latest build.

Exit codes:
  0 -> App is installed and up to date via Firebase App Tester
  1 -> App Tester not installed, sign-in required, or update could not complete
       (caller may fall back to the uat-apk GitHub Release)
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable, List, Optional, Tuple


BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

PACKAGE_INSTALLER_PKGS = (
    "com.google.android.packageinstaller",
    "com.android.packageinstaller",
)


def adb(device: str, *args: str, timeout: int = 30) -> str:
    cmd = ["adb", "-s", device, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return (res.stdout or "") + (res.stderr or "")


def is_package_installed(device: str, pkg: str) -> bool:
    out = adb(device, "shell", "pm", "path", pkg)
    return "package:" in out


def get_installed_version(device: str, pkg: str) -> Tuple[str, str]:
    out = adb(device, "shell", "dumpsys", "package", pkg)
    ver = ""
    code = ""
    m_ver = re.search(r"versionName=([^\s\r\n]+)", out)
    m_code = re.search(r"versionCode=(\d+)", out)
    if m_ver:
        ver = m_ver.group(1)
    if m_code:
        code = m_code.group(1)
    return ver, code


def dump_ui_xml(device: str) -> Optional[ET.Element]:
    adb(device, "shell", "uiautomator", "dump", "/sdcard/app_tester_ui.xml", timeout=20)
    xml_text = adb(device, "shell", "cat", "/sdcard/app_tester_ui.xml", timeout=15)
    start = xml_text.find("<?xml")
    if start == -1:
        start = xml_text.find("<hierarchy")
    if start == -1:
        return None
    try:
        return ET.fromstring(xml_text[start:])
    except ET.ParseError:
        return None


def _parse_bounds(bounds_str: str) -> Optional[Tuple[int, int, int, int]]:
    m = BOUNDS_RE.match(bounds_str or "")
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    if x2 > x1 and y2 > y1:
        return (x1, y1, x2, y2)
    return None


def find_matching_nodes(
    root: ET.Element,
    labels: Iterable[str],
    *,
    package_filter: Optional[Tuple[str, ...]] = None,
    substring: bool = False,
) -> List[Tuple[int, int, int, str, str]]:
    """
    Returns list of (cx, cy, y1, matched_label, pkg) sorted top-to-bottom (smallest y1 first).
    Matches either `text` or `content-desc`, regardless of `clickable` attribute
    (handles Compose / Material nested TextViews).
    """
    want = [lbl.lower() for lbl in labels]
    want_set = set(want)
    matches: List[Tuple[int, int, int, str, str]] = []

    for node in root.iter("node"):
        pkg = (node.attrib.get("package") or "").strip()
        if package_filter and pkg not in package_filter:
            continue
        text = (node.attrib.get("text") or "").strip()
        desc = (node.attrib.get("content-desc") or "").strip()
        for candidate in (text, desc):
            if not candidate:
                continue
            cand_low = candidate.lower()
            matched = any(w in cand_low for w in want) if substring else (cand_low in want_set)
            if matched:
                b = _parse_bounds(node.attrib.get("bounds", ""))
                if b:
                    x1, y1, x2, y2 = b
                    matches.append(((x1 + x2) // 2, (y1 + y2) // 2, y1, candidate, pkg))
                    break

    matches.sort(key=lambda item: item[2])
    return matches


def find_topmost_node(
    root: ET.Element,
    labels: Iterable[str],
    *,
    package_filter: Optional[Tuple[str, ...]] = None,
    substring: bool = False,
) -> Optional[Tuple[int, int, int, str, str]]:
    nodes = find_matching_nodes(root, labels, package_filter=package_filter, substring=substring)
    return nodes[0] if nodes else None


def find_target_app_entry(
    root: ET.Element,
    app_label: str,
    target_package: str,
) -> Optional[Tuple[int, int, int, str, str]]:
    """
    On the Firebase App Tester home list, pick the entry for the Tree UAT app.
    Prefers nodes matching target_package or both app_label + 'uat', then falls
    back to app_label alone.
    """
    pkg_match = find_topmost_node(root, (target_package,), substring=True)
    if pkg_match:
        return pkg_match

    candidates = [
        item
        for item in find_matching_nodes(root, (app_label,), substring=True)
        if "@" not in item[3]
    ]
    if not candidates:
        return None

    for item in candidates:
        if "uat" in item[3].lower():
            return item
    return candidates[0]


def summarize_visible_texts(root: ET.Element, limit: int = 14) -> str:
    seen: List[str] = []
    for node in root.iter("node"):
        t = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
        if t and t not in seen:
            seen.append(t)
            if len(seen) >= limit:
                break
    return " | ".join(seen)


def is_latest_release_already_installed(root: ET.Element) -> bool:
    """
    True when the topmost release action button is 'Open' / 'Installed' (above
    any 'Download' / 'Update' button that belongs to older releases below it).
    """
    top_open = find_topmost_node(root, ("Open", "Installed"))
    if not top_open:
        return False
    top_download = find_topmost_node(root, ("Download", "Update"))
    if not top_download:
        return True
    return top_open[2] < top_download[2]


def write_status_file(
    status_file: Optional[str],
    *,
    updated: bool,
    before_ver: str,
    before_code: str,
    after_ver: str,
    after_code: str,
    source: str,
) -> None:
    if not status_file:
        return
    payload = {
        "updated": updated,
        "before_version": before_ver,
        "before_code": before_code,
        "after_version": after_ver,
        "after_code": after_code,
        "source": source,
    }
    Path(status_file).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check and install latest UAT build from Firebase App Tester."
    )
    parser.add_argument("--device", default="emulator-5554")
    parser.add_argument("--package", default="sa.com.tree.digital.insurance.uat")
    parser.add_argument("--app-tester-pkg", default="dev.firebase.appdistribution")
    parser.add_argument("--app-label", default="Tree")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--status-file", default="")
    args = parser.parse_args(argv)

    if not is_package_installed(args.device, args.app_tester_pkg):
        print(
            f"[APP_TESTER] Firebase App Tester ({args.app_tester_pkg}) is not installed on {args.device}. "
            "Install it and sign in once on qa-emulator.tree.com.sa; falling back to uat-apk release."
        )
        return 1

    before_ver, before_code = get_installed_version(args.device, args.package)
    print(
        f"[APP_TESTER] Current {args.package}: "
        f"version={before_ver or 'not-installed'} code={before_code or 'none'}"
    )

    # Pre-grant install-unknown-apps and notification permissions to App Tester so Android 14
    # doesn't detour into Settings during APK installation.
    adb(args.device, "shell", "appops", "set", args.app_tester_pkg, "REQUEST_INSTALL_PACKAGES", "allow")
    adb(args.device, "shell", "pm", "grant", args.app_tester_pkg, "android.permission.POST_NOTIFICATIONS")

    # Start App Tester fresh so it loads the latest release list from Firebase
    adb(args.device, "shell", "am", "force-stop", args.app_tester_pkg)
    time.sleep(1)
    adb(
        args.device,
        "shell",
        "monkey",
        "-p",
        args.app_tester_pkg,
        "-c",
        "android.intent.category.LAUNCHER",
        "1",
    )
    time.sleep(5)

    deadline = time.time() + args.timeout
    triggered_download = False
    tapped_install = False
    selected_app = False
    logged_screen = False
    pull_refreshed = False

    while time.time() < deadline:
        root = dump_ui_xml(args.device)
        if root is None:
            time.sleep(3)
            continue

        # 1. Handle Android Package Installer dialogs (Install / Update / Install anyway / Done)
        pkg_done = find_topmost_node(root, ("Done",), package_filter=PACKAGE_INSTALLER_PKGS)
        if pkg_done:
            dx, dy, _, dlabel, _ = pkg_done
            print(f"[APP_TESTER] Package installer finished; tapping '{dlabel}' at ({dx}, {dy})...")
            adb(args.device, "shell", "input", "tap", str(dx), str(dy))
            time.sleep(3)
            after_ver, after_code = get_installed_version(args.device, args.package)
            if after_ver:
                updated = (after_code != before_code) or (after_ver != before_ver)
                print(
                    f"[APP_TESTER] {'Updated' if updated else 'Installed'}: "
                    f"{before_ver or 'none'} ({before_code or 'none'}) -> {after_ver} ({after_code})"
                )
                write_status_file(
                    args.status_file or None,
                    updated=updated,
                    before_ver=before_ver,
                    before_code=before_code,
                    after_ver=after_ver,
                    after_code=after_code,
                    source="firebase-app-tester",
                )
                return 0
            continue

        pkg_install = find_topmost_node(
            root,
            ("Install", "Update", "Install anyway", "Continue"),
            package_filter=PACKAGE_INSTALLER_PKGS,
        )
        if pkg_install:
            ix, iy, _, ilabel, _ = pkg_install
            print(f"[APP_TESTER] Package installer dialog: tapping '{ilabel}' at ({ix}, {iy})...")
            adb(args.device, "shell", "input", "tap", str(ix), str(iy))
            tapped_install = True
            time.sleep(5)
            continue

        # Handle "Allow from this source" Settings screen if Android still prompts for it
        allow_source = find_topmost_node(
            root,
            ("Allow from this source",),
            package_filter=("com.android.settings",),
            substring=True,
        )
        if allow_source:
            sx, sy, _, slabel, _ = allow_source
            print(f"[APP_TESTER] Enabling '{slabel}' at ({sx}, {sy})...")
            adb(args.device, "shell", "input", "tap", str(sx), str(sy))
            time.sleep(2)
            adb(args.device, "shell", "input", "keyevent", "4")
            time.sleep(2)
            continue

        # 2. Detect sign-in wall
        sign_in = find_topmost_node(
            root,
            ("Sign in", "Sign in with Google", "Sign in to App Tester"),
            substring=True,
        )
        has_release_ui = bool(
            find_topmost_node(root, ("Download", "Update", "Open", "Installed"))
        )
        if sign_in and not has_release_ui and not triggered_download:
            print(
                "[APP_TESTER] Firebase App Tester requires sign-in on this emulator; "
                "sign in once on qa-emulator.tree.com.sa. Falling back to uat-apk release."
            )
            return 1

        # 3. Dismiss generic first-run / notification / permission / screen-lock prompts
        dismiss = find_topmost_node(
            root,
            (
                "Continue without face or fingerprint",
                "Allow",
                "While using the app",
                "Got it",
                "Not now",
                "No thanks",
                "Accept",
            ),
        )
        if dismiss and not has_release_ui and not triggered_download:
            dx, dy, _, dlabel, _ = dismiss
            print(f"[APP_TESTER] Dismissing prompt '{dlabel}' at ({dx}, {dy})...")
            adb(args.device, "shell", "input", "tap", str(dx), str(dy))
            time.sleep(3)
            continue

        # 4. If we already triggered download/install, check if the versionCode updated
        if triggered_download or tapped_install:
            after_ver, after_code = get_installed_version(args.device, args.package)
            if after_ver and ((after_code and after_code != before_code) or (not before_ver)):
                print(
                    f"[APP_TESTER] Updated: "
                    f"{before_ver or 'none'} ({before_code or 'none'}) -> {after_ver} ({after_code})"
                )
                write_status_file(
                    args.status_file or None,
                    updated=True,
                    before_ver=before_ver,
                    before_code=before_code,
                    after_ver=after_ver,
                    after_code=after_code,
                    source="firebase-app-tester",
                )
                return 0

            # Still downloading or installing? Keep waiting.
            busy = find_topmost_node(
                root,
                ("Downloading", "Installing", "Cancel", "Pending"),
                substring=True,
            )
            if busy:
                time.sleep(5)
                continue

        # 5. On the release list: check if the TOPMOST (latest) release is already installed
        if is_latest_release_already_installed(root):
            after_ver, after_code = get_installed_version(args.device, args.package)
            if after_ver:
                updated = (after_code != before_code) or (after_ver != before_ver)
                label = "Updated" if updated else "Already up to date"
                print(f"[APP_TESTER] {label}: {args.package} version={after_ver} code={after_code}")
                write_status_file(
                    args.status_file or None,
                    updated=updated,
                    before_ver=before_ver,
                    before_code=before_code,
                    after_ver=after_ver,
                    after_code=after_code,
                    source="firebase-app-tester",
                )
                return 0

        # 6. Trigger Download / Update on the TOPMOST (latest) release
        top_download = find_topmost_node(root, ("Download", "Update"))
        if top_download and not triggered_download:
            x, y, _, label, _ = top_download
            print(f"[APP_TESTER] New UAT release available; tapping '{label}' at ({x}, {y})...")
            adb(args.device, "shell", "input", "tap", str(x), str(y))
            triggered_download = True
            time.sleep(5)
            continue

        # 7. If on the Apps list screen (no release CTAs yet), select the Tree UAT app
        if not has_release_ui and not selected_app:
            app_entry = find_target_app_entry(root, args.app_label, args.package)
            if app_entry:
                ax, ay, _, alabel, _ = app_entry
                print(f"[APP_TESTER] Selecting app '{alabel}' at ({ax}, {ay})...")
                adb(args.device, "shell", "input", "tap", str(ax), str(ay))
                selected_app = True
                time.sleep(4)
                continue

        # 8. Log visible UI once for diagnostics if neither app entry nor release CTA appeared
        if not logged_screen:
            print(f"[APP_TESTER] Visible App Tester UI texts: {summarize_visible_texts(root)}")
            logged_screen = True

        # Try one pull-to-refresh gesture using the live hierarchy bounds
        if not triggered_download and not pull_refreshed:
            pull_refreshed = True
            root_bounds = None
            for n in root.iter("node"):
                root_bounds = _parse_bounds(n.attrib.get("bounds", ""))
                if root_bounds:
                    break
            if root_bounds:
                rx1, ry1, rx2, ry2 = root_bounds
                mid_x = (rx1 + rx2) // 2
                start_y = ry1 + (ry2 - ry1) // 4
                end_y = ry1 + (3 * (ry2 - ry1)) // 4
                adb(
                    args.device,
                    "shell",
                    "input",
                    "swipe",
                    str(mid_x),
                    str(start_y),
                    str(mid_x),
                    str(end_y),
                    "300",
                )
            time.sleep(4)
            continue

        time.sleep(5)

    # Timeout fallback: if we installed a newer build despite missing the final dialog, still succeed
    after_ver, after_code = get_installed_version(args.device, args.package)
    if after_ver and ((after_code and after_code != before_code) or (not before_ver)):
        print(
            f"[APP_TESTER] Timed out waiting for final UI, but new build is installed: "
            f"version={after_ver} code={after_code}"
        )
        write_status_file(
            args.status_file or None,
            updated=True,
            before_ver=before_ver,
            before_code=before_code,
            after_ver=after_ver,
            after_code=after_code,
            source="firebase-app-tester",
        )
        return 0

    print("[APP_TESTER] Timed out without confirming latest release from Firebase App Tester; falling back.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
