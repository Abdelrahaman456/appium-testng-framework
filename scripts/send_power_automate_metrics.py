#!/usr/bin/env python3
"""
Post a flat, Power-Automate-friendly QA run summary JSON to a Power Automate
Premium HTTP Webhook trigger (for SharePoint Excel logging, Power BI dashboards,
and PROD incident alerting).

100% Python stdlib — reuses send_teams_report.build_run_report() so pass/fail/
skip/flaky counts always match the Microsoft Teams daily report identically.
Never fails the CI build if POWER_AUTOMATE_METRICS_URL is unset or unreachable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from send_teams_report import build_report_model  # noqa: E402


def build_metrics_payload(
    xml_path: Path,
    telemetry_path: Path,
    perf_path: Path,
    screenshots_dir: Path,
    videos_dir: Path,
    env_override: str = "",
) -> dict:
    report = build_report_model(
        xml_path=xml_path,
        telemetry_path=telemetry_path,
        perf_path=perf_path,
        screenshots_dir=screenshots_dir,
        videos_dir=videos_dir,
        env_override=env_override or None,
    )

    now_utc = datetime.now(timezone.utc)
    total = report.total
    passed = report.passed
    failed = report.failed
    skipped = report.skipped
    flaky = report.flaky
    pass_rate = round(float(report.pass_rate_pct), 1)

    failed_names = [
        f"{r.class_name.split('.')[-1]}.{r.method_name}" if r.class_name else r.method_name
        for r in report.failures
    ]
    failed_summary = ", ".join(failed_names[:15])
    if len(failed_names) > 15:
        failed_summary += f" (+{len(failed_names) - 15} more)"

    env_upper = (report.environment or env_override or os.environ.get("APP_ENV", "UAT")).upper()
    status = "PASSED" if failed == 0 and total > 0 else ("NO_TESTS" if total == 0 else "FAILED")

    return {
        "run_date": now_utc.strftime("%Y-%m-%d"),
        "timestamp_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "environment": env_upper,
        "app_version": report.app_version or os.environ.get("APP_VERSION", ""),
        "device_info": report.device_info or os.environ.get("DEVICE_INFO", ""),
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "flaky": flaky,
        "pass_rate_pct": pass_rate,
        "status": status,
        "run_url": report.run_url or os.environ.get("RUN_URL", ""),
        "commit_sha": report.commit_short or os.environ.get("GITHUB_SHA", "")[:7],
        "commit_message": (report.commit_message or os.environ.get("COMMIT_MESSAGE", ""))[:160],
        "failed_tests_summary": failed_summary,
    }


def post_payload(url: str, payload: dict, timeout: int = 20) -> int:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def main() -> int:
    parser = argparse.ArgumentParser(description="Send QA run metrics JSON to Power Automate HTTP trigger.")
    parser.add_argument("--xml", default="target/surefire-reports/testng-results.xml")
    parser.add_argument("--telemetry", default="target/teams-report/test-run-summary.json")
    parser.add_argument("--perf", default="target/perf-reports/performance-benchmark.md")
    parser.add_argument("--screenshots-dir", default="target/screenshots")
    parser.add_argument("--videos-dir", default="target/videos")
    parser.add_argument("--output", default="target/teams-report/power_automate_payload.json")
    parser.add_argument("--webhook-url", default="")
    parser.add_argument("--env", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    payload = build_metrics_payload(
        xml_path=Path(args.xml),
        telemetry_path=Path(args.telemetry),
        perf_path=Path(args.perf),
        screenshots_dir=Path(args.screenshots_dir),
        videos_dir=Path(args.videos_dir),
        env_override=args.env,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        f"[POWER AUTOMATE] Built payload ({payload['environment']} | "
        f"Pass={payload['passed']}/{payload['total']} {payload['pass_rate_pct']}% | "
        f"Fail={payload['failed']} Skip={payload['skipped']} Flaky={payload['flaky']}) -> {out_path}"
    )

    webhook_url = (args.webhook_url or os.environ.get("POWER_AUTOMATE_METRICS_URL", "")).strip()
    if args.dry_run:
        print("[POWER AUTOMATE] --dry-run active; skipping HTTP POST.")
        return 0
    if not webhook_url:
        print("[POWER AUTOMATE] POWER_AUTOMATE_METRICS_URL secret not set; skipping HTTP POST.")
        return 0

    try:
        status_code = post_payload(webhook_url, payload)
        print(f"[POWER AUTOMATE] Metrics delivered successfully (HTTP {status_code}).")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        print(f"[POWER AUTOMATE] Warning: HTTP {exc.code} posting metrics ({body}); continuing without failing CI.")
    except Exception as exc:
        print(f"[POWER AUTOMATE] Warning: failed to post metrics ({exc}); continuing without failing CI.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
