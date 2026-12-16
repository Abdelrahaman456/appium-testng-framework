#!/usr/bin/env python3
"""
Standalone Network Tab Report Builder for Tree Mobile Automation.

Reads captured network events JSONL (default: target/network-report/network_events.jsonl)
plus optional TestNG XML (default: target/surefire-reports/testng-results.xml) and emits:
  1. target/network-report/network_tab.html   — self-contained, zero-CDN Chrome-DevTools-style viewer
  2. target/network-report/network_summary.json — structured summary consumed by create_jira_bugs.py

Gracefully handles missing/empty inputs by emitting valid empty-state outputs and exiting 0.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shlex
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_INPUT_JSONL = Path("target/network-report/network_events.jsonl")
DEFAULT_TESTNG_XML = Path("target/surefire-reports/testng-results.xml")
DEFAULT_OUTPUT_HTML = Path("target/network-report/network_tab.html")
DEFAULT_OUTPUT_SUMMARY = Path("target/network-report/network_summary.json")
DEFAULT_SLOW_THRESHOLD_MS = 3000
DEFAULT_SNIPPET_MAX_LEN = 300

# Common timezone abbreviations occasionally emitted by TestNG/Java SimpleDateFormat
_TZ_ABBREV_OFFSETS: Dict[str, str] = {
    "UTC": "+00:00",
    "GMT": "+00:00",
    "Z": "+00:00",
    "AST": "+03:00",  # Arabia Standard Time (KSA)
    "KSA": "+03:00",
    "EET": "+02:00",
    "EEST": "+03:00",
    "CET": "+01:00",
    "CEST": "+02:00",
    "IST": "+05:30",
    "PST": "-08:00",
    "PDT": "-07:00",
    "EST": "-05:00",
    "EDT": "-04:00",
}


@dataclass(frozen=True)
class TestWindow:
    """Represents a TestNG test-method execution window in UTC epoch milliseconds."""

    name: str
    started_ms: int
    finished_ms: int
    status: str = ""
    class_name: str = ""

    @property
    def duration_ms(self) -> int:
        return max(0, self.finished_ms - self.started_ms)


def parse_iso_to_epoch_ms(raw: Optional[str]) -> Optional[int]:
    """Parse an ISO-8601 timestamp string into UTC epoch milliseconds (Python 3.10 safe)."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    # Handle trailing 'Z' (Python 3.10 datetime.fromisoformat does not accept 'Z')
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    else:
        # Handle trailing named timezone abbreviations like "2026-12-06T13:13:10 AST"
        parts = text.rsplit(" ", 1)
        if len(parts) == 2 and parts[1].upper() in _TZ_ABBREV_OFFSETS:
            text = parts[0] + _TZ_ABBREV_OFFSETS[parts[1].upper()]

    # Normalize compact numeric offsets like +0300 -> +03:00
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)

    # Normalize fractional seconds to at most 6 digits (Python 3.10 fromisoformat requirement)
    def _norm_frac(match: re.Match[str]) -> str:
        frac = match.group(1)
        if len(frac) <= 3:
            return "." + frac.ljust(3, "0")
        return "." + frac[:6].ljust(6, "0")

    text = re.sub(r"\.(\d+)", _norm_frac, text, count=1)

    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    else:
        parsed = parsed.astimezone(dt.timezone.utc)

    return int(round(parsed.timestamp() * 1000))


def epoch_ms_to_iso(timestamp_ms: int) -> str:
    """Format UTC epoch milliseconds into an ISO-8601 Z string."""
    seconds = timestamp_ms / 1000.0
    parsed = dt.datetime.fromtimestamp(seconds, tz=dt.timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}Z"


def parse_testng_windows(xml_path: Optional[Path]) -> List[TestWindow]:
    """Parse TestNG testng-results.xml and return non-config test-method execution windows."""
    if xml_path is None or not xml_path.is_file():
        return []

    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except (ET.ParseError, OSError) as exc:
        print(f"[network-report] Warning: could not parse TestNG XML {xml_path}: {exc}", file=sys.stderr)
        return []

    windows: List[TestWindow] = []
    # Walk class elements if present so we can capture class_name, or fall back to all test-method nodes
    seen_elements = set()

    for cls_el in root.iter("class"):
        class_name = (cls_el.attrib.get("name") or "").strip()
        for method_el in cls_el.findall("test-method"):
            seen_elements.add(id(method_el))
            window = _extract_test_window(method_el, class_name=class_name)
            if window is not None:
                windows.append(window)

    for method_el in root.iter("test-method"):
        if id(method_el) in seen_elements:
            continue
        window = _extract_test_window(method_el, class_name="")
        if window is not None:
            windows.append(window)

    windows.sort(key=lambda w: (w.started_ms, w.finished_ms))
    return windows


def _extract_test_window(method_el: ET.Element, class_name: str = "") -> Optional[TestWindow]:
    is_config = (method_el.attrib.get("is-config") or "false").strip().lower()
    if is_config == "true":
        return None

    name = (method_el.attrib.get("name") or "").strip()
    if not name:
        return None

    started_ms = parse_iso_to_epoch_ms(method_el.attrib.get("started-at"))
    finished_ms = parse_iso_to_epoch_ms(method_el.attrib.get("finished-at"))

    if started_ms is None:
        return None

    if finished_ms is None:
        raw_dur = method_el.attrib.get("duration-ms")
        try:
            dur = max(0, int(raw_dur)) if raw_dur is not None else 0
        except ValueError:
            dur = 0
        finished_ms = started_ms + dur

    if finished_ms < started_ms:
        finished_ms = started_ms

    status = (method_el.attrib.get("status") or "").strip()
    return TestWindow(
        name=name,
        started_ms=started_ms,
        finished_ms=finished_ms,
        status=status,
        class_name=class_name,
    )


def correlate_test_name(timestamp_ms: Optional[int], windows: List[TestWindow]) -> Optional[str]:
    """Return the TestNG test method name running at timestamp_ms, or None if unmatched."""
    if timestamp_ms is None or not windows:
        return None

    matches = [w for w in windows if w.started_ms <= timestamp_ms <= w.finished_ms]
    if not matches:
        return None

    # If overlapping windows exist, prefer the narrowest window (most specific), then latest start
    matches.sort(key=lambda w: (w.duration_ms, -w.started_ms))
    return matches[0].name


def _coerce_headers(raw: Any) -> Dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    result: Dict[str, str] = {}
    for k, v in raw.items():
        key = str(k)
        if isinstance(v, list):
            result[key] = ", ".join(str(item) for item in v)
        elif v is None:
            result[key] = ""
        else:
            result[key] = str(v)
    return result


def _coerce_body(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, (dict, list)):
        return json.dumps(raw, ensure_ascii=False)
    return str(raw)


def _synthesize_curl(method: str, url: str, headers: Dict[str, str], body: str) -> str:
    if not url:
        return ""
    parts = ["curl", "-X", shlex.quote(method or "GET")]
    for k, v in headers.items():
        parts.extend(["-H", shlex.quote(f"{k}: {v}")])
    if body:
        parts.extend(["--data-raw", shlex.quote(body)])
    parts.append(shlex.quote(url))
    return " ".join(parts)


def _normalize_event(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    url = str(raw.get("url") or "").strip()
    parsed_url = urllib.parse.urlsplit(url) if url else None

    host = str(raw.get("host") or "").strip()
    if not host and parsed_url is not None:
        host = parsed_url.netloc

    path = str(raw.get("path") or "").strip()
    if not path and parsed_url is not None:
        path = parsed_url.path or "/"
        if parsed_url.query:
            path = f"{path}?{parsed_url.query}"

    iso_time = str(raw.get("iso_time") or "").strip()
    raw_ts = raw.get("timestamp_ms")
    timestamp_ms: Optional[int] = None
    if raw_ts is not None and raw_ts != "":
        try:
            timestamp_ms = int(round(float(raw_ts)))
        except (TypeError, ValueError):
            timestamp_ms = None

    if timestamp_ms is None and iso_time:
        timestamp_ms = parse_iso_to_epoch_ms(iso_time)
    if not iso_time and timestamp_ms is not None:
        iso_time = epoch_ms_to_iso(timestamp_ms)

    method = str(raw.get("method") or "GET").strip().upper() or "GET"

    try:
        status = int(raw.get("status")) if raw.get("status") is not None else 0
    except (TypeError, ValueError):
        status = 0

    try:
        duration_ms = max(0, int(round(float(raw.get("duration_ms") or 0))))
    except (TypeError, ValueError):
        duration_ms = 0

    request_headers = _coerce_headers(raw.get("request_headers"))
    response_headers = _coerce_headers(raw.get("response_headers"))
    request_body = _coerce_body(raw.get("request_body"))
    response_body = _coerce_body(raw.get("response_body"))
    error = str(raw.get("error") or "").strip()

    curl = str(raw.get("curl") or "").strip()
    if not curl and url:
        curl = _synthesize_curl(method, url, request_headers, request_body)

    event_id = str(raw.get("id") or f"req-{index:04d}").strip() or f"req-{index:04d}"

    return {
        "id": event_id,
        "timestamp_ms": timestamp_ms,
        "iso_time": iso_time,
        "method": method,
        "url": url,
        "host": host,
        "path": path,
        "status": status,
        "duration_ms": duration_ms,
        "request_headers": request_headers,
        "request_body": request_body,
        "response_headers": response_headers,
        "response_body": response_body,
        "curl": curl,
        "error": error,
    }


def load_network_events(jsonl_path: Optional[Path]) -> List[Dict[str, Any]]:
    """Read and normalize network events from a JSONL file."""
    if jsonl_path is None or not jsonl_path.is_file():
        return []

    events: List[Dict[str, Any]] = []
    try:
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for line_num, line in enumerate(fh, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    print(
                        f"[network-report] Warning: skipping malformed JSONL line {line_num}: {exc}",
                        file=sys.stderr,
                    )
                    continue
                if not isinstance(parsed, dict):
                    continue
                events.append(_normalize_event(parsed, index=len(events) + 1))
    except OSError as exc:
        print(f"[network-report] Warning: could not read {jsonl_path}: {exc}", file=sys.stderr)
        return []

    return events


def is_error_event(event: Dict[str, Any]) -> bool:
    """Return True if the request is a 4xx/5xx HTTP error or transport-level failure."""
    status = int(event.get("status") or 0)
    error = str(event.get("error") or "").strip()
    return status >= 400 or bool(error)


def is_slow_event(event: Dict[str, Any], slow_threshold_ms: int = DEFAULT_SLOW_THRESHOLD_MS) -> bool:
    """Return True if the request duration exceeds slow_threshold_ms."""
    return int(event.get("duration_ms") or 0) > slow_threshold_ms


def make_response_snippet(event: Dict[str, Any], max_len: int = DEFAULT_SNIPPET_MAX_LEN) -> str:
    """Create a concise single-line snippet from response_body (or error fallback)."""
    body = str(event.get("response_body") or "").strip()
    source = body if body else str(event.get("error") or "").strip()
    if not source:
        return ""
    compact = re.sub(r"\s+", " ", source).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 3].rstrip() + "..."


def make_request_snippet(event: Dict[str, Any], max_len: int = DEFAULT_SNIPPET_MAX_LEN) -> str:
    """Create a concise single-line snippet from redacted request_body."""
    body = str(event.get("request_body") or "").strip()
    if not body:
        return ""
    compact = re.sub(r"\s+", " ", body).strip()
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 3].rstrip() + "..."


TRACE_HEADER_KEYS = (
    "x-request-id",
    "x-correlation-id",
    "x-trace-id",
    "request-id",
    "correlation-id",
    "traceparent",
)


def extract_request_id(event: Dict[str, Any]) -> str:
    """Extracts correlation/request trace ID from response or request headers."""
    for field in ("response_headers", "request_headers"):
        hdrs = event.get(field)
        if not isinstance(hdrs, dict):
            continue
        low_map = {str(k).lower(): str(v).strip() for k, v in hdrs.items() if v is not None}
        for key in TRACE_HEADER_KEYS:
            if low_map.get(key):
                return low_map[key][:80]
    return ""


def correlate_and_summarize(
    events: List[Dict[str, Any]],
    windows: List[TestWindow],
    slow_threshold_ms: int = DEFAULT_SLOW_THRESHOLD_MS,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Correlate events to TestNG windows and build the network_summary.json payload."""
    enriched: List[Dict[str, Any]] = []
    errors_by_test: Dict[str, List[Dict[str, Any]]] = {}
    unmatched_errors: List[Dict[str, Any]] = []

    error_count = 0
    slow_count = 0
    total_duration = 0

    for ev in events:
        test_name = correlate_test_name(ev.get("timestamp_ms"), windows)
        err_flag = is_error_event(ev)
        slow_flag = is_slow_event(ev, slow_threshold_ms=slow_threshold_ms)
        duration_ms = int(ev.get("duration_ms") or 0)

        total_duration += duration_ms
        if err_flag:
            error_count += 1
        if slow_flag:
            slow_count += 1

        enriched_ev = dict(ev)
        enriched_ev["test_name"] = test_name or ""
        enriched_ev["is_error"] = err_flag
        enriched_ev["is_slow"] = slow_flag
        enriched.append(enriched_ev)

        if err_flag:
            error_entry = {
                "method": ev["method"],
                "url": ev["url"],
                "status": ev["status"],
                "duration_ms": duration_ms,
                "request_snippet": make_request_snippet(ev),
                "response_snippet": make_response_snippet(ev),
                "request_id": extract_request_id(ev),
                "iso_time": ev["iso_time"],
            }
            if test_name:
                errors_by_test.setdefault(test_name, []).append(error_entry)
            else:
                unmatched_errors.append(error_entry)

    total_requests = len(enriched)
    avg_duration_ms = int(round(total_duration / total_requests)) if total_requests > 0 else 0

    summary: Dict[str, Any] = {
        "total_requests": total_requests,
        "error_requests": error_count,
        "slow_requests": slow_count,
        "avg_duration_ms": avg_duration_ms,
        "errors_by_test": errors_by_test,
        "unmatched_errors": unmatched_errors,
    }
    return enriched, summary


def safe_json_for_script(data: Any) -> str:
    """Serialize data to JSON that is completely safe to embed inside an HTML <script> tag."""
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_html_report(
    events: List[Dict[str, Any]],
    summary: Dict[str, Any],
    *,
    title: str = "Network Tab Capture Report",
    slow_threshold_ms: int = DEFAULT_SLOW_THRESHOLD_MS,
) -> str:
    """Render a 100% self-contained, zero-CDN Chrome-DevTools-style HTML report."""
    generated_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    safe_title = html.escape(title, quote=True)
    safe_generated = html.escape(generated_at, quote=True)

    embedded_payload = {
        "meta": {
            "title": title,
            "generated_at": generated_at,
            "slow_threshold_ms": slow_threshold_ms,
        },
        "summary": summary,
        "events": events,
    }
    payload_json = safe_json_for_script(embedded_payload)

    template = _HTML_TEMPLATE
    return (
        template.replace("__PAGE_TITLE__", safe_title)
        .replace("__GENERATED_AT__", safe_generated)
        .replace("__SLOW_THRESHOLD_MS__", str(slow_threshold_ms))
        .replace("__PAYLOAD_JSON__", payload_json)
    )


def build_network_report(
    input_jsonl: Path = DEFAULT_INPUT_JSONL,
    testng_xml: Optional[Path] = DEFAULT_TESTNG_XML,
    output_html: Path = DEFAULT_OUTPUT_HTML,
    output_summary: Path = DEFAULT_OUTPUT_SUMMARY,
    slow_threshold_ms: int = DEFAULT_SLOW_THRESHOLD_MS,
    title: str = "Network Tab Capture Report",
) -> Dict[str, Any]:
    """End-to-end builder: load inputs, correlate, and write HTML + JSON summary."""
    events = load_network_events(input_jsonl)
    windows = parse_testng_windows(testng_xml)
    enriched_events, summary = correlate_and_summarize(
        events, windows, slow_threshold_ms=slow_threshold_ms
    )

    output_summary.parent.mkdir(parents=True, exist_ok=True)
    output_summary.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    html_content = render_html_report(
        enriched_events,
        summary,
        title=title,
        slow_threshold_ms=slow_threshold_ms,
    )
    output_html.parent.mkdir(parents=True, exist_ok=True)
    output_html.write_text(html_content, encoding="utf-8")

    return summary


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build self-contained DevTools-style Network Tab HTML report and network_summary.json."
    )
    parser.add_argument(
        "--input",
        "--events",
        dest="input_jsonl",
        type=Path,
        default=DEFAULT_INPUT_JSONL,
        help=f"Path to captured network_events.jsonl (default: {DEFAULT_INPUT_JSONL})",
    )
    parser.add_argument(
        "--testng-xml",
        dest="testng_xml",
        type=Path,
        default=DEFAULT_TESTNG_XML,
        help=f"Optional path to TestNG testng-results.xml (default: {DEFAULT_TESTNG_XML})",
    )
    parser.add_argument(
        "--output-html",
        dest="output_html",
        type=Path,
        default=DEFAULT_OUTPUT_HTML,
        help=f"Output path for network_tab.html (default: {DEFAULT_OUTPUT_HTML})",
    )
    parser.add_argument(
        "--output-summary",
        dest="output_summary",
        type=Path,
        default=DEFAULT_OUTPUT_SUMMARY,
        help=f"Output path for network_summary.json (default: {DEFAULT_OUTPUT_SUMMARY})",
    )
    parser.add_argument(
        "--slow-threshold-ms",
        dest="slow_threshold_ms",
        type=int,
        default=DEFAULT_SLOW_THRESHOLD_MS,
        help=f"Latency threshold in ms to flag slow requests (default: {DEFAULT_SLOW_THRESHOLD_MS})",
    )
    parser.add_argument(
        "--title",
        dest="title",
        type=str,
        default="Network Tab Capture Report",
        help="Report header title",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    summary = build_network_report(
        input_jsonl=args.input_jsonl,
        testng_xml=args.testng_xml,
        output_html=args.output_html,
        output_summary=args.output_summary,
        slow_threshold_ms=args.slow_threshold_ms,
        title=args.title,
    )
    print(
        f"[network-report] Generated {args.output_html} and {args.output_summary} "
        f"(total={summary['total_requests']}, errors={summary['error_requests']}, "
        f"slow={summary['slow_requests']}, avg={summary['avg_duration_ms']}ms)"
    )
    return 0


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>__PAGE_TITLE__</title>
<style>
  :root {
    --bg: #0f1117;
    --bg-elevated: #161922;
    --bg-panel: #1b1f2b;
    --bg-hover: #232838;
    --bg-selected: #1f2d47;
    --border: #2a3040;
    --text: #e6eaf2;
    --text-muted: #8b94a7;
    --text-dim: #636c80;
    --accent: #4c8dff;
    --accent-soft: rgba(76, 141, 255, 0.16);
    --green: #22c55e;
    --green-soft: rgba(34, 197, 94, 0.16);
    --blue: #38bdf8;
    --blue-soft: rgba(56, 189, 248, 0.16);
    --amber: #f59e0b;
    --amber-soft: rgba(245, 158, 11, 0.18);
    --red: #ef4444;
    --red-soft: rgba(239, 68, 68, 0.18);
    --code-bg: #0b0d12;
    --shadow: 0 2px 10px rgba(0, 0, 0, 0.25);
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
  }

  [data-theme="light"] {
    --bg: #f4f6f9;
    --bg-elevated: #ffffff;
    --bg-panel: #f9fafc;
    --bg-hover: #eef2f7;
    --bg-selected: #e1ecff;
    --border: #d8dee9;
    --text: #151b26;
    --text-muted: #556075;
    --text-dim: #7b869c;
    --accent: #2563eb;
    --accent-soft: rgba(37, 99, 235, 0.12);
    --green: #15803d;
    --green-soft: rgba(21, 128, 61, 0.12);
    --blue: #0284c7;
    --blue-soft: rgba(2, 132, 199, 0.12);
    --amber: #b45309;
    --amber-soft: rgba(180, 83, 9, 0.14);
    --red: #dc2626;
    --red-soft: rgba(220, 38, 38, 0.12);
    --code-bg: #f1f4f8;
    --shadow: 0 2px 8px rgba(15, 23, 42, 0.06);
  }

  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 13px;
    line-height: 1.45;
  }

  .app {
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }

  /* Header */
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 12px 18px;
    background: var(--bg-elevated);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .header-left {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }
  .brand-dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--accent);
    box-shadow: 0 0 10px var(--accent);
    flex-shrink: 0;
  }
  .header-title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .header-meta {
    font-size: 11px;
    color: var(--text-muted);
  }
  .header-actions {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
  }

  .btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 6px 11px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--bg-panel);
    color: var(--text);
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition: background 0.12s, border-color 0.12s;
  }
  .btn:hover {
    background: var(--bg-hover);
    border-color: var(--accent);
  }
  .btn-primary {
    background: var(--accent);
    border-color: var(--accent);
    color: #ffffff;
  }
  .btn-primary:hover {
    filter: brightness(1.08);
    background: var(--accent);
  }

  /* KPI Strip */
  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(4, minmax(140px, 1fr));
    gap: 10px;
    padding: 10px 18px;
    background: var(--bg);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .kpi-card {
    background: var(--bg-elevated);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 14px;
    box-shadow: var(--shadow);
  }
  .kpi-label {
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
    margin-bottom: 4px;
  }
  .kpi-value {
    font-size: 20px;
    font-weight: 700;
    font-family: var(--mono);
  }
  .kpi-value.danger { color: var(--red); }
  .kpi-value.warn { color: var(--amber); }
  .kpi-value.ok { color: var(--green); }

  /* Toolbar / Filters */
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 8px 18px;
    background: var(--bg-elevated);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .search-input {
    flex: 1 1 240px;
    min-width: 180px;
    padding: 6px 10px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: 12px;
    outline: none;
  }
  .search-input:focus {
    border-color: var(--accent);
  }
  .pill-group {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-wrap: wrap;
  }
  .pill {
    padding: 5px 10px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--bg-panel);
    color: var(--text-muted);
    font-size: 11px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.12s;
  }
  .pill:hover {
    color: var(--text);
    border-color: var(--accent);
  }
  .pill.active {
    background: var(--accent-soft);
    border-color: var(--accent);
    color: var(--accent);
  }
  .test-select {
    padding: 5px 10px;
    border-radius: 6px;
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: 12px;
    max-width: 260px;
  }
  .match-count {
    margin-left: auto;
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--mono);
  }

  /* Split Pane */
  .workspace {
    display: flex;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }
  .table-pane {
    flex: 1 1 55%;
    min-width: 320px;
    overflow: auto;
    border-right: 1px solid var(--border);
    background: var(--bg);
  }
  .inspector-pane {
    flex: 0 0 45%;
    min-width: 340px;
    display: flex;
    flex-direction: column;
    background: var(--bg-elevated);
    overflow: hidden;
  }
  .inspector-pane.hidden {
    display: none;
  }

  /* Table */
  table.req-table {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
  }
  table.req-table thead th {
    position: sticky;
    top: 0;
    z-index: 2;
    background: var(--bg-panel);
    color: var(--text-muted);
    text-align: left;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
  }
  table.req-table tbody tr {
    border-bottom: 1px solid var(--border);
    cursor: pointer;
  }
  table.req-table tbody tr:hover {
    background: var(--bg-hover);
  }
  table.req-table tbody tr.selected {
    background: var(--bg-selected);
  }
  table.req-table tbody tr.row-error td:first-child {
    box-shadow: inset 3px 0 0 var(--red);
  }
  table.req-table td {
    padding: 7px 10px;
    vertical-align: middle;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .col-status { width: 76px; }
  .col-method { width: 72px; }
  .col-test { width: 170px; }
  .col-time { width: 90px; text-align: right; }

  /* Badges */
  .badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-family: var(--mono);
    font-size: 11px;
    font-weight: 700;
    text-align: center;
  }
  .badge-2xx { background: var(--green-soft); color: var(--green); }
  .badge-3xx { background: var(--blue-soft); color: var(--blue); }
  .badge-4xx { background: var(--amber-soft); color: var(--amber); }
  .badge-5xx { background: var(--red-soft); color: var(--red); }
  .badge-err { background: var(--red-soft); color: var(--red); }
  .badge-method {
    background: var(--bg-panel);
    border: 1px solid var(--border);
    color: var(--text);
    font-weight: 600;
  }
  .path-primary {
    font-family: var(--mono);
    font-size: 12px;
    color: var(--text);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .host-sub {
    font-size: 11px;
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .test-tag {
    display: inline-block;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    padding: 2px 7px;
    border-radius: 4px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 11px;
    font-family: var(--mono);
  }
  .test-tag.unmatched {
    background: var(--bg-panel);
    color: var(--text-dim);
  }
  .dur-cell {
    font-family: var(--mono);
    font-size: 12px;
    text-align: right;
  }
  .dur-slow {
    color: var(--amber);
    font-weight: 700;
  }

  /* Inspector */
  .inspector-header {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-panel);
    flex-shrink: 0;
  }
  .inspector-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
  }
  .inspector-url {
    font-family: var(--mono);
    font-size: 12px;
    word-break: break-all;
    color: var(--text);
    margin-bottom: 6px;
  }
  .inspector-sub {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-size: 11px;
    color: var(--text-muted);
    font-family: var(--mono);
  }
  .tabs {
    display: flex;
    align-items: center;
    gap: 2px;
    padding: 0 12px;
    background: var(--bg-panel);
    border-bottom: 1px solid var(--border);
    flex-shrink: 0;
  }
  .tab-btn {
    padding: 8px 12px;
    border: none;
    border-bottom: 2px solid transparent;
    background: transparent;
    color: var(--text-muted);
    font-size: 12px;
    font-weight: 600;
    cursor: pointer;
  }
  .tab-btn:hover { color: var(--text); }
  .tab-btn.active {
    color: var(--accent);
    border-bottom-color: var(--accent);
  }
  .inspector-body {
    flex: 1;
    overflow: auto;
    padding: 14px;
  }
  .error-banner {
    padding: 8px 10px;
    border-radius: 6px;
    background: var(--red-soft);
    border: 1px solid var(--red);
    color: var(--red);
    font-family: var(--mono);
    font-size: 12px;
    margin-bottom: 10px;
  }
  pre.code-block {
    margin: 0;
    padding: 12px;
    border-radius: 6px;
    background: var(--code-bg);
    border: 1px solid var(--border);
    font-family: var(--mono);
    font-size: 12px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-word;
    overflow-x: auto;
  }
  .kv-section {
    margin-bottom: 16px;
  }
  .kv-section h4 {
    margin: 0 0 8px 0;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }
  table.kv-table {
    width: 100%;
    border-collapse: collapse;
    font-family: var(--mono);
    font-size: 12px;
  }
  table.kv-table td {
    padding: 4px 8px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
    word-break: break-word;
  }
  table.kv-table td.kv-key {
    width: 36%;
    color: var(--accent);
    font-weight: 600;
  }

  /* Empty State */
  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: 56px 24px;
    text-align: center;
    color: var(--text-muted);
  }
  .empty-state h3 {
    margin: 0 0 8px 0;
    color: var(--text);
    font-size: 15px;
  }
  .empty-state p {
    margin: 0;
    max-width: 460px;
    font-size: 12px;
  }

  @media (max-width: 960px) {
    .kpi-strip { grid-template-columns: repeat(2, 1fr); }
    .workspace { flex-direction: column; }
    .table-pane { border-right: none; border-bottom: 1px solid var(--border); }
    .inspector-pane { flex: 0 0 50%; min-width: 0; }
  }
</style>
</head>
<body>
<div class="app">
  <header class="header">
    <div class="header-left">
      <span class="brand-dot"></span>
      <div>
        <h1 class="header-title">__PAGE_TITLE__</h1>
        <div class="header-meta">Generated __GENERATED_AT__ &middot; Slow threshold &gt;__SLOW_THRESHOLD_MS__ms</div>
      </div>
    </div>
    <div class="header-actions">
      <button class="btn" id="btnDownloadJson" type="button" title="Download captured events as JSON">Download JSON</button>
      <button class="btn" id="btnDownloadHar" type="button" title="Export captured events as HAR 1.2">Download HAR</button>
      <button class="btn" id="btnThemeToggle" type="button" title="Toggle Dark/Light theme">Light Mode</button>
    </div>
  </header>

  <section class="kpi-strip" aria-label="Network KPIs">
    <div class="kpi-card">
      <div class="kpi-label">Total Requests</div>
      <div class="kpi-value" id="kpiTotal">0</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">4xx / 5xx Errors</div>
      <div class="kpi-value" id="kpiErrors">0</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Slow (&gt;__SLOW_THRESHOLD_MS__ms)</div>
      <div class="kpi-value" id="kpiSlow">0</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Avg Latency</div>
      <div class="kpi-value" id="kpiAvg">0 ms</div>
    </div>
  </section>

  <section class="toolbar" aria-label="Filters">
    <input
      id="searchInput"
      class="search-input"
      type="search"
      placeholder="Search URL, method, status, test name, or response body..."
      autocomplete="off"
    />
    <div class="pill-group" id="filterPills">
      <button class="pill active" data-filter="all" type="button">All</button>
      <button class="pill" data-filter="errors" type="button">Errors 4xx/5xx</button>
      <button class="pill" data-filter="slow" type="button">Slow &gt;3s</button>
      <button class="pill" data-filter="POST" type="button">POST</button>
      <button class="pill" data-filter="GET" type="button">GET</button>
    </div>
    <select id="testFilter" class="test-select" aria-label="Filter by test name">
      <option value="__ALL__">All Tests</option>
    </select>
    <span class="match-count" id="matchCount">0 / 0</span>
  </section>

  <main class="workspace">
    <div class="table-pane" id="tablePane">
      <table class="req-table" id="reqTable">
        <thead>
          <tr>
            <th class="col-status">Status</th>
            <th class="col-method">Method</th>
            <th>Path / Host</th>
            <th class="col-test">Test</th>
            <th class="col-time">Duration</th>
          </tr>
        </thead>
        <tbody id="reqTbody"></tbody>
      </table>
      <div class="empty-state" id="emptyState" style="display:none;">
        <h3 id="emptyTitle">No Network Events Captured</h3>
        <p id="emptyDesc">No HTTP requests were recorded for this test run. If proxy capture is enabled, verify device proxy settings and network_events.jsonl output.</p>
      </div>
    </div>

    <aside class="inspector-pane hidden" id="inspectorPane" aria-label="Request Inspector">
      <div class="inspector-header">
        <div class="inspector-top">
          <div id="inspBadges"></div>
          <div style="display:flex;gap:6px;">
            <button class="btn btn-primary" id="btnCopyCurl" type="button">Copy cURL</button>
            <button class="btn" id="btnSavePng" type="button" title="Download PNG screenshot of this BE request for Jira">Save SC (PNG)</button>
            <button class="btn" id="btnCloseInspector" type="button" title="Close inspector">&times;</button>
          </div>
        </div>
        <div class="inspector-url" id="inspUrl"></div>
        <div class="inspector-sub" id="inspSub"></div>
      </div>
      <div class="tabs" id="inspectorTabs">
        <button class="tab-btn active" data-tab="response" type="button">Response</button>
        <button class="tab-btn" data-tab="request" type="button">Request</button>
        <button class="tab-btn" data-tab="headers" type="button">Headers</button>
        <button class="tab-btn" data-tab="curl" type="button">cURL</button>
      </div>
      <div class="inspector-body" id="inspectorBody"></div>
    </aside>
  </main>
</div>

<script id="network-report-data" type="application/json">__PAYLOAD_JSON__</script>
<script>
(function () {
  "use strict";

  const rawNode = document.getElementById("network-report-data");
  const DATA = JSON.parse(rawNode ? rawNode.textContent : '{"meta":{},"summary":{},"events":[]}');
  const EVENTS = Array.isArray(DATA.events) ? DATA.events : [];
  const SUMMARY = DATA.summary || {};
  const SLOW_MS = (DATA.meta && DATA.meta.slow_threshold_ms) || 3000;

  let activeFilter = "all";
  let activeTest = "__ALL__";
  let searchQuery = "";
  let selectedId = null;
  let activeTab = "response";

  const elKpiTotal = document.getElementById("kpiTotal");
  const elKpiErrors = document.getElementById("kpiErrors");
  const elKpiSlow = document.getElementById("kpiSlow");
  const elKpiAvg = document.getElementById("kpiAvg");
  const elSearch = document.getElementById("searchInput");
  const elPills = document.getElementById("filterPills");
  const elTestFilter = document.getElementById("testFilter");
  const elMatchCount = document.getElementById("matchCount");
  const elTbody = document.getElementById("reqTbody");
  const elTable = document.getElementById("reqTable");
  const elEmptyState = document.getElementById("emptyState");
  const elEmptyTitle = document.getElementById("emptyTitle");
  const elEmptyDesc = document.getElementById("emptyDesc");
  const elInspector = document.getElementById("inspectorPane");
  const elInspBadges = document.getElementById("inspBadges");
  const elInspUrl = document.getElementById("inspUrl");
  const elInspSub = document.getElementById("inspSub");
  const elInspTabs = document.getElementById("inspectorTabs");
  const elInspBody = document.getElementById("inspectorBody");
  const btnCopyCurl = document.getElementById("btnCopyCurl");
  const btnSavePng = document.getElementById("btnSavePng");
  const btnCloseInspector = document.getElementById("btnCloseInspector");
  const btnThemeToggle = document.getElementById("btnThemeToggle");
  const btnDownloadJson = document.getElementById("btnDownloadJson");
  const btnDownloadHar = document.getElementById("btnDownloadHar");

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function statusBadgeClass(status, hasError) {
    const code = Number(status) || 0;
    if (code >= 500) return "badge-5xx";
    if (code >= 400) return "badge-4xx";
    if (code >= 300) return "badge-3xx";
    if (code >= 200) return "badge-2xx";
    return hasError ? "badge-err" : "badge-3xx";
  }

  function prettyFormatBody(text) {
    if (!text) return "";
    const trimmed = String(text).trim();
    if (!trimmed) return "";
    if ((trimmed.startsWith("{") && trimmed.endsWith("}")) || (trimmed.startsWith("[") && trimmed.endsWith("]"))) {
      try {
        return JSON.stringify(JSON.parse(trimmed), null, 2);
      } catch (_) {
        return trimmed;
      }
    }
    return trimmed;
  }

  function initKpis() {
    const total = Number(SUMMARY.total_requests || EVENTS.length || 0);
    const errors = Number(SUMMARY.error_requests || 0);
    const slow = Number(SUMMARY.slow_requests || 0);
    const avg = Number(SUMMARY.avg_duration_ms || 0);

    elKpiTotal.textContent = String(total);
    elKpiErrors.textContent = String(errors);
    elKpiErrors.classList.toggle("danger", errors > 0);
    elKpiErrors.classList.toggle("ok", errors === 0 && total > 0);

    elKpiSlow.textContent = String(slow);
    elKpiSlow.classList.toggle("warn", slow > 0);

    elKpiAvg.textContent = avg + " ms";
  }

  function initTestDropdown() {
    const testNames = new Set();
    let hasUnmatched = false;
    EVENTS.forEach(function (ev) {
      if (ev.test_name) {
        testNames.add(ev.test_name);
      } else {
        hasUnmatched = true;
      }
    });
    Array.from(testNames).sort().forEach(function (name) {
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      elTestFilter.appendChild(opt);
    });
    if (hasUnmatched && EVENTS.length > 0) {
      const opt = document.createElement("option");
      opt.value = "__UNMATCHED__";
      opt.textContent = "Unmatched (outside TestNG window)";
      elTestFilter.appendChild(opt);
    }
  }

  function getFilteredEvents() {
    const q = searchQuery.trim().toLowerCase();
    return EVENTS.filter(function (ev) {
      if (activeFilter === "errors" && !ev.is_error) return false;
      if (activeFilter === "slow" && !ev.is_slow) return false;
      if (activeFilter === "POST" && ev.method !== "POST") return false;
      if (activeFilter === "GET" && ev.method !== "GET") return false;

      if (activeTest === "__UNMATCHED__") {
        if (ev.test_name) return false;
      } else if (activeTest !== "__ALL__") {
        if (ev.test_name !== activeTest) return false;
      }

      if (q) {
        const hay = [
          ev.url,
          ev.host,
          ev.path,
          ev.method,
          String(ev.status),
          ev.test_name,
          ev.response_body,
          ev.request_body,
          ev.error
        ].join("\n").toLowerCase();
        if (hay.indexOf(q) === -1) return false;
      }
      return true;
    });
  }

  function renderTable() {
    const filtered = getFilteredEvents();
    elMatchCount.textContent = filtered.length + " / " + EVENTS.length;

    if (EVENTS.length === 0) {
      elTable.style.display = "none";
      elEmptyState.style.display = "flex";
      elEmptyTitle.textContent = "No Network Events Captured";
      elEmptyDesc.textContent = "No HTTP requests were recorded for this run. Summary JSON and HTML were still generated cleanly.";
      return;
    }

    if (filtered.length === 0) {
      elTable.style.display = "none";
      elEmptyState.style.display = "flex";
      elEmptyTitle.textContent = "No Matching Requests";
      elEmptyDesc.textContent = "Try clearing your search query, status pill, or test dropdown filter.";
      return;
    }

    elTable.style.display = "table";
    elEmptyState.style.display = "none";

    const rowsHtml = filtered.map(function (ev) {
      const isSelected = ev.id === selectedId;
      const rowClasses = [];
      if (isSelected) rowClasses.push("selected");
      if (ev.is_error) rowClasses.push("row-error");
      const badgeCls = statusBadgeClass(ev.status, Boolean(ev.error));
      const statusLabel = ev.status ? String(ev.status) : "ERR";
      const testHtml = ev.test_name
        ? '<span class="test-tag" title="' + escapeHtml(ev.test_name) + '">' + escapeHtml(ev.test_name) + "</span>"
        : '<span class="test-tag unmatched">Unmatched</span>';
      const durCls = ev.is_slow ? "dur-cell dur-slow" : "dur-cell";

      return (
        '<tr data-id="' + escapeHtml(ev.id) + '" class="' + rowClasses.join(" ") + '">' +
        '<td><span class="badge ' + badgeCls + '">' + escapeHtml(statusLabel) + "</span></td>" +
        '<td><span class="badge badge-method">' + escapeHtml(ev.method) + "</span></td>" +
        '<td title="' + escapeHtml(ev.url) + '">' +
          '<div class="path-primary">' + escapeHtml(ev.path || ev.url || "/") + "</div>" +
          '<div class="host-sub">' + escapeHtml(ev.host || "") + "</div>" +
        "</td>" +
        "<td>" + testHtml + "</td>" +
        '<td class="' + durCls + '">' + escapeHtml(String(ev.duration_ms)) + " ms</td>" +
        "</tr>"
      );
    }).join("");

    elTbody.innerHTML = rowsHtml;
  }

  function findEventById(id) {
    for (let i = 0; i < EVENTS.length; i++) {
      if (EVENTS[i].id === id) return EVENTS[i];
    }
    return null;
  }

  function renderKvTable(obj) {
    const entries = Object.entries(obj || {});
    if (entries.length === 0) {
      return '<div style="color:var(--text-muted);font-size:12px;">None</div>';
    }
    const rows = entries.map(function (pair) {
      return (
        "<tr>" +
        '<td class="kv-key">' + escapeHtml(pair[0]) + "</td>" +
        "<td>" + escapeHtml(pair[1]) + "</td>" +
        "</tr>"
      );
    }).join("");
    return '<table class="kv-table"><tbody>' + rows + "</tbody></table>";
  }

  function renderInspector() {
    const ev = findEventById(selectedId);
    if (!ev) {
      elInspector.classList.add("hidden");
      return;
    }
    elInspector.classList.remove("hidden");

    const badgeCls = statusBadgeClass(ev.status, Boolean(ev.error));
    const statusLabel = ev.status ? String(ev.status) : "ERR";
    elInspBadges.innerHTML =
      '<span class="badge ' + badgeCls + '">' + escapeHtml(statusLabel) + "</span> " +
      '<span class="badge badge-method">' + escapeHtml(ev.method) + "</span>";
    elInspUrl.textContent = ev.url || "(no url)";
    elInspSub.innerHTML =
      "<span>Duration: " + escapeHtml(String(ev.duration_ms)) + " ms</span>" +
      "<span>Time: " + escapeHtml(ev.iso_time || "—") + "</span>" +
      "<span>Test: " + escapeHtml(ev.test_name || "Unmatched") + "</span>";

    let bodyHtml = "";
    if (ev.error) {
      bodyHtml += '<div class="error-banner">Error: ' + escapeHtml(ev.error) + "</div>";
    }

    if (activeTab === "response") {
      const formatted = prettyFormatBody(ev.response_body);
      bodyHtml += formatted
        ? '<pre class="code-block">' + escapeHtml(formatted) + "</pre>"
        : '<div style="color:var(--text-muted);">No response body captured.</div>';
    } else if (activeTab === "request") {
      const formatted = prettyFormatBody(ev.request_body);
      bodyHtml += formatted
        ? '<pre class="code-block">' + escapeHtml(formatted) + "</pre>"
        : '<div style="color:var(--text-muted);">No request body captured.</div>';
    } else if (activeTab === "headers") {
      const general = {
        "Request URL": ev.url || "",
        "Request Method": ev.method || "",
        "Status Code": ev.status ? String(ev.status) : "ERR",
        "Duration": ev.duration_ms + " ms",
        "Timestamp": ev.iso_time || "",
        "Correlated Test": ev.test_name || "Unmatched"
      };
      bodyHtml +=
        '<div class="kv-section"><h4>General</h4>' + renderKvTable(general) + "</div>" +
        '<div class="kv-section"><h4>Response Headers</h4>' + renderKvTable(ev.response_headers) + "</div>" +
        '<div class="kv-section"><h4>Request Headers</h4>' + renderKvTable(ev.request_headers) + "</div>";
    } else if (activeTab === "curl") {
      const cmd = ev.curl || "(no cURL available)";
      bodyHtml += '<pre class="code-block">' + escapeHtml(cmd) + "</pre>";
    }

    elInspBody.innerHTML = bodyHtml;
  }

  function copyTextToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () {
        fallbackCopy(text);
      });
    }
    fallbackCopy(text);
    return Promise.resolve();
  }

  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (_) {}
    document.body.removeChild(ta);
  }

  function triggerDownload(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function buildHarPayload() {
    const entries = EVENTS.map(function (ev) {
      const reqHeaders = Object.entries(ev.request_headers || {}).map(function (p) {
        return { name: p[0], value: p[1] };
      });
      const resHeaders = Object.entries(ev.response_headers || {}).map(function (p) {
        return { name: p[0], value: p[1] };
      });
      const contentType = (ev.response_headers && (ev.response_headers["content-type"] || ev.response_headers["Content-Type"])) || "application/json";
      return {
        startedDateTime: ev.iso_time || new Date().toISOString(),
        time: ev.duration_ms || 0,
        comment: ev.test_name ? "Test: " + ev.test_name : "",
        request: {
          method: ev.method || "GET",
          url: ev.url || "",
          httpVersion: "HTTP/1.1",
          cookies: [],
          headers: reqHeaders,
          queryString: [],
          headersSize: -1,
          bodySize: (ev.request_body || "").length,
          postData: ev.request_body ? { mimeType: "application/json", text: ev.request_body } : undefined
        },
        response: {
          status: ev.status || 0,
          statusText: ev.error || "",
          httpVersion: "HTTP/1.1",
          cookies: [],
          headers: resHeaders,
          content: {
            size: (ev.response_body || "").length,
            mimeType: contentType,
            text: ev.response_body || ""
          },
          redirectURL: "",
          headersSize: -1,
          bodySize: (ev.response_body || "").length
        },
        cache: {},
        timings: { send: 0, wait: ev.duration_ms || 0, receive: 0 }
      };
    });

    return {
      log: {
        version: "1.2",
        creator: { name: "Tree Mobile Automation Network Tab", version: "1.0" },
        entries: entries
      }
    };
  }

  // Event listeners
  elSearch.addEventListener("input", function (e) {
    searchQuery = e.target.value || "";
    renderTable();
  });

  elPills.addEventListener("click", function (e) {
    const btn = e.target.closest(".pill");
    if (!btn) return;
    activeFilter = btn.getAttribute("data-filter") || "all";
    elPills.querySelectorAll(".pill").forEach(function (el) {
      el.classList.toggle("active", el === btn);
    });
    renderTable();
  });

  elTestFilter.addEventListener("change", function (e) {
    activeTest = e.target.value || "__ALL__";
    renderTable();
  });

  elTbody.addEventListener("click", function (e) {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    selectedId = tr.getAttribute("data-id");
    renderTable();
    renderInspector();
  });

  elInspTabs.addEventListener("click", function (e) {
    const btn = e.target.closest(".tab-btn");
    if (!btn) return;
    activeTab = btn.getAttribute("data-tab") || "response";
    elInspTabs.querySelectorAll(".tab-btn").forEach(function (el) {
      el.classList.toggle("active", el === btn);
    });
    renderInspector();
  });

  btnCloseInspector.addEventListener("click", function () {
    selectedId = null;
    renderTable();
    renderInspector();
  });

  btnCopyCurl.addEventListener("click", function () {
    const ev = findEventById(selectedId);
    if (!ev || !ev.curl) return;
    copyTextToClipboard(ev.curl).then(function () {
      const orig = btnCopyCurl.textContent;
      btnCopyCurl.textContent = "Copied!";
      setTimeout(function () { btnCopyCurl.textContent = orig; }, 1400);
    });
  });

  if (btnSavePng) {
    btnSavePng.addEventListener("click", function () {
      const ev = findEventById(selectedId);
      if (!ev) return;
      const wrapLines = function (txt, maxChars, maxLines) {
        const out = [];
        String(txt || "").split(/\r?\n/).forEach(function (raw) {
          if (!raw) { out.push(""); return; }
          for (let i = 0; i < raw.length; i += maxChars) {
            out.push(raw.slice(i, i + maxChars));
          }
        });
        return out.slice(0, maxLines);
      };
      const fmtBody = function (body) {
        if (!body) return "(empty)";
        try { return JSON.stringify(JSON.parse(body), null, 2); } catch (e) { return String(body); }
      };
      const reqLines = wrapLines(fmtBody(ev.request_body), 96, 10);
      const respLines = wrapLines(fmtBody(ev.response_body), 96, 16);
      const w = 1080;
      const lineH = 19;
      const h = 190 + (reqLines.length + respLines.length) * lineH + 90;
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#0f172a";
      ctx.fillRect(0, 0, w, h);
      const isErr = (ev.status >= 400 || ev.status === 0);
      ctx.fillStyle = isErr ? "#ef4444" : "#22c55e";
      ctx.fillRect(0, 0, w, 6);
      ctx.fillStyle = "#1e293b";
      ctx.fillRect(0, 6, w, 92);
      ctx.fillStyle = "#f8fafc";
      ctx.font = "bold 20px Consolas, Menlo, monospace";
      ctx.fillText((isErr ? "BACKEND API ERROR (BE)" : "BACKEND API CAPTURE") + "  |  HTTP " + ev.status + "  |  " + ev.duration_ms + " ms", 24, 38);
      ctx.fillStyle = "#94a3b8";
      ctx.font = "14px Consolas, Menlo, monospace";
      ctx.fillText("Test: " + (ev.test_name || "Unmatched") + "   •   " + (ev.iso_time || ""), 24, 72);
      ctx.fillStyle = "#60a5fa";
      ctx.font = "bold 15px Consolas, Menlo, monospace";
      ctx.fillText(String(ev.method || "GET") + "  " + String(ev.url || "").slice(0, 102), 24, 128);
      let y = 160;
      ctx.fillStyle = "#94a3b8";
      ctx.font = "bold 13px Consolas, Menlo, monospace";
      ctx.fillText("REQUEST BODY:", 24, y);
      y += 20;
      ctx.fillStyle = "#cbd5e1";
      ctx.font = "13px Consolas, Menlo, monospace";
      reqLines.forEach(function (l) { ctx.fillText(l, 28, y); y += lineH; });
      y += 18;
      ctx.fillStyle = "#94a3b8";
      ctx.font = "bold 13px Consolas, Menlo, monospace";
      ctx.fillText("RESPONSE BODY:", 24, y);
      y += 20;
      ctx.fillStyle = isErr ? "#fca5a5" : "#bbf7d0";
      ctx.font = "13px Consolas, Menlo, monospace";
      respLines.forEach(function (l) { ctx.fillText(l, 28, y); y += lineH; });
      const a = document.createElement("a");
      a.download = "network_" + String(ev.method || "REQ").toLowerCase() + "_" + ev.status + "_" + (ev.id || "capture") + ".png";
      a.href = canvas.toDataURL("image/png");
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    });
  }

  btnThemeToggle.addEventListener("click", function () {
    const htmlEl = document.documentElement;
    const next = htmlEl.getAttribute("data-theme") === "dark" ? "light" : "dark";
    htmlEl.setAttribute("data-theme", next);
    btnThemeToggle.textContent = next === "dark" ? "Light Mode" : "Dark Mode";
  });

  btnDownloadJson.addEventListener("click", function () {
    triggerDownload("network_events.json", JSON.stringify(DATA, null, 2), "application/json");
  });

  btnDownloadHar.addEventListener("click", function () {
    triggerDownload("network_capture.har", JSON.stringify(buildHarPayload(), null, 2), "application/json");
  });

  initKpis();
  initTestDropdown();
  renderTable();
  if (EVENTS.length > 0) {
    selectedId = EVENTS[0].id;
    renderTable();
    renderInspector();
  }
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
