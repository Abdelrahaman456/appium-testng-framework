#!/usr/bin/env python3
"""Unit tests for scripts/build_network_report.py."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import build_network_report as bnr  # noqa: E402


SAMPLE_TESTNG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<testng-results ignored="0" total="2" passed="1" failed="1" skipped="0">
  <suite name="Mobile Suite">
    <test name="Motor Tests">
      <class name="tests.MotorInsuranceTest">
        <test-method is-config="true" name="setUp" status="PASS"
                     started-at="2026-12-06T10:13:00Z" finished-at="2026-12-06T10:13:09Z"
                     duration-ms="9000" />
        <test-method name="testMotorCheckout" status="FAIL"
                     started-at="2026-12-06T10:13:10Z" finished-at="2026-12-06T10:13:30Z"
                     duration-ms="20000" />
        <test-method name="testMotorQuotes" status="PASS"
                     started-at="2026-12-06T13:14:00+03:00" finished-at="2026-12-06T13:14:20+03:00"
                     duration-ms="20000" />
        <test-method is-config="true" name="tearDown" status="PASS"
                     started-at="2026-12-06T10:14:21Z" finished-at="2026-12-06T10:14:25Z"
                     duration-ms="4000" />
      </class>
    </test>
  </suite>
</testng-results>
"""


class TestBuildNetworkReport(unittest.TestCase):
    def test_parse_iso_to_epoch_ms_variants(self):
        utc_z = bnr.parse_iso_to_epoch_ms("2026-12-06T10:13:20.000Z")
        utc_offset = bnr.parse_iso_to_epoch_ms("2026-12-06T13:13:20+03:00")
        compact_offset = bnr.parse_iso_to_epoch_ms("2026-12-06T13:13:20+0300")
        named_ast = bnr.parse_iso_to_epoch_ms("2026-12-06T13:13:20 AST")

        self.assertIsNotNone(utc_z)
        self.assertEqual(utc_z, utc_offset)
        self.assertEqual(utc_z, compact_offset)
        self.assertEqual(utc_z, named_ast)
        self.assertIsNone(bnr.parse_iso_to_epoch_ms(""))
        self.assertIsNone(bnr.parse_iso_to_epoch_ms("not-a-timestamp"))

    def test_testng_xml_parsing_skips_config_methods(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "testng-results.xml"
            xml_path.write_text(SAMPLE_TESTNG_XML, encoding="utf-8")

            windows = bnr.parse_testng_windows(xml_path)
            self.assertEqual([w.name for w in windows], ["testMotorCheckout", "testMotorQuotes"])
            self.assertEqual(windows[0].class_name, "tests.MotorInsuranceTest")
            self.assertEqual(windows[0].status, "FAIL")

    def test_correlation_and_summary_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            xml_path = tmp_dir / "testng-results.xml"
            xml_path.write_text(SAMPLE_TESTNG_XML, encoding="utf-8")

            ts_checkout_ok = bnr.parse_iso_to_epoch_ms("2026-12-06T10:13:12.000Z")
            ts_checkout_err = bnr.parse_iso_to_epoch_ms("2026-12-06T10:13:20.000Z")
            ts_quotes_slow = bnr.parse_iso_to_epoch_ms("2026-12-06T10:14:05.000Z")
            ts_outside_err = bnr.parse_iso_to_epoch_ms("2026-12-06T10:13:05.000Z")  # inside setUp

            events = [
                {
                    "id": "req-0001",
                    "timestamp_ms": ts_checkout_ok,
                    "iso_time": "2026-12-06T10:13:12.000Z",
                    "method": "GET",
                    "url": "https://api.tree.com.sa/v1/motor/config",
                    "host": "api.tree.com.sa",
                    "path": "/v1/motor/config",
                    "status": 200,
                    "duration_ms": 200,
                    "request_headers": {"Accept": "application/json"},
                    "request_body": "",
                    "response_headers": {"Content-Type": "application/json"},
                    "response_body": '{"ok":true}',
                    "curl": "curl https://api.tree.com.sa/v1/motor/config",
                    "error": "",
                },
                {
                    "id": "req-0002",
                    "timestamp_ms": ts_checkout_err,
                    "iso_time": "2026-12-06T10:13:20.000Z",
                    "method": "POST",
                    "url": "https://api.tree.com.sa/v1/motor/checkout",
                    "host": "api.tree.com.sa",
                    "path": "/v1/motor/checkout",
                    "status": 500,
                    "duration_ms": 1420,
                    "request_headers": {"Content-Type": "application/json"},
                    "request_body": '{"policyId":"123"}',
                    "response_headers": {"Content-Type": "application/json"},
                    "response_body": '{"error":"Internal Server Error","code":"E500"}',
                    "curl": "curl -X POST https://api.tree.com.sa/v1/motor/checkout",
                    "error": "",
                },
                {
                    "id": "req-0003",
                    "timestamp_ms": ts_quotes_slow,
                    "iso_time": "2026-12-06T10:14:05.000Z",
                    "method": "POST",
                    "url": "https://api.tree.com.sa/v1/motor/quotes",
                    "host": "api.tree.com.sa",
                    "path": "/v1/motor/quotes",
                    "status": 200,
                    "duration_ms": 3500,
                    "request_headers": {},
                    "request_body": "{}",
                    "response_headers": {},
                    "response_body": '{"quotes":[]}',
                    "curl": "curl -X POST https://api.tree.com.sa/v1/motor/quotes",
                    "error": "",
                },
                {
                    "id": "req-0004",
                    "timestamp_ms": ts_outside_err,
                    "iso_time": "2026-12-06T10:13:05.000Z",
                    "method": "GET",
                    "url": "https://api.tree.com.sa/v1/auth/session",
                    "host": "api.tree.com.sa",
                    "path": "/v1/auth/session",
                    "status": 401,
                    "duration_ms": 480,
                    "request_headers": {},
                    "request_body": "",
                    "response_headers": {},
                    "response_body": '{"message":"Unauthorized"}',
                    "curl": "curl https://api.tree.com.sa/v1/auth/session",
                    "error": "",
                },
            ]

            jsonl_path = tmp_dir / "network_events.jsonl"
            jsonl_path.write_text(
                "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
            )
            out_html = tmp_dir / "network_tab.html"
            out_summary = tmp_dir / "network_summary.json"

            summary = bnr.build_network_report(
                input_jsonl=jsonl_path,
                testng_xml=xml_path,
                output_html=out_html,
                output_summary=out_summary,
            )

            # Verify exact contract keys
            self.assertEqual(
                set(summary.keys()),
                {
                    "total_requests",
                    "error_requests",
                    "slow_requests",
                    "avg_duration_ms",
                    "errors_by_test",
                    "unmatched_errors",
                },
            )
            self.assertEqual(summary["total_requests"], 4)
            self.assertEqual(summary["error_requests"], 2)
            self.assertEqual(summary["slow_requests"], 1)
            self.assertEqual(summary["avg_duration_ms"], round((200 + 1420 + 3500 + 480) / 4))

            # Verify errors_by_test correlation
            self.assertIn("testMotorCheckout", summary["errors_by_test"])
            self.assertNotIn("testMotorQuotes", summary["errors_by_test"])
            checkout_errs = summary["errors_by_test"]["testMotorCheckout"]
            self.assertEqual(len(checkout_errs), 1)
            self.assertEqual(
                set(checkout_errs[0].keys()),
                {
                    "method",
                    "url",
                    "status",
                    "duration_ms",
                    "request_snippet",
                    "response_snippet",
                    "request_id",
                    "iso_time",
                },
            )
            self.assertEqual(checkout_errs[0]["method"], "POST")
            self.assertEqual(checkout_errs[0]["status"], 500)
            self.assertEqual(checkout_errs[0]["duration_ms"], 1420)
            self.assertIn("Internal Server Error", checkout_errs[0]["response_snippet"])

            # Verify unmatched_errors (request during setUp config method)
            self.assertEqual(len(summary["unmatched_errors"]), 1)
            self.assertEqual(summary["unmatched_errors"][0]["status"], 401)
            self.assertIn("Unauthorized", summary["unmatched_errors"][0]["response_snippet"])

            # Verify files on disk
            disk_summary = json.loads(out_summary.read_text(encoding="utf-8"))
            self.assertEqual(disk_summary, summary)
            self.assertTrue(out_html.is_file())

    def test_empty_and_missing_inputs_graceful(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            missing_jsonl = tmp_dir / "does_not_exist.jsonl"
            missing_xml = tmp_dir / "missing_testng.xml"
            out_html = tmp_dir / "out" / "network_tab.html"
            out_summary = tmp_dir / "out" / "network_summary.json"

            rc = bnr.main(
                [
                    "--input",
                    str(missing_jsonl),
                    "--testng-xml",
                    str(missing_xml),
                    "--output-html",
                    str(out_html),
                    "--output-summary",
                    str(out_summary),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_summary.is_file())
            self.assertTrue(out_html.is_file())

            summary = json.loads(out_summary.read_text(encoding="utf-8"))
            self.assertEqual(
                summary,
                {
                    "total_requests": 0,
                    "error_requests": 0,
                    "slow_requests": 0,
                    "avg_duration_ms": 0,
                    "errors_by_test": {},
                    "unmatched_errors": [],
                },
            )

            html_text = out_html.read_text(encoding="utf-8")
            self.assertIn("No Network Events Captured", html_text)

    def test_html_is_self_contained_and_escapes_script_breakout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            jsonl_path = tmp_dir / "events.jsonl"
            malicious_event = {
                "id": "req-xss",
                "timestamp_ms": 1733480000000,
                "iso_time": "2026-12-06T10:13:20.000Z",
                "method": "POST",
                "url": "https://api.tree.com.sa/v1/xss?q=<script>alert(1)</script>",
                "host": "api.tree.com.sa",
                "path": "/v1/xss",
                "status": 500,
                "duration_ms": 3200,
                "request_headers": {"X-Test": "</script><script>alert(2)</script>"},
                "request_body": '{"payload":"</script><img src=x onerror=alert(3)>"}',
                "response_headers": {"Content-Type": "application/json"},
                "response_body": '{"msg":"</script><script>evil()</script>"}',
                "curl": "curl -X POST 'https://api.tree.com.sa/v1/xss'",
                "error": "",
            }
            jsonl_path.write_text(json.dumps(malicious_event) + "\n", encoding="utf-8")

            out_html = tmp_dir / "network_tab.html"
            out_summary = tmp_dir / "network_summary.json"
            bnr.build_network_report(
                input_jsonl=jsonl_path,
                testng_xml=None,
                output_html=out_html,
                output_summary=out_summary,
            )

            html_text = out_html.read_text(encoding="utf-8")

            # Must have zero external CDN stylesheet/script references
            self.assertIsNone(re.search(r'<script[^>]+src=["\']https?://', html_text, re.IGNORECASE))
            self.assertIsNone(re.search(r'<link[^>]+href=["\']https?://', html_text, re.IGNORECASE))

            # Embedded JSON script block must NOT contain raw </script>
            match = re.search(
                r'<script id="network-report-data" type="application/json">(.*?)</script>',
                html_text,
                re.DOTALL,
            )
            self.assertIsNotNone(match)
            embedded_json_raw = match.group(1)
            self.assertNotIn("</script>", embedded_json_raw.lower())
            self.assertNotIn("<script>", embedded_json_raw.lower())

            # Embedded JSON must parse cleanly back to the original payload
            parsed_payload = json.loads(embedded_json_raw)
            self.assertEqual(parsed_payload["summary"]["total_requests"], 1)
            self.assertEqual(parsed_payload["summary"]["error_requests"], 1)
            self.assertEqual(parsed_payload["summary"]["slow_requests"], 1)
            self.assertIn("</script>", parsed_payload["events"][0]["response_body"])

            # Required UI controls present
            for marker in [
                "Copy cURL",
                "Download HAR",
                "Download JSON",
                "Errors 4xx/5xx",
                "Slow &gt;3s",
                "Response",
                "Request",
                "Headers",
                "cURL",
            ]:
                self.assertIn(marker, html_text)

    def test_malformed_jsonl_lines_skipped_and_transport_error_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            jsonl_path = tmp_dir / "events.jsonl"
            lines = [
                "{not valid json",
                "",
                json.dumps(
                    {
                        "url": "https://api.tree.com.sa/v1/timeout",
                        "method": "GET",
                        "status": 0,
                        "duration_ms": 5000,
                        "error": "SocketTimeoutException: timeout",
                    }
                ),
            ]
            jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            out_html = tmp_dir / "network_tab.html"
            out_summary = tmp_dir / "network_summary.json"

            summary = bnr.build_network_report(
                input_jsonl=jsonl_path,
                testng_xml=None,
                output_html=out_html,
                output_summary=out_summary,
            )

            self.assertEqual(summary["total_requests"], 1)
            self.assertEqual(summary["error_requests"], 1)
            self.assertEqual(summary["slow_requests"], 1)
            self.assertEqual(len(summary["unmatched_errors"]), 1)
            self.assertIn("SocketTimeoutException", summary["unmatched_errors"][0]["response_snippet"])


if __name__ == "__main__":
    unittest.main()
