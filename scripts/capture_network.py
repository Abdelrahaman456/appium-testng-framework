#!/usr/bin/env python3
"""mitmproxy / mitmdump addon that captures mobile app HTTP/HTTPS traffic into JSONL.

Usage:
    mitmdump -q -p 8080 -s scripts/capture_network.py
    mitmdump -q -p 8080 -s scripts/capture_network.py --set network_output=target/network-report/network_events.jsonl

Environment variables:
    NETWORK_EVENTS_PATH   Output JSONL file path (default: target/network-report/network_events.jsonl)
    NETWORK_INCLUDE_ALL   Set to "true" to disable default third-party host filtering
    NETWORK_HOST_FILTER   Optional comma-separated host allowlist (e.g. "tree.com.sa,api.example.com")
"""

from __future__ import annotations

import json
import os
import shlex
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple

try:
    from mitmproxy import ctx, http  # type: ignore
except ImportError:  # pragma: no cover - allows standalone import/testing without mitmproxy
    ctx = None  # type: ignore
    http = None  # type: ignore

DEFAULT_OUTPUT_PATH = "target/network-report/network_events.jsonl"
MAX_BODY_CHARS = 16 * 1024  # 16 KB
TRUNCATION_SUFFIX = "...[truncated]"
REDACTED_VALUE = "***REDACTED***"

SENSITIVE_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "x-auth-token",
        "proxy-authorization",
    }
)

SENSITIVE_BODY_KEYS = frozenset(
    {
        "password",
        "otp",
        "pin",
        "cvv",
        "cvc",
        "cardnumber",
        "card_number",
        "token",
        "access_token",
        "refresh_token",
        "secret",
    }
)

DEFAULT_IGNORED_HOSTS: Tuple[str, ...] = (
    "googleapis.com",
    "google-analytics.com",
    "firebase",
    "crashlytics",
    "app-measurement.com",
    "gstatic.com",
    "gvt1.com",
    "doubleclick.net",
    "facebook.com",
)

BINARY_CONTENT_TYPE_PREFIXES: Tuple[str, ...] = (
    "image/",
    "audio/",
    "video/",
    "font/",
)

BINARY_CONTENT_TYPES = frozenset(
    {
        "application/octet-stream",
        "application/pdf",
        "application/zip",
        "application/gzip",
        "application/x-gzip",
        "application/protobuf",
        "application/x-protobuf",
        "application/vnd.google.protobuf",
        "application/grpc",
        "application/wasm",
    }
)

CURL_SKIP_HEADERS = frozenset(
    {
        "content-length",
        "host",
        "connection",
        "keep-alive",
        "proxy-connection",
        "transfer-encoding",
        "accept-encoding",
    }
)


def _is_truthy(value: Optional[str]) -> bool:
    if not value:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_host_filter(raw_filter: Optional[str]) -> Tuple[str, ...]:
    """Parse a comma-separated host filter string into normalized lowercase patterns."""
    if not raw_filter:
        return ()
    return tuple(part.strip().lower() for part in raw_filter.split(",") if part.strip())


def _host_matches_pattern(host_lower: str, pattern: str) -> bool:
    """Match a host against either a domain pattern or a keyword pattern."""
    if not pattern:
        return False
    if "." in pattern:
        return host_lower == pattern or host_lower.endswith("." + pattern)
    return pattern in host_lower


def should_capture_host(
    host: str,
    *,
    include_all: bool = False,
    host_filter: Sequence[str] = (),
    ignored_hosts: Sequence[str] = DEFAULT_IGNORED_HOSTS,
) -> bool:
    """Return True if traffic for `host` should be captured."""
    host_lower = (host or "").strip().lower()
    if not host_lower:
        return False

    normalized_filter = [p.strip().lower() for p in host_filter if p and p.strip()]
    if normalized_filter:
        return any(_host_matches_pattern(host_lower, pattern) for pattern in normalized_filter)

    if include_all:
        return True

    return not any(_host_matches_pattern(host_lower, pattern) for pattern in ignored_hosts)


def normalize_headers(headers: Any) -> dict[str, str]:
    """Convert mitmproxy Headers, dict, or iterable of pairs into a plain dict[str, str]."""
    if headers is None:
        return {}

    pairs: Iterable[Tuple[Any, Any]]
    if isinstance(headers, Mapping):
        pairs = headers.items()
    elif hasattr(headers, "items"):
        try:
            pairs = headers.items(multi=True)
        except TypeError:
            pairs = headers.items()
    else:
        pairs = headers

    result: dict[str, str] = {}
    for raw_key, raw_val in pairs:
        key = raw_key.decode("utf-8", errors="replace") if isinstance(raw_key, bytes) else str(raw_key)
        val = raw_val.decode("utf-8", errors="replace") if isinstance(raw_val, bytes) else str(raw_val)
        if key in result:
            result[key] = f"{result[key]}, {val}"
        else:
            result[key] = val
    return result


def redact_headers(headers: Any) -> dict[str, str]:
    """Return a copy of headers with sensitive values replaced by REDACTED_VALUE."""
    normalized = normalize_headers(headers)
    redacted: dict[str, str] = {}
    for key, val in normalized.items():
        if key.strip().lower() in SENSITIVE_HEADERS:
            redacted[key] = REDACTED_VALUE
        else:
            redacted[key] = val
    return redacted


def redact_json_value(obj: Any) -> Any:
    """Recursively redact sensitive keys in parsed JSON structures."""
    if isinstance(obj, dict):
        redacted: dict[Any, Any] = {}
        for key, value in obj.items():
            if isinstance(key, str) and key.strip().lower() in SENSITIVE_BODY_KEYS:
                redacted[key] = REDACTED_VALUE
            else:
                redacted[key] = redact_json_value(value)
        return redacted
    if isinstance(obj, list):
        return [redact_json_value(item) for item in obj]
    return obj


def _get_content_type(headers: Mapping[str, str]) -> str:
    for key, val in headers.items():
        if key.lower() == "content-type":
            return val.split(";", 1)[0].strip().lower()
    return ""


def _is_binary_content_type(content_type: str) -> bool:
    if not content_type:
        return False
    if content_type in BINARY_CONTENT_TYPES:
        return True
    return any(content_type.startswith(prefix) for prefix in BINARY_CONTENT_TYPE_PREFIXES)


def format_body(
    raw_body: Optional[bytes | str],
    headers: Optional[Mapping[str, str]] = None,
    max_chars: int = MAX_BODY_CHARS,
) -> str:
    """Decode, redact sensitive JSON fields, detect binary payloads, and truncate large bodies."""
    if raw_body is None:
        return ""

    if isinstance(raw_body, bytes):
        if len(raw_body) == 0:
            return ""
        content_type = _get_content_type(headers or {})
        if _is_binary_content_type(content_type):
            return f"[binary {len(raw_body)} bytes]"
        try:
            text = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            return f"[binary {len(raw_body)} bytes]"
        if "\x00" in text:
            return f"[binary {len(raw_body)} bytes]"
    else:
        text = str(raw_body)
        if not text:
            return ""
        content_type = _get_content_type(headers or {})
        if _is_binary_content_type(content_type) or "\x00" in text:
            return f"[binary {len(text.encode('utf-8', errors='replace'))} bytes]"

    stripped = text.lstrip()
    looks_like_json = (
        "json" in content_type
        or stripped.startswith("{")
        or stripped.startswith("[")
    )
    if looks_like_json:
        try:
            parsed = json.loads(text)
            redacted = redact_json_value(parsed)
            text = json.dumps(redacted, ensure_ascii=False)
        except (ValueError, TypeError):
            pass

    if len(text) > max_chars:
        return text[:max_chars] + TRUNCATION_SUFFIX
    return text


def format_iso_time(timestamp_ms: int) -> str:
    """Format epoch milliseconds as UTC ISO-8601 with millisecond precision."""
    dt = datetime.fromtimestamp(timestamp_ms / 1000.0, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{timestamp_ms % 1000:03d}Z"


def build_curl(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: str = "",
) -> str:
    """Build a safe, copy-pasteable curl command using already-redacted headers and body."""
    parts = ["curl", "-X", (method or "GET").upper(), shlex.quote(url)]
    for key, val in headers.items():
        key_lower = key.strip().lower()
        if not key_lower or key_lower.startswith(":") or key_lower in CURL_SKIP_HEADERS:
            continue
        parts.extend(["-H", shlex.quote(f"{key}: {val}")])

    if body and not body.startswith("[binary "):
        parts.extend(["--data-raw", shlex.quote(body)])

    return " ".join(parts)


def _extract_body_bytes(message: Any) -> bytes | str:
    """Safely extract decompressed body bytes from a mitmproxy request/response."""
    try:
        content = getattr(message, "content", None)
        if content is not None:
            return content
    except ValueError:
        pass
    raw_content = getattr(message, "raw_content", None)
    return raw_content if raw_content is not None else b""


def build_event_from_flow(flow: Any, event_id: str, max_body_chars: int = MAX_BODY_CHARS) -> dict[str, Any]:
    """Convert a mitmproxy HTTPFlow (or duck-typed equivalent) into the JSONL event dict."""
    req = flow.request
    resp = getattr(flow, "response", None)
    err = getattr(flow, "error", None)

    start_ts = getattr(req, "timestamp_start", None)
    if start_ts is None:
        start_ts = time.time()
    timestamp_ms = int(round(float(start_ts) * 1000))

    end_ts = None
    if resp is not None:
        end_ts = getattr(resp, "timestamp_end", None) or getattr(resp, "timestamp_start", None)
    elif err is not None:
        end_ts = getattr(err, "timestamp", None)
    if end_ts is None:
        end_ts = getattr(req, "timestamp_end", None) or start_ts
    duration_ms = max(0, int(round((float(end_ts) - float(start_ts)) * 1000)))

    method = str(getattr(req, "method", "GET") or "GET").upper()
    url = str(getattr(req, "pretty_url", None) or getattr(req, "url", ""))
    host = str(getattr(req, "pretty_host", None) or getattr(req, "host", ""))
    path = str(getattr(req, "path", "/") or "/")

    raw_req_headers = normalize_headers(getattr(req, "headers", None))
    redacted_req_headers = redact_headers(raw_req_headers)
    req_raw_content = _extract_body_bytes(req)
    req_body = format_body(req_raw_content, raw_req_headers, max_chars=max_body_chars)

    status = 0
    redacted_resp_headers: dict[str, str] = {}
    resp_body = ""
    if resp is not None:
        status = int(getattr(resp, "status_code", 0) or 0)
        raw_resp_headers = normalize_headers(getattr(resp, "headers", None))
        redacted_resp_headers = redact_headers(raw_resp_headers)
        resp_raw_content = _extract_body_bytes(resp)
        resp_body = format_body(resp_raw_content, raw_resp_headers, max_chars=max_body_chars)

    error_msg = ""
    if err is not None:
        error_msg = str(getattr(err, "msg", None) or err)

    curl_cmd = build_curl(method, url, redacted_req_headers, req_body)

    return {
        "id": event_id,
        "timestamp_ms": timestamp_ms,
        "iso_time": format_iso_time(timestamp_ms),
        "method": method,
        "url": url,
        "host": host,
        "path": path,
        "status": status,
        "duration_ms": duration_ms,
        "request_headers": redacted_req_headers,
        "request_body": req_body,
        "response_headers": redacted_resp_headers,
        "response_body": resp_body,
        "curl": curl_cmd,
        "error": error_msg,
    }


class NetworkCaptureAddon:
    """mitmproxy addon that writes filtered, redacted HTTP/HTTPS flows to JSONL."""

    def __init__(
        self,
        output_path: Optional[str] = None,
        include_all: Optional[bool] = None,
        host_filter: Optional[Sequence[str]] = None,
        max_body_chars: int = MAX_BODY_CHARS,
    ) -> None:
        resolved_output = output_path or os.environ.get("NETWORK_EVENTS_PATH") or DEFAULT_OUTPUT_PATH
        self.output_path = Path(resolved_output)
        self.include_all = (
            include_all
            if include_all is not None
            else _is_truthy(os.environ.get("NETWORK_INCLUDE_ALL"))
        )
        self.host_filter: Tuple[str, ...] = (
            tuple(host_filter)
            if host_filter is not None
            else parse_host_filter(os.environ.get("NETWORK_HOST_FILTER"))
        )
        self.max_body_chars = max_body_chars
        self._counter = 0
        self._lock = threading.Lock()

    def load(self, loader: Any) -> None:
        """Register mitmproxy CLI option `network_output`."""
        loader.add_option(
            name="network_output",
            typespec=str,
            default="",
            help="Path to output JSONL file for captured network events.",
        )

    def configure(self, updated: set[str]) -> None:
        """Apply mitmproxy option updates when `network_output` is configured."""
        if "network_output" in updated and ctx is not None:
            opt_val = getattr(ctx.options, "network_output", "")
            if opt_val:
                self.output_path = Path(opt_val)

    def _next_id(self) -> str:
        self._counter += 1
        return f"req-{self._counter:04d}"

    def _record_flow(self, flow: Any) -> Optional[dict[str, Any]]:
        req = getattr(flow, "request", None)
        if req is None:
            return None

        host = str(getattr(req, "pretty_host", None) or getattr(req, "host", ""))
        if not should_capture_host(
            host,
            include_all=self.include_all,
            host_filter=self.host_filter,
        ):
            return None

        with self._lock:
            event_id = self._next_id()
            event = build_event_from_flow(flow, event_id, max_body_chars=self.max_body_chars)
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            with self.output_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
                fh.flush()
            return event

    def response(self, flow: Any) -> None:
        """mitmproxy hook called when a full HTTP response has been received."""
        self._record_flow(flow)

    def error(self, flow: Any) -> None:
        """mitmproxy hook called when an HTTP flow fails (timeout, DNS, TLS, etc.)."""
        self._record_flow(flow)


addons = [NetworkCaptureAddon()]
