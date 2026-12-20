#!/usr/bin/env python3
"""Unit tests for scripts/create_jira_bugs.py."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import create_jira_bugs as jb
from send_teams_report import BugTriage, ReportModel, UnifiedTestResult


def _sample_model(failures):
    return ReportModel(
        environment="UAT",
        channel_name="Mobile Automation",
        overall_status="FAILED",
        card_style="Attention",
        trigger_label="Daily Scheduled Run",
        branch="main",
        commit_short="9f11823",
        commit_message="test commit",
        actor="Abdelrahaman456",
        device_info="sdk_gphone64_x86_64 (Android 14, emulator-5554)",
        app_version="1.2.5",
        run_url="https://github.com/TreeDigitalInsurance/Mobile_Automation_Testing/actions/runs/45585043505",
        commit_url="https://github.com/TreeDigitalInsurance/Mobile_Automation_Testing/commit/9f11823",
        timestamp_ksa="2026-11-25 14:00 KSA (UTC+3)",
        timestamp_utc="2026-11-25 11:00 UTC",
        total=10,
        passed=8,
        failed=len(failures),
        skipped=0,
        flaky=0,
        pass_rate_pct=80.0,
        total_duration_ms=60000,
        suites=[],
        failures=failures,
        flaky_tests=[],
        warnings_list=[],
        config_errors=[],
        perf=None,
    )


class TestCreateJiraBugs(unittest.TestCase):
    def test_field_mappings_and_payload(self):
        failure = UnifiedTestResult(
            suite_name="Income Insurance Product Test",
            class_name="tests.IncomeInsuranceTest",
            method_name="testIncomeInsuranceFlow1_HappyPath",
            signature="tests.IncomeInsuranceTest#testIncomeInsuranceFlow1_HappyPath",
            description="Income Flow 1",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=167760,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Policy Confirmation screen was not reached for Income Protection Insurance!",
                failing_location="tests.IncomeInsuranceTest.testIncomeInsuranceFlow1_HappyPath(IncomeInsuranceTest.java:80)",
                last_step="3DS WebView CTA detected ('Submit')!",
                exception_class="AssertionError",
            ),
        )
        payload = jb.build_issue_payload(
            _sample_model([failure]),
            failure,
            project_key="UITEST",
            assignee_account_id=jb.DEFAULT_ASSIGNEE_ACCOUNT_ID,
        )
        fields = payload["fields"]
        self.assertEqual(fields["project"]["key"], "UITEST")
        self.assertEqual(fields["issuetype"]["name"], "Bug")
        self.assertEqual(fields["assignee"]["accountId"], jb.DEFAULT_ASSIGNEE_ACCOUNT_ID)
        self.assertEqual(fields["customfield_10082"], [{"id": "10130"}])  # UAT
        self.assertEqual(fields["customfield_10517"], {"id": "10604"})    # Income
        self.assertEqual(fields["customfield_10582"], {"id": "10634"})    # Functional
        self.assertIn("auto-mobile-uat-payment-policy-confirmation", fields["labels"])

    def test_skips_infra_and_deduplicates_open_bugs(self):
        real_bug = UnifiedTestResult(
            suite_name="Home Insurance Product Test",
            class_name="tests.HomeInsuranceTest",
            method_name="testHomeInsuranceFlow1_HappyPath",
            signature="tests.HomeInsuranceTest#testHomeInsuranceFlow1_HappyPath",
            description="Home Flow 1",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=120000,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Policy Confirmation screen was not reached!",
                failing_location="tests.HomeInsuranceTest.java:80",
                last_step="Pay now",
                exception_class="AssertionError",
            ),
        )
        infra_bug = UnifiedTestResult(
            suite_name="Auth and Profile Test",
            class_name="tests.AuthAndProfileTest",
            method_name="testAuthFlow1_MyPoliciesGuestAuthGateAndLoginNavigation",
            signature="tests.AuthAndProfileTest#testAuthFlow1",
            description="Auth Flow 1",
            category="App Crash / ANR",
            status="FAIL",
            flaky=False,
            retries=1,
            duration_ms=5000,
            triage=BugTriage(
                category="App Crash / ANR",
                severity="Critical",
                clean_message="Command output: cmd: Can't find service: settings",
                failing_location="DriverManager.java:179",
                last_step="setUp",
                exception_class="SessionNotCreatedException",
            ),
        )

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "jira-links.json"
            mock_client = MagicMock()
            mock_client.resolve_assignee_account_id.return_value = jb.DEFAULT_ASSIGNEE_ACCOUNT_ID
            mock_client.find_open_issue_by_label.return_value = "UITEST-99"

            with patch.object(jb, "JiraClient", return_value=mock_client):
                created, commented, skipped = jb.sync_failures_to_jira(
                    model=_sample_model([real_bug, infra_bug]),
                    screenshots_dir=Path(tmp),
                    output_path=out_path,
                    base_url="https://treeda.atlassian.net",
                    email="aashraf@tree.com.sa",
                    api_token="dummy",
                    project_key="UITEST",
                    assignee_query="abanaemah@tree.com.sa",
                )

            self.assertEqual((created, commented, skipped), (0, 1, 1))
            mock_client.create_issue.assert_not_called()
            mock_client.update_issue.assert_called_once()
            mock_client.add_comment.assert_called_once()
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["testHomeInsuranceFlow1_HappyPath"]["key"], "UITEST-99")
            self.assertEqual(saved["testHomeInsuranceFlow1_HappyPath"]["action"], "commented")

    def test_includes_failed_backend_api_calls_in_description_and_comment(self):
        failure = UnifiedTestResult(
            suite_name="Motor Insurance Product Test",
            class_name="tests.MotorInsuranceTest",
            method_name="testMotorQuoteFlow",
            signature="tests.MotorInsuranceTest#testMotorQuoteFlow",
            description="Motor Quote Flow",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=45000,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Quote screen did not load!",
                failing_location="tests.MotorInsuranceTest.java:55",
                last_step="Submit vehicle details",
                exception_class="AssertionError",
            ),
        )
        network_summary = {
            "total_requests": 12,
            "error_requests": 6,
            "slow_requests": 1,
            "avg_duration_ms": 510,
            "errors_by_test": {
                "testMotorQuoteFlow": [
                    {
                        "method": "POST",
                        "url": "https://api-uat.tree.com.sa/motor/v1/quote",
                        "status": 500,
                        "duration_ms": 1420,
                        "response_snippet": '{"error":"Internal Server Error"}',
                        "iso_time": "2026-12-06T10:13:20.000Z",
                    },
                    {
                        "method": "GET",
                        "url": "https://api-uat.tree.com.sa/motor/v1/pricing",
                        "status": 502,
                        "duration_ms": 830,
                        "response_snippet": "Bad Gateway",
                        "iso_time": "2026-12-06T10:13:22.000Z",
                    },
                    {
                        "method": "POST",
                        "url": "https://api-uat.tree.com.sa/motor/v1/check3",
                        "status": 400,
                        "duration_ms": 210,
                        "response_snippet": "Bad Request 3",
                        "iso_time": "2026-12-06T10:13:23.000Z",
                    },
                    {
                        "method": "POST",
                        "url": "https://api-uat.tree.com.sa/motor/v1/check4",
                        "status": 404,
                        "duration_ms": 120,
                        "response_snippet": "Not Found 4",
                        "iso_time": "2026-12-06T10:13:24.000Z",
                    },
                    {
                        "method": "POST",
                        "url": "https://api-uat.tree.com.sa/motor/v1/check5",
                        "status": 503,
                        "duration_ms": 900,
                        "response_snippet": "Service Unavailable 5",
                        "iso_time": "2026-12-06T10:13:25.000Z",
                    },
                    {
                        "method": "POST",
                        "url": "https://api-uat.tree.com.sa/motor/v1/check6-capped",
                        "status": 504,
                        "duration_ms": 3500,
                        "response_snippet": "Should be capped at 5",
                        "iso_time": "2026-12-06T10:13:26.000Z",
                    },
                ]
            },
            "unmatched_errors": [],
        }

        with tempfile.TemporaryDirectory() as tmp:
            summary_path = Path(tmp) / "network_summary.json"
            summary_path.write_text(json.dumps(network_summary), encoding="utf-8")
            out_path = Path(tmp) / "jira-links.json"

            # 1) New issue creation includes "Failed Backend API Calls" section capped at 5
            mock_client_create = MagicMock()
            mock_client_create.resolve_assignee_account_id.return_value = jb.DEFAULT_ASSIGNEE_ACCOUNT_ID
            mock_client_create.find_open_issue_by_label.return_value = None
            mock_client_create.create_issue.return_value = "UITEST-201"

            with patch.object(jb, "JiraClient", return_value=mock_client_create):
                created, commented, skipped = jb.sync_failures_to_jira(
                    model=_sample_model([failure]),
                    screenshots_dir=Path(tmp),
                    output_path=out_path,
                    base_url="https://treeda.atlassian.net",
                    email="aashraf@tree.com.sa",
                    api_token="dummy",
                    project_key="UITEST",
                    assignee_query="abanaemah@tree.com.sa",
                    network_summary_path=summary_path,
                )

            self.assertEqual((created, commented, skipped), (1, 0, 0))
            payload = mock_client_create.create_issue.call_args[0][0]
            self.assertIn("[BE - Motor Insurance]", payload["fields"]["summary"])
            self.assertIn("backend-api-error", payload["fields"]["labels"])
            # Verify BE network screenshot PNG was generated and attached to Jira
            mock_client_create.attach_file.assert_called_once()
            attached_path = mock_client_create.attach_file.call_args[0][1]
            self.assertTrue(attached_path.name.startswith("network_error_"))
            self.assertTrue(attached_path.name.endswith(".png"))
            self.assertTrue(attached_path.read_bytes().startswith(b"\x89PNG"))
            desc_blocks = payload["fields"]["description"]["content"]
            headings = [
                b["content"][0]["text"]
                for b in desc_blocks
                if b.get("type") == "heading" and b.get("content")
            ]
            self.assertIn("Failed Backend API Calls", headings)
            bullet_lists = [b for b in desc_blocks if b.get("type") == "bulletList"]
            self.assertEqual(len(bullet_lists), 1)
            items = bullet_lists[0]["content"]
            self.assertEqual(len(items), 5)
            first_text = items[0]["content"][0]["content"][0]["text"]
            self.assertIn("POST https://api-uat.tree.com.sa/motor/v1/quote -> HTTP 500 (1420ms)", first_text)
            self.assertIn('{"error":"Internal Server Error"}', first_text)
            all_items_text = " ".join(i["content"][0]["content"][0]["text"] for i in items)
            self.assertNotIn("check6-capped", all_items_text)

            # 2) Existing open issue comment includes concise Failed Backend API Calls line
            mock_client_comment = MagicMock()
            mock_client_comment.resolve_assignee_account_id.return_value = jb.DEFAULT_ASSIGNEE_ACCOUNT_ID
            mock_client_comment.find_open_issue_by_label.return_value = "UITEST-201"

            with patch.object(jb, "JiraClient", return_value=mock_client_comment):
                jb.sync_failures_to_jira(
                    model=_sample_model([failure]),
                    screenshots_dir=Path(tmp),
                    output_path=out_path,
                    base_url="https://treeda.atlassian.net",
                    email="aashraf@tree.com.sa",
                    api_token="dummy",
                    project_key="UITEST",
                    assignee_query="abanaemah@tree.com.sa",
                    network_summary_path=summary_path,
                )

            comment_adf = mock_client_comment.add_comment.call_args[0][1]
            comment_str = json.dumps(comment_adf)
            self.assertIn("Failed Backend API Calls: ", comment_str)
            self.assertIn("POST https://api-uat.tree.com.sa/motor/v1/quote -> HTTP 500 (1420ms)", comment_str)
            self.assertIn("(+4 more)", comment_str)

    def test_missing_or_empty_network_summary_behaves_identically(self):
        failure = UnifiedTestResult(
            suite_name="Motor Insurance Product Test",
            class_name="tests.MotorInsuranceTest",
            method_name="testMotorQuoteFlow",
            signature="tests.MotorInsuranceTest#testMotorQuoteFlow",
            description="Motor Quote Flow",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=45000,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Quote screen did not load!",
                failing_location="tests.MotorInsuranceTest.java:55",
                last_step="Submit vehicle details",
                exception_class="AssertionError",
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            missing_path = Path(tmp) / "does_not_exist.json"
            empty_path = Path(tmp) / "empty.json"
            empty_path.write_text("", encoding="utf-8")

            self.assertEqual(jb.load_network_summary(missing_path), {})
            self.assertEqual(jb.load_network_summary(empty_path), {})

            desc = jb.build_description_adf(_sample_model([failure]), failure)
            self.assertNotIn("Failed Backend API Calls", json.dumps(desc))

    def test_human_readable_summary_expected_actual_test_data_and_dom_error(self):
        failure = UnifiedTestResult(
            suite_name="Motor Insurance Product Test",
            class_name="tests.MotorTest",
            method_name="testMotorFlow5_PromoCodeAppliedAndCheckout",
            signature="tests.MotorTest#testMotorFlow5_PromoCodeAppliedAndCheckout",
            description="",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=92000,
            last_steps=[
                "[PERF] Motor load took 3.2s",
                "[STEP] Entered National ID and Sequence Number",
                "Entered OTP 1234",
                "[WARN] retry hint",
                "Tapped Buy now on quote screen",
            ],
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Expected condition failed: waiting for visibility of element located by AppiumBy.accessibilityId: Checkout",
                failing_location="tests.MotorTest.testMotorFlow5_PromoCodeAppliedAndCheckout(MotorTest.java:245)",
                last_step="Tapped Buy now on quote screen",
                exception_class="TimeoutException",
            ),
        )
        dom_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<hierarchy rotation="0">'
            '  <node text="We\'ve sent you a 4-digit OTP" bounds="[0,0][1080,2400]"/>'
            '  <node text="Please verify the national ID, Date of Birth, or Mobile number, and try again" bounds="[50,1500][1000,1600]"/>'
            '  <node text="Send again if you didn\'t receive in (1s)" bounds="[50,1700][1000,1780]"/>'
            "</hierarchy>"
        )
        with tempfile.TemporaryDirectory() as tmp:
            dom_path = Path(tmp) / "testMotorFlow5_PromoCodeAppliedAndCheckout_12345.xml"
            dom_path.write_text(dom_xml, encoding="utf-8")

            errors = jb.extract_on_screen_errors_from_dom(dom_path)
            self.assertEqual(
                errors,
                ["Please verify the national ID, Date of Birth, or Mobile number, and try again"],
            )

            payload = jb.build_issue_payload(
                _sample_model([failure]),
                failure,
                project_key="UITEST",
                assignee_account_id=jb.DEFAULT_ASSIGNEE_ACCOUNT_ID,
                on_screen_errors=errors,
            )
            summary = payload["fields"]["summary"]
            self.assertTrue(summary.startswith("[UAT][Motor Insurance] Motor Flow 5"))
            self.assertNotIn("testMotorFlow5_", summary)
            self.assertIn("Please verify the national ID", summary)

            desc_blocks = payload["fields"]["description"]["content"]
            desc_json = json.dumps(desc_blocks)
            headings = [
                b["content"][0]["text"]
                for b in desc_blocks
                if b.get("type") == "heading" and b.get("content")
            ]
            self.assertIn("Steps to Reproduce", headings)
            self.assertIn("Expected Result", headings)
            self.assertIn("Actual Result", headings)
            self.assertIn("Test Data Used: ", desc_json)
            self.assertIn("1313424273", desc_json)
            self.assertIn("704848484", desc_json)
            self.assertIn("Visible Error Text on Screen: ", desc_json)

            # Steps to Reproduce must exclude [PERF] / [WARN] noise
            ordered_lists = [b for b in desc_blocks if b.get("type") == "orderedList"]
            self.assertEqual(len(ordered_lists), 1)
            step_texts = [item["content"][0]["content"][0]["text"] for item in ordered_lists[0]["content"]]
            self.assertTrue(all("[PERF]" not in s and "[WARN]" not in s for s in step_texts))
            self.assertIn("Entered National ID and Sequence Number", step_texts)

    def test_skips_unverified_script_timeouts_and_consolidates_payment_bugs(self):
        unverified_timeout = UnifiedTestResult(
            suite_name="Travel Insurance Product Test",
            class_name="tests.TravelTest",
            method_name="testTravelFlow1_SingleTripHappyPath",
            signature="tests.TravelTest#testTravelFlow1_SingleTripHappyPath",
            description="Travel Flow 1",
            category="Element Timeout",
            status="FAIL",
            flaky=False,
            retries=1,
            duration_ms=40000,
            triage=BugTriage(
                category="Element Timeout",
                severity="High",
                clean_message="Expected condition failed: waiting for visibility of CVV field",
                failing_location="AddNewCardModal.java:263",
                last_step="Entering CVV",
                exception_class="TimeoutException",
            ),
        )
        pay_fail_home = UnifiedTestResult(
            suite_name="Home Insurance Product Test",
            class_name="tests.HomeInsuranceTest",
            method_name="testHomeInsuranceFlow1_HappyPath",
            signature="tests.HomeInsuranceTest#testHomeInsuranceFlow1_HappyPath",
            description="Home Flow 1",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=90000,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Policy Confirmation screen was not reached for Home Insurance Flow 1!",
                failing_location="HomeInsuranceTest.java:80",
                last_step="3DS Submit",
                exception_class="AssertionError",
            ),
        )
        pay_fail_pet = UnifiedTestResult(
            suite_name="Pet Insurance Product Test",
            class_name="tests.PetTest",
            method_name="testPetFlow1_HappyPath",
            signature="tests.PetTest#testPetFlow1_HappyPath",
            description="Pet Flow 1",
            category="Functional / Assertion Bug",
            status="FAIL",
            flaky=False,
            retries=0,
            duration_ms=90000,
            triage=BugTriage(
                category="Functional / Assertion Bug",
                severity="High",
                clean_message="Policy Confirmation screen was not reached for Pet Insurance!",
                failing_location="PetTest.java:69",
                last_step="3DS Submit",
                exception_class="AssertionError",
            ),
        )

        # Unverified timeout skipped; verified timeout (with on-screen error) allowed
        self.assertTrue(jb.is_unverified_script_timeout(unverified_timeout))
        self.assertFalse(jb.is_unverified_script_timeout(unverified_timeout, on_screen_errors=["Payment declined"]))

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "jira-links.json"
            mock_client = MagicMock()
            mock_client.resolve_assignee_account_id.return_value = jb.DEFAULT_ASSIGNEE_ACCOUNT_ID
            mock_client.find_open_issue_by_label.return_value = None
            mock_client.create_issue.return_value = "UITEST-700"

            with patch.object(jb, "JiraClient", return_value=mock_client):
                created, commented, skipped = jb.sync_failures_to_jira(
                    model=_sample_model([unverified_timeout, pay_fail_home, pay_fail_pet]),
                    screenshots_dir=Path(tmp),
                    output_path=out_path,
                    base_url="https://treeda.atlassian.net",
                    email="aashraf@tree.com.sa",
                    api_token="dummy",
                    project_key="UITEST",
                    assignee_query="abanaemah@tree.com.sa",
                )

            # 1 timeout skipped, 2 payment failures consolidated into 1 single Jira ticket
            self.assertEqual((created, commented, skipped), (1, 0, 1))
            mock_client.create_issue.assert_called_once()
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertNotIn("testTravelFlow1_SingleTripHappyPath", saved)
            self.assertEqual(saved["testHomeInsuranceFlow1_HappyPath"]["key"], "UITEST-700")
            self.assertEqual(saved["testPetFlow1_HappyPath"]["key"], "UITEST-700")

    def test_auto_closes_fixed_open_bug_when_test_passes(self):
        model = _sample_model([])
        model.passed_methods = ["testIncomeInsuranceFlow1_HappyPath"]

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "jira-links.json"
            mock_client = MagicMock()
            mock_client.resolve_assignee_account_id.return_value = jb.DEFAULT_ASSIGNEE_ACCOUNT_ID
            mock_client.find_open_issue_by_label.return_value = "UITEST-612"
            mock_client.close_issue.return_value = "Done"

            with patch.object(jb, "JiraClient", return_value=mock_client):
                created, commented, skipped = jb.sync_failures_to_jira(
                    model=model,
                    screenshots_dir=Path(tmp),
                    output_path=out_path,
                    base_url="https://treeda.atlassian.net",
                    email="aashraf@tree.com.sa",
                    api_token="dummy",
                    project_key="UITEST",
                    assignee_query="abanaemah@tree.com.sa",
                )

            self.assertEqual((created, commented, skipped), (0, 0, 0))
            mock_client.find_open_issue_by_label.assert_called_once_with(
                "UITEST", "auto-mobile-testIncomeInsuranceFlow1_HappyPath"
            )
            mock_client.add_comment.assert_called_once()
            comment_str = json.dumps(mock_client.add_comment.call_args[0][1])
            self.assertIn("[QA Auto-Verified FIXED]", comment_str)
            mock_client.close_issue.assert_called_once_with("UITEST-612")


if __name__ == "__main__":
    unittest.main()
