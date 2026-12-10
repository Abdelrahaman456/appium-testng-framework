#!/usr/bin/env python3
"""Unit tests for scripts/update_uat_app_tester.py (all ADB calls mocked)."""

from __future__ import annotations

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import update_uat_app_tester as uat


def _xml(nodes_xml: str) -> ET.Element:
    return ET.fromstring(f'<hierarchy rotation="0">{nodes_xml}</hierarchy>')


class TestUpdateUatAppTester(unittest.TestCase):
    def test_already_up_to_date_does_not_downgrade_to_older_release(self) -> None:
        # Topmost release (y=400) is Open; older release below it (y=900) has Download.
        xml_screen = _xml(
            '<node text="Tree UAT" bounds="[0,0][1080,2400]" package="dev.firebase.appdistribution">'
            '  <node text="1.2.6 (175)" bounds="[40,350][400,420]" package="dev.firebase.appdistribution"/>'
            '  <node text="Open" clickable="false" bounds="[700,360][1000,440]" package="dev.firebase.appdistribution"/>'
            '  <node text="1.2.5 (170)" bounds="[40,850][400,920]" package="dev.firebase.appdistribution"/>'
            '  <node text="Download" clickable="false" bounds="[700,860][1000,940]" package="dev.firebase.appdistribution"/>'
            "</node>"
        )
        self.assertTrue(uat.is_latest_release_already_installed(xml_screen))

        with tempfile.TemporaryDirectory() as td:
            status_path = str(Path(td) / "status.json")
            with mock.patch.object(uat, "is_package_installed", return_value=True), \
                 mock.patch.object(uat, "get_installed_version", return_value=("1.2.6", "175")), \
                 mock.patch.object(uat, "dump_ui_xml", return_value=xml_screen), \
                 mock.patch.object(uat, "adb", return_value="") as mock_adb, \
                 mock.patch.object(uat.time, "sleep"):
                rc = uat.main(["--timeout", "30", "--status-file", status_path])

            self.assertEqual(rc, 0)
            # Must NOT tap the older Download button at (850, 900)
            tap_calls = [c for c in mock_adb.call_args_list if "tap" in c.args]
            self.assertEqual(tap_calls, [])
            data = json.loads(Path(status_path).read_text(encoding="utf-8"))
            self.assertFalse(data["updated"])
            self.assertEqual(data["after_version"], "1.2.6")
            self.assertEqual(data["after_code"], "175")

    def test_new_release_downloads_and_installs_via_package_installer(self) -> None:
        apps_list_xml = _xml(
            '<node text="Apps" bounds="[0,0][1080,2400]" package="dev.firebase.appdistribution">'
            '  <node text="Tree DEV" bounds="[40,300][600,400]" package="dev.firebase.appdistribution"/>'
            '  <node text="Tree UAT" bounds="[40,500][600,600]" package="dev.firebase.appdistribution"/>'
            "</node>"
        )
        releases_new_xml = _xml(
            '<node text="Releases" bounds="[0,0][1080,2400]" package="dev.firebase.appdistribution">'
            '  <node text="1.2.6 (175)" bounds="[40,350][400,420]" package="dev.firebase.appdistribution"/>'
            '  <node text="Download" clickable="false" bounds="[700,360][1000,440]" package="dev.firebase.appdistribution"/>'
            '  <node text="1.2.5 (170)" bounds="[40,850][400,920]" package="dev.firebase.appdistribution"/>'
            '  <node text="Open" clickable="false" bounds="[700,860][1000,940]" package="dev.firebase.appdistribution"/>'
            "</node>"
        )
        pkg_installer_xml = _xml(
            '<node text="Do you want to update this app?" bounds="[0,0][1080,2400]" package="com.google.android.packageinstaller">'
            '  <node text="Update" clickable="false" bounds="[700,1200][980,1300]" package="com.google.android.packageinstaller"/>'
            "</node>"
        )
        pkg_done_xml = _xml(
            '<node text="App installed." bounds="[0,0][1080,2400]" package="com.google.android.packageinstaller">'
            '  <node text="Done" clickable="false" bounds="[100,1200][400,1300]" package="com.google.android.packageinstaller"/>'
            "</node>"
        )

        # Before: 1.2.5 (170); After installer completes: 1.2.6 (175)
        versions = [
            ("1.2.5", "170"),  # initial check
            ("1.2.6", "175"),  # after tapping Done
        ]

        with tempfile.TemporaryDirectory() as td:
            status_path = str(Path(td) / "status.json")
            with mock.patch.object(uat, "is_package_installed", return_value=True), \
                 mock.patch.object(uat, "get_installed_version", side_effect=versions), \
                 mock.patch.object(
                     uat,
                     "dump_ui_xml",
                     side_effect=[apps_list_xml, releases_new_xml, pkg_installer_xml, pkg_done_xml],
                 ), \
                 mock.patch.object(uat, "adb", return_value="") as mock_adb, \
                 mock.patch.object(uat.time, "sleep"):
                rc = uat.main(["--timeout", "60", "--status-file", status_path])

            self.assertEqual(rc, 0)
            taps = [c.args[3:] for c in mock_adb.call_args_list if len(c.args) >= 4 and c.args[2] == "input" and c.args[3] == "tap"]
            # 1: Tree UAT (320, 550), 2: Download (850, 400), 3: Update (840, 1250), 4: Done (250, 1250)
            self.assertEqual(
                taps,
                [
                    ("tap", "320", "550"),
                    ("tap", "850", "400"),
                    ("tap", "840", "1250"),
                    ("tap", "250", "1250"),
                ],
            )
            data = json.loads(Path(status_path).read_text(encoding="utf-8"))
            self.assertTrue(data["updated"])
            self.assertEqual(data["before_version"], "1.2.5")
            self.assertEqual(data["before_code"], "170")
            self.assertEqual(data["after_version"], "1.2.6")
            self.assertEqual(data["after_code"], "175")

    def test_sign_in_wall_returns_1_for_fallback(self) -> None:
        signin_xml = _xml(
            '<node text="Welcome to App Tester" bounds="[0,0][1080,2400]" package="dev.firebase.appdistribution">'
            '  <node text="Sign in with Google" bounds="[200,1100][880,1220]" package="dev.firebase.appdistribution"/>'
            "</node>"
        )
        with mock.patch.object(uat, "is_package_installed", return_value=True), \
             mock.patch.object(uat, "get_installed_version", return_value=("1.2.5", "170")), \
             mock.patch.object(uat, "dump_ui_xml", return_value=signin_xml), \
             mock.patch.object(uat, "adb", return_value=""), \
             mock.patch.object(uat.time, "sleep"):
            rc = uat.main(["--timeout", "30"])
        self.assertEqual(rc, 1)

    def test_app_tester_not_installed_returns_1_for_fallback(self) -> None:
        with mock.patch.object(uat, "is_package_installed", return_value=False):
            rc = uat.main(["--timeout", "30"])
        self.assertEqual(rc, 1)

    def test_ignores_email_containing_tree_in_account_picker(self) -> None:
        picker_xml = _xml(
            '<node text="Choose an account" bounds="[0,0][1080,2400]" package="com.google.android.gms">'
            '  <node text="aashraftree94@gmail.com" bounds="[100,1150][734,1252]" package="com.google.android.gms"/>'
            "</node>"
        )
        self.assertIsNone(uat.find_target_app_entry(picker_xml, "Tree", "sa.com.tree.digital.insurance.uat"))


if __name__ == "__main__":
    unittest.main()
