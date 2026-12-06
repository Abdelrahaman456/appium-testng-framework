#!/usr/bin/env python3
"""Unit tests for scripts/capture_network.py."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import capture_network as cn


EXPECTED_EVENT_KEYS = {
    "id",
    "timestamp_ms",
    "iso_time",
    "method",
    "url",
    "host",
    "path",
    "status",
    "duration_ms",
    "request_headers",
    "request_body",
    "response_headers",
    "response_body",
    "curl",
    "error",
}


def _make_flow(
    *,
    method="POST",
    url="https://api.tree.com.sa/v1/motor/quote",
    host="api.tree.com.sa",
    path="/v1/motor/quote",
    req_headers=None,
    req_body=b"",
    status=200,
    resp_headers=None,
    resp_body=b"{}",
    start_ts=1733480000.0,
    end_ts=1733480001.42,
    error_msg=None,
):
    req = SimpleNamespace(
        method=method,
        pretty_url=url,
        url=url,
        pretty_host=host,
        host=host,
        path=path,
        headers=req_headers if req_headers is not None else {},
        content=req_body,
        raw_content=req_body,
        timestamp_start=start_ts,
        timestamp_end=start_ts + 0.05,
    )
    resp = None
    if error_msg is None:
        resp = SimpleNamespace(
            status_code=status,
            headers=resp_headers if resp_headers is not None else {},
            content=resp_body,
            raw_content=resp_body,
            timestamp_start=start_ts + 0.1,
            timestamp_end=end_ts,
        )
    err = SimpleNamespace(msg=error_msg, timestamp=end_ts) if error_msg is not None else None
    return SimpleNamespace(request=req, response=resp, error=err)


class TestHeaderAndBodyRedaction(unittest.TestCase):
    def test_redact_sensitive_headers_case_insensitive(self):
        headers = {
            "Authorization": "Bearer super-secret-jwt",
            "Cookie": "session=abc123",
            "Set-Cookie": "sid=xyz789; HttpOnly",
            "X-API-Key": "key-999",
            "x-auth-token": "tok-888",
            "Content-Type": "application/json",
            "X-Request-Id": "req-abc",
        }
        redacted = cn.redact_headers(headers)
        self.assertEqual(redacted["Authorization"], cn.REDACTED_VALUE)
        self.assertEqual(redacted["Cookie"], cn.REDACTED_VALUE)
        self.assertEqual(redacted["Set-Cookie"], cn.REDACTED_VALUE)
        self.assertEqual(redacted["X-API-Key"], cn.REDACTED_VALUE)
        self.assertEqual(redacted["x-auth-token"], cn.REDACTED_VALUE)
        self.assertEqual(redacted["Content-Type"], "application/json")
        self.assertEqual(redacted["X-Request-Id"], "req-abc")

    def test_redact_nested_json_body_keys(self):
        payload = {
            "username": "qa_user",
            "password": "MyPassword1!",
            "otp": "1234",
            "pin": "0000",
            "payment": {
                "cardNumber": "4111111111111111",
                "card_number": "4222222222222222",
                "cvv": "123",
                "cvc": "456",
                "brand": "VISA",
            },
            "auth": [
                {
                    "token": "t1",
                    "access_token": "at1",
                    "refresh_token": "rt1",
                    "secret": "s1",
                    "expires_in": 3600,
                }
            ],
        }
        formatted = cn.format_body(
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
        )
        parsed = json.loads(formatted)

        self.assertEqual(parsed["username"], "qa_user")
        self.assertEqual(parsed["password"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["otp"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["pin"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["payment"]["cardNumber"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["payment"]["card_number"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["payment"]["cvv"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["payment"]["cvc"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["payment"]["brand"], "VISA")
        self.assertEqual(parsed["auth"][0]["token"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["auth"][0]["access_token"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["auth"][0]["refresh_token"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["auth"][0]["secret"], cn.REDACTED_VALUE)
        self.assertEqual(parsed["auth"][0]["expires_in"], 3600)

    def test_plain_text_body_unchanged(self):
        body = b"status=ok&step=quote"
        self.assertEqual(
            cn.format_body(body, {"Content-Type": "text/plain"}),
            "status=ok&step=quote",
        )


class TestBinaryAndTruncation(unittest.TestCase):
    def test_binary_content_types(self):
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 100
        self.assertEqual(
            cn.format_body(png_bytes, {"Content-Type": "image/png"}),
            f"[binary {len(png_bytes)} bytes]",
        )
        font_bytes = b"wOF2" + b"a" * 50
        self.assertEqual(
            cn.format_body(font_bytes, {"Content-Type": "font/woff2"}),
            f"[binary {len(font_bytes)} bytes]",
        )
        proto_bytes = b"\x0a\x05hello"
        self.assertEqual(
            cn.format_body(proto_bytes, {"Content-Type": "application/x-protobuf"}),
            f"[binary {len(proto_bytes)} bytes]",
        )

    def test_non_utf8_and_null_bytes_detected_as_binary(self):
        bad_utf8 = b"\xff\xfe\xfd\x80\x81"
        self.assertEqual(
            cn.format_body(bad_utf8, {"Content-Type": "application/json"}),
            f"[binary {len(bad_utf8)} bytes]",
        )
        null_payload = b"abc\x00def"
        self.assertEqual(
            cn.format_body(null_payload, {}),
            f"[binary {len(null_payload)} bytes]",
        )

    def test_large_body_truncated_cleanly(self):
        big_text = ("A" * (cn.MAX_BODY_CHARS + 500)).encode("utf-8")
        result = cn.format_body(big_text, {"Content-Type": "text/plain"})
        self.assertTrue(result.endswith(cn.TRUNCATION_SUFFIX))
        self.assertEqual(len(result), cn.MAX_BODY_CHARS + len(cn.TRUNCATION_SUFFIX))

    def test_large_json_redacted_before_truncation(self):
        big_json = json.dumps({"password": "top-secret-password", "blob": "X" * 20000}).encode("utf-8")
        result = cn.format_body(big_json, {"Content-Type": "application/json"})
        self.assertTrue(result.endswith(cn.TRUNCATION_SUFFIX))
        self.assertNotIn("top-secret-password", result)
        self.assertIn(cn.REDACTED_VALUE, result)


class TestHostFiltering(unittest.TestCase):
    def test_default_ignored_hosts_are_skipped(self):
        ignored_samples = [
            "googleapis.com",
            "maps.googleapis.com",
            "www.google-analytics.com",
            "firebaseinstallations.googleapis.com",
            "my-project.firebaseio.com",
            "reports.crashlytics.com",
            "app-measurement.com",
            "fonts.gstatic.com",
            "redirector.gvt1.com",
            "stats.g.doubleclick.net",
            "graph.facebook.com",
        ]
        for host in ignored_samples:
            with self.subTest(host=host):
                self.assertFalse(cn.should_capture_host(host))

    def test_app_backend_hosts_are_captured_by_default(self):
        for host in ("api.tree.com.sa", "uat.tree.com.sa", "payments.example.org"):
            with self.subTest(host=host):
                self.assertTrue(cn.should_capture_host(host))

    def test_include_all_captures_ignored_hosts(self):
        self.assertTrue(cn.should_capture_host("maps.googleapis.com", include_all=True))
        self.assertTrue(cn.should_capture_host("reports.crashlytics.com", include_all=True))

    def test_host_filter_allowlist(self):
        allowed = cn.parse_host_filter("tree.com.sa, api.partner.io")
        self.assertTrue(cn.should_capture_host("tree.com.sa", host_filter=allowed))
        self.assertTrue(cn.should_capture_host("uat.tree.com.sa", host_filter=allowed))
        self.assertTrue(cn.should_capture_host("api.partner.io", host_filter=allowed))
        self.assertFalse(cn.should_capture_host("other.com", host_filter=allowed))
        self.assertFalse(cn.should_capture_host("not-tree.com.sa", host_filter=allowed))


class TestCurlGeneration(unittest.TestCase):
    def test_curl_contains_redacted_headers_and_body(self):
        headers = cn.redact_headers(
            {
                "Authorization": "Bearer real-token",
                "Content-Type": "application/json",
                "Content-Length": "42",
                "Host": "api.tree.com.sa",
                ":authority": "api.tree.com.sa",
            }
        )
        body = cn.format_body(
            json.dumps({"otp": "9999", "note": "it's ok"}).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        cmd = cn.build_curl("POST", "https://api.tree.com.sa/v1/verify", headers, body)

        self.assertTrue(cmd.startswith("curl -X POST "))
        self.assertIn("https://api.tree.com.sa/v1/verify", cmd)
        self.assertIn(f"Authorization: {cn.REDACTED_VALUE}", cmd)
        self.assertNotIn("real-token", cmd)
        self.assertNotIn("9999", cmd)
        self.assertNotIn("Content-Length", cmd)
        self.assertNotIn(":authority", cmd)
        self.assertIn("--data-raw", cmd)

    def test_curl_omits_binary_or_empty_body(self):
        cmd_empty = cn.build_curl("GET", "https://api.tree.com.sa/v1/ping", {"Accept": "application/json"}, "")
        self.assertNotIn("--data-raw", cmd_empty)

        cmd_bin = cn.build_curl("POST", "https://api.tree.com.sa/v1/upload", {}, "[binary 128 bytes]")
        self.assertNotIn("--data-raw", cmd_bin)


class TestNetworkCaptureAddonJsonl(unittest.TestCase):
    def test_jsonl_contract_and_filtering(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "network-report" / "network_events.jsonl"
            addon = cn.NetworkCaptureAddon(output_path=str(out_file))

            # Ignored host should be skipped without incrementing ID
            addon.response(
                _make_flow(
                    method="GET",
                    url="https://app-measurement.com/a",
                    host="app-measurement.com",
                    path="/a",
                )
            )

            # Captured backend 500 response
            addon.response(
                _make_flow(
                    method="POST",
                    url="https://api.tree.com.sa/v1/motor/quote?plan=comp",
                    host="api.tree.com.sa",
                    path="/v1/motor/quote?plan=comp",
                    req_headers={
                        "Authorization": "Bearer secret-1",
                        "Content-Type": "application/json",
                    },
                    req_body=json.dumps({"nationalId": "1010101010", "password": "pw"}).encode("utf-8"),
                    status=500,
                    resp_headers={
                        "Content-Type": "application/json",
                        "Set-Cookie": "sid=topsecret",
                    },
                    resp_body=json.dumps({"error": "Upstream timeout", "access_token": "leak"}).encode("utf-8"),
                    start_ts=1733480000.0,
                    end_ts=1733480001.42,
                )
            )

            # Captured network error flow
            addon.error(
                _make_flow(
                    method="GET",
                    url="https://api.tree.com.sa/v1/health",
                    host="api.tree.com.sa",
                    path="/v1/health",
                    start_ts=1733480005.0,
                    end_ts=1733480005.25,
                    error_msg="Connection timed out",
                )
            )

            lines = out_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)

            ev1 = json.loads(lines[0])
            self.assertEqual(set(ev1.keys()), EXPECTED_EVENT_KEYS)
            self.assertEqual(ev1["id"], "req-0001")
            self.assertEqual(ev1["timestamp_ms"], 1733480000000)
            self.assertEqual(ev1["iso_time"], "2024-12-06T10:13:20.000Z")
            self.assertEqual(ev1["method"], "POST")
            self.assertEqual(ev1["host"], "api.tree.com.sa")
            self.assertEqual(ev1["path"], "/v1/motor/quote?plan=comp")
            self.assertEqual(ev1["status"], 500)
            self.assertEqual(ev1["duration_ms"], 1420)
            self.assertEqual(ev1["request_headers"]["Authorization"], cn.REDACTED_VALUE)
            self.assertEqual(ev1["response_headers"]["Set-Cookie"], cn.REDACTED_VALUE)
            self.assertEqual(json.loads(ev1["request_body"])["password"], cn.REDACTED_VALUE)
            self.assertEqual(json.loads(ev1["response_body"])["access_token"], cn.REDACTED_VALUE)
            self.assertTrue(ev1["curl"].startswith("curl -X POST "))
            self.assertEqual(ev1["error"], "")

            ev2 = json.loads(lines[1])
            self.assertEqual(set(ev2.keys()), EXPECTED_EVENT_KEYS)
            self.assertEqual(ev2["id"], "req-0002")
            self.assertEqual(ev2["status"], 0)
            self.assertEqual(ev2["duration_ms"], 250)
            self.assertEqual(ev2["error"], "Connection timed out")

    def test_env_and_mitmproxy_option_configuration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = str(Path(tmpdir) / "from_env.jsonl")
            opt_path = str(Path(tmpdir) / "from_opt.jsonl")
            with patch.dict(
                os.environ,
                {
                    "NETWORK_EVENTS_PATH": env_path,
                    "NETWORK_INCLUDE_ALL": "true",
                    "NETWORK_HOST_FILTER": "tree.com.sa",
                },
                clear=False,
            ):
                addon = cn.NetworkCaptureAddon()
                self.assertEqual(addon.output_path, Path(env_path))
                self.assertTrue(addon.include_all)
                self.assertEqual(addon.host_filter, ("tree.com.sa",))

            loader = MagicMock()
            addon.load(loader)
            loader.add_option.assert_called_once()
            self.assertEqual(loader.add_option.call_args.kwargs["name"], "network_output")

            fake_ctx = SimpleNamespace(options=SimpleNamespace(network_output=opt_path))
            with patch.object(cn, "ctx", fake_ctx):
                addon.configure({"network_output"})
            self.assertEqual(addon.output_path, Path(opt_path))

    def test_module_exposes_addons_list(self):
        self.assertIsInstance(cn.addons, list)
        self.assertEqual(len(cn.addons), 1)
        self.assertIsInstance(cn.addons[0], cn.NetworkCaptureAddon)


if __name__ == "__main__":
    unittest.main()
