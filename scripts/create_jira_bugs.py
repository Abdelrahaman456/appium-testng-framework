#!/usr/bin/env python3
"""
Automatic Jira Cloud Bug Creator & Deduplicator for Tree Mobile Automation.

Reads the same triaged failure model used by scripts/send_teams_report.py and,
for every non-infrastructure FAILED test:
  1. Searches Jira Cloud (REST API v3 /search/jql) for an existing open Bug
     matching label `auto-mobile-<method_name>` in the target project (e.g. UITEST).
  2. If an open Bug already exists -> adds a reproduction comment with run/commit
     metadata (no duplicate tickets).
  3. If no open Bug exists -> creates a new Bug assigned to the configured
     owner (default: Abdulaziz Banaemah / abanaemah@tree.com.sa) with required
     UITEST custom fields (Environment, Product, BugType) and attaches the
     failure screenshot (.png) if present.
  4. Writes target/teams-report/jira-links.json for downstream reporting.

Configuration via environment variables (GitHub Actions Secrets):
  JIRA_BASE_URL          e.g. https://treeda.atlassian.net
  JIRA_EMAIL             Atlassian account email
  JIRA_API_TOKEN         Atlassian API token (NEVER commit to git)
  JIRA_PROJECT_KEY       default: UITEST
  JIRA_ASSIGNEE_QUERY    default: abanaemah@tree.com.sa
  JIRA_ASSIGNEE_ID       optional explicit Jira accountId fallback
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import sys
import urllib.error
import xml.etree.ElementTree as ET
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from send_teams_report import (  # noqa: E402
    ReportModel,
    UnifiedTestResult,
    build_report_model,
    format_duration,
)
from render_network_screenshot import render_be_error_screenshot  # noqa: E402

# UITEST Jira Cloud required custom field option IDs (verified via createmeta)
ENV_OPTION_IDS = {
    "dev": "10129",
    "uat": "10130",
    "pre-prod": "10879",
    "preprod": "10879",
    "staging": "10879",
    "prod": "10131",
}

PRODUCT_OPTION_IDS = {
    "motor": "10602",
    "travel": "10607",
    "home": "10605",
    "pet": "10608",
    "income": "10604",
    "malpractice": "11215",
    "domestic": "10606",
    "sme": "10603",
    "general": "10601",
}

BUGTYPE_OPTION_IDS = {
    "ui": "10632",          # UI | UX
    "business": "10633",    # Business
    "functional": "10634",  # Functional
    "translation": "10635", # Translation
}

SEVERITY_TO_PRIORITY = {
    "Critical": "Highest",
    "High": "High",
    "Medium-High": "Medium",
    "Medium": "Medium",
}

DEFAULT_ASSIGNEE_QUERY = "abanaemah@tree.com.sa"
DEFAULT_ASSIGNEE_ACCOUNT_ID = "712020:a4130249-21ae-45e6-a4b4-04781a6940e6"
DEFAULT_NETWORK_SUMMARY_PATH = "target/network-report/network_summary.json"
MAX_FAILED_API_CALLS_PER_TICKET = 5

INFRA_ERROR_SIGNATURES = (
    "could not find a connected android device",
    "can't find service: settings",
    "instrumentation process is not running",
    "cannot be proxied to uiautomator2 server",
    "socket hang up",
    "sessionnotcreatedexception",
    "nosuchsessionexception",
    "invalid session id",
    'because "this.driver" is null',
    "device offline",
    "econnrefused",
)


SCRIPT_TIMEOUT_EXCEPTIONS = (
    "timeoutexception",
    "nosuchelementexception",
    "staleelementreferenceexception",
)

SCRIPT_TIMEOUT_SIGNATURES = (
    "expected condition failed:",
    "no visible element found for locator:",
)


def is_payment_confirmation_failure(failure: UnifiedTestResult) -> bool:
    msg = ((failure.triage.clean_message if failure.triage else "") or "").lower()
    return "policy confirmation screen was not reached" in msg


def is_unverified_script_timeout(
    failure: UnifiedTestResult,
    on_screen_errors: Optional[List[str]] = None,
    failed_api_calls: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """
    True for raw locator/UI timeouts that have NO confirmed on-screen app error
    and NO 4xx/5xx Backend API error. These stay in Teams/ExtentReport for QA
    review instead of creating noisy false-positive Jira tickets for developers.
    """
    if on_screen_errors or failed_api_calls:
        return False
    triage = failure.triage
    if not triage:
        return False
    exc = (triage.exception_class or "").strip().lower()
    msg = (triage.clean_message or "").strip().lower()
    if any(sig in exc for sig in SCRIPT_TIMEOUT_EXCEPTIONS):
        return True
    if any(sig in msg for sig in SCRIPT_TIMEOUT_SIGNATURES):
        return True
    return False


def make_dedup_label(method_name: str, env_name: str = "uat", failure: Optional[UnifiedTestResult] = None) -> str:
    env_key = (env_name or "uat").strip().lower()
    is_prod = env_key in ("prod", "production")
    if failure is not None and is_payment_confirmation_failure(failure):
        return "auto-mobile-prod-payment-policy-confirmation" if is_prod else "auto-mobile-uat-payment-policy-confirmation"
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", (method_name or "unknown").strip())
    cleaned = cleaned.strip("_") or "unknown"
    if is_prod:
        return f"auto-mobile-prod-{cleaned[:47]}"
    return f"auto-mobile-{cleaned[:52]}"


def is_infrastructure_failure(failure: UnifiedTestResult) -> bool:
    triage = failure.triage
    if not triage:
        return False
    combined = " ".join(
        [
            triage.exception_class or "",
            triage.clean_message or "",
            triage.failing_location or "",
        ]
    ).lower()
    return any(sig in combined for sig in INFRA_ERROR_SIGNATURES)


def map_environment_option_id(env_name: str) -> str:
    key = (env_name or "uat").strip().lower()
    return ENV_OPTION_IDS.get(key, ENV_OPTION_IDS["uat"])


def map_product_option_id(suite_name: str, class_name: str, method_name: str) -> str:
    blob = f"{suite_name} {class_name} {method_name}".lower()
    if "motor" in blob:
        return PRODUCT_OPTION_IDS["motor"]
    if "travel" in blob:
        return PRODUCT_OPTION_IDS["travel"]
    if "home" in blob:
        return PRODUCT_OPTION_IDS["home"]
    if "pet" in blob:
        return PRODUCT_OPTION_IDS["pet"]
    if "income" in blob:
        return PRODUCT_OPTION_IDS["income"]
    if "malpractice" in blob:
        return PRODUCT_OPTION_IDS["malpractice"]
    if "domestic" in blob:
        return PRODUCT_OPTION_IDS["domestic"]
    if "sme" in blob:
        return PRODUCT_OPTION_IDS["sme"]
    return PRODUCT_OPTION_IDS["general"]


def map_bugtype_option_id(failure: UnifiedTestResult) -> str:
    blob = f"{failure.suite_name} {failure.method_name} {failure.triage.category if failure.triage else ''}".lower()
    if "localization" in blob or "arabic" in blob or "rtl" in blob or "translation" in blob:
        return BUGTYPE_OPTION_IDS["translation"]
    if "locator" in blob or "element not found" in blob or "ui" in blob:
        return BUGTYPE_OPTION_IDS["ui"]
    return BUGTYPE_OPTION_IDS["functional"]


def _adf_paragraph(text: str, bold_prefix: str = "") -> Dict[str, Any]:
    content: List[Dict[str, Any]] = []
    if bold_prefix:
        content.append({"type": "text", "text": bold_prefix, "marks": [{"type": "strong"}]})
    if text:
        content.append({"type": "text", "text": text})
    if not content:
        content.append({"type": "text", "text": " "})
    return {"type": "paragraph", "content": content}


def _adf_link_paragraph(label: str, url: str) -> Dict[str, Any]:
    return {
        "type": "paragraph",
        "content": [
            {"type": "text", "text": f"{label}: ", "marks": [{"type": "strong"}]},
            {"type": "text", "text": url, "marks": [{"type": "link", "attrs": {"href": url}}]},
        ],
    }


def find_failure_screenshot(failure: UnifiedTestResult, screenshots_dir: Path) -> Optional[Path]:
    if failure.screenshot_file:
        direct = Path(failure.screenshot_file)
        if direct.is_file():
            return direct
        in_dir = screenshots_dir / direct.name
        if in_dir.is_file():
            return in_dir
    if screenshots_dir.is_dir() and failure.method_name:
        matches = sorted(
            screenshots_dir.glob(f"{failure.method_name}_*.png"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0]
    return None


def load_network_summary(summary_path: Optional[Path]) -> Dict[str, Any]:
    if summary_path is None or not summary_path.is_file():
        return {}
    try:
        raw = summary_path.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"[JIRA] Warning: could not parse network summary at {summary_path}: {exc}")
        return {}


def get_failed_api_calls_for_test(
    network_summary: Optional[Dict[str, Any]],
    method_name: str,
    limit: int = MAX_FAILED_API_CALLS_PER_TICKET,
) -> List[Dict[str, Any]]:
    if not network_summary or not method_name:
        return []
    errors_by_test = network_summary.get("errors_by_test")
    if not isinstance(errors_by_test, dict):
        return []
    entries = errors_by_test.get(method_name)
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)][:limit]


def format_failed_api_call(entry: Dict[str, Any]) -> str:
    method = str(entry.get("method") or "GET").strip().upper()
    url = str(entry.get("url") or "").strip()
    status = entry.get("status")
    status_str = str(status) if status is not None else "ERR"
    duration_ms = entry.get("duration_ms")
    dur_str = f"{duration_ms}ms" if duration_ms is not None else "n/a"
    snippet = re.sub(r"\s+", " ", str(entry.get("response_snippet") or "")).strip()
    if len(snippet) > 200:
        snippet = snippet[:197].rstrip() + "..."
    line = f"{method} {url} -> HTTP {status_str} ({dur_str})"
    if snippet:
        line += f" | {snippet}"
    return line


def find_failure_dom_xml(failure: UnifiedTestResult, screenshots_dir: Path) -> Optional[Path]:
    if failure.dom_xml_file:
        direct = Path(failure.dom_xml_file)
        if direct.is_file():
            return direct
        in_dir = screenshots_dir / direct.name
        if in_dir.is_file():
            return in_dir
    if screenshots_dir.is_dir() and failure.method_name:
        matches = sorted(
            screenshots_dir.glob(f"{failure.method_name}_*.xml"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if matches:
            return matches[0]
    return None


ON_SCREEN_ERROR_PATTERNS = (
    "please verify",
    "try again",
    "something went wrong",
    "invalid",
    "incorrect",
    "failed",
    "error",
    "unable to",
    "could not",
    "cannot",
    "not found",
    "not eligible",
    "expired",
    "declined",
    "unavailable",
    "rejected",
    "mismatch",
    "already exists",
    "network",
    "timed out",
    "timeout",
    "oops",
)

ON_SCREEN_ERROR_NOISE = (
    "send again",
    "resend",
    "error_outline",
    "com.android",
    "sa.com.tree",
)


def extract_on_screen_errors_from_dom(dom_xml_path: Optional[Path], limit: int = 3) -> List[str]:
    """Extracts human-readable error/validation banners visible in the failure UI XML dump."""
    if dom_xml_path is None or not dom_xml_path.is_file():
        return []
    try:
        raw = dom_xml_path.read_text(encoding="utf-8", errors="ignore")
        start = raw.find("<?xml")
        if start == -1:
            start = raw.find("<hierarchy")
        if start == -1:
            return []
        root = ET.fromstring(raw[start:])
    except Exception:
        return []

    found: List[str] = []
    seen_low = set()
    for node in root.iter("node"):
        for attr in ("text", "content-desc"):
            val = re.sub(r"\s+", " ", (node.attrib.get(attr) or "")).strip()
            if not val or len(val) < 8 or len(val) > 220:
                continue
            low = val.lower()
            if any(noise in low for noise in ON_SCREEN_ERROR_NOISE):
                continue
            if any(pat in low for pat in ON_SCREEN_ERROR_PATTERNS):
                if low not in seen_low:
                    seen_low.add(low)
                    found.append(val)
                    if len(found) >= limit:
                        return found
    return found


def human_product_name(suite_name: str, class_name: str, method_name: str) -> str:
    blob = f"{suite_name} {class_name} {method_name}".lower()
    mapping = [
        ("motor", "Motor Insurance"),
        ("travel", "Travel Insurance"),
        ("home", "Home Insurance"),
        ("pet", "Pet Insurance"),
        ("income", "Income Protection"),
        ("malpractice", "Medical Malpractice"),
        ("domestic", "Domestic Worker"),
        ("individualhealth", "Individual Health"),
        ("individual health", "Individual Health"),
        ("familyhealth", "Family Health"),
        ("family health", "Family Health"),
        ("sme", "SME Insurance"),
        ("claim", "Claims"),
        ("auth", "Auth & Profile"),
        ("support", "Support & Localization"),
        ("localization", "Support & Localization"),
        ("negative", "Validation"),
        ("payment", "Payment"),
    ]
    for key, label in mapping:
        if key in blob:
            return label
    cleaned = re.sub(r"\s*Product\s*Test\s*$", "", suite_name or "", flags=re.IGNORECASE).strip()
    return cleaned or "Mobile App"


def human_scenario_title(failure: UnifiedTestResult) -> str:
    desc = (failure.description or "").strip()
    method = (failure.method_name or "UnknownScenario").strip()
    # Prefer a rich TestNG description over a raw Java method name
    if desc and len(desc) >= 18 and not desc.startswith("test"):
        return desc

    # Convert e.g. testMotorFlow5_PromoCodeAppliedAndCheckout -> Motor Flow 5 - Promo Code Applied And Checkout
    stripped = re.sub(r"^test", "", method)
    parts = [p for p in stripped.split("_") if p]
    human_parts = []
    for part in parts:
        spaced = re.sub(r"([a-z])([A-Z0-9])", r"\1 \2", part)
        spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
        human_parts.append(spaced.strip())
    joined = " — ".join(human_parts) if human_parts else method
    if desc and len(desc) < 18 and desc.lower() not in joined.lower():
        return f"{desc}: {joined}"
    return joined


def load_env_test_data(env_name: str, product_label: str) -> List[str]:
    """Reads approved QA test data from config/uat.properties or config/prod.properties."""
    repo_root = Path(__file__).resolve().parent.parent
    is_prod = (env_name or "").strip().lower() in ("prod", "production")
    cfg_file = repo_root / "src" / "test" / "resources" / "config" / ("prod.properties" if is_prod else "uat.properties")
    if not cfg_file.is_file():
        return []
    props: Dict[str, str] = {}
    try:
        for line in cfg_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            props[k.strip()] = v.strip()
    except Exception:
        return []

    items: List[str] = []
    nid = props.get("default.national.id") or props.get("default.seller.id")
    if nid:
        items.append(f"National ID: {nid}")
    if props.get("default.phone"):
        items.append(f"Phone: {props['default.phone']}")
    if props.get("default.otp"):
        items.append(f"OTP: {props['default.otp']}")
    if props.get("default.dob.month") and props.get("default.dob.year"):
        items.append(f"DOB: {props['default.dob.month']}/{props['default.dob.year']}")
    elif not is_prod:
        items.append("DOB Year: 1998")
    if "motor" in (product_label or "").lower():
        if props.get("default.sequence.number"):
            items.append(f"Sequence No: {props['default.sequence.number']}")
        if props.get("default.custom.card"):
            items.append(f"Custom Card: {props['default.custom.card']}")
    return items


def clean_repro_steps(failure: UnifiedTestResult, env_name: str, product_label: str) -> List[str]:
    """Turns raw TestListener logs into concise user-facing Steps to Reproduce."""
    raw_steps = [s.strip() for s in (failure.last_steps or []) if s and s.strip()]
    cleaned: List[str] = []
    noise_prefixes = ("[PERF", "[WARN", "[DEBUG", "[INFO", "Retry #", "DriverManager", "UiAutomator")
    for s in raw_steps:
        if any(s.startswith(p) for p in noise_prefixes):
            continue
        s = re.sub(r"^\[STEP\]\s*", "", s, flags=re.IGNORECASE).strip()
        s = re.sub(r"^Step\s*\d+\s*[:.-]\s*", "", s, flags=re.IGNORECASE).strip()
        if not s:
            continue
        if len(s) > 180:
            s = s[:177].rstrip() + "..."
        if not cleaned or cleaned[-1] != s:
            cleaned.append(s)

    if cleaned:
        return [f"Open Tree app ({env_name}) and go to {product_label}."] + cleaned[-9:]

    last_step = (failure.triage.last_step if failure.triage else "") or ""
    if last_step and not last_step.startswith("[PERF"):
        return [
            f"Open Tree app ({env_name}) and go to {product_label}.",
            f"Execute scenario '{human_scenario_title(failure)}' up to: {last_step}.",
        ]
    return [
        f"Open Tree app ({env_name}) and go to {product_label}.",
        f"Complete the '{human_scenario_title(failure)}' user flow with the test data above.",
    ]


def humanize_failure_reason(
    failure: UnifiedTestResult,
    on_screen_errors: Optional[List[str]] = None,
) -> str:
    """Translates raw Appium/TestNG exceptions into plain English for Mobile/BE developers."""
    if on_screen_errors:
        return f'App showed error on screen: "{on_screen_errors[0]}"'

    triage = failure.triage
    raw_msg = ((triage.clean_message if triage else "") or "").strip()
    exc = ((triage.exception_class if triage else "") or "").strip()

    # Strip TestNG "expected [true] but found [false]" boilerplate while preserving the real message
    cleaned = re.sub(
        r"\s*expected\s*\[[^\]]+\]\s*but\s*found\s*\[[^\]]+\]\s*$",
        "",
        raw_msg,
        flags=re.IGNORECASE,
    ).strip()

    # Translate Selenium/Appium TimeoutException
    if "expected condition failed" in raw_msg.lower() or "timeoutexception" in exc.lower():
        # Try to extract a readable locator label (e.g. text='Pay now' or accessibilityId: Checkout)
        m_hint = re.search(
            r"(?:text|content-desc|accessibilityId|contains\([^,]+,\s*)['\"]([^'\"]{2,60})['\"]",
            raw_msg,
            flags=re.IGNORECASE,
        )
        if m_hint:
            return f"Expected UI element '{m_hint.group(1)}' did not appear on screen within timeout."
        last_step = (triage.last_step if triage else "") or ""
        if last_step and not last_step.startswith("[PERF"):
            return f"App did not advance to the next expected screen after '{last_step}' (timed out waiting for UI)."
        return "App did not load the next expected screen or button in time (screen timed out)."

    if "nosuchelementexception" in exc.lower() or "staleelementreferenceexception" in exc.lower():
        return "Expected button or screen element was not visible on screen during the flow."

    if cleaned:
        first_line = cleaned.splitlines()[0].strip()
        if len(first_line) > 200:
            first_line = first_line[:197].rstrip() + "..."
        return first_line

    return "The user flow did not reach the expected next screen."


def build_expected_result(failure: UnifiedTestResult, product_label: str) -> str:
    scenario = human_scenario_title(failure)
    low = f"{scenario} {failure.method_name}".lower()
    if "negative" in low or "invalid" in low:
        return f"The app should display the appropriate validation error message for '{scenario}' without crashing or getting stuck."
    if "quote" in low or "prod" in low:
        return f"The '{scenario}' flow in {product_label} should load the quote/plan options smoothly without errors."
    if "checkout" in low or "promo" in low:
        return f"The '{scenario}' flow in {product_label} should open the Checkout screen cleanly with valid pricing."
    if "claim" in low:
        return f"The '{scenario}' flow in {product_label} should load the expected Claims screen/validation smoothly."
    return f"The '{scenario}' flow in {product_label} should complete smoothly without errors and reach the expected confirmation screen."


def build_bug_description_intro(
    model: ReportModel,
    product_label: str,
    scenario: str,
    human_actual: str,
) -> str:
    return (
        f"During automated QA testing of {product_label} ({scenario}) on {model.environment} "
        f"(App {model.app_version}), the user flow did not complete as expected. {human_actual}"
    )


def build_description_adf(
    model: ReportModel,
    failure: UnifiedTestResult,
    screenshot_name: str = "",
    failed_api_calls: Optional[List[Dict[str, Any]]] = None,
    on_screen_errors: Optional[List[str]] = None,
    network_screenshot_name: str = "",
) -> Dict[str, Any]:
    triage = failure.triage
    product_label = human_product_name(failure.suite_name, failure.class_name, failure.method_name)
    scenario = human_scenario_title(failure)
    human_actual = humanize_failure_reason(failure, on_screen_errors=on_screen_errors)
    expected_text = build_expected_result(failure, product_label)
    repro_steps = clean_repro_steps(failure, model.environment, product_label)
    test_data = load_env_test_data(model.environment, product_label)
    intro_text = build_bug_description_intro(model, product_label, scenario, human_actual)

    blocks: List[Dict[str, Any]] = [
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Description"}],
        },
        _adf_paragraph(intro_text),
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Environment & Test Data"}],
        },
        _adf_paragraph(f"{product_label} — {scenario}", "Product / Flow: "),
        _adf_paragraph(f"{model.environment} | App Build: {model.app_version} | Device: {model.device_info}", "Environment: "),
        _adf_paragraph(
            f"{triage.severity if triage else 'High'} | Type: {triage.category if triage else 'Functional'} | "
            f"Run Time: {model.timestamp_ksa}",
            "Severity & Time: ",
        ),
    ]

    if test_data:
        blocks.append(_adf_paragraph(" | ".join(test_data), "Test Data Used: "))

    blocks.append(
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Steps to Reproduce"}],
        }
    )
    blocks.append(
        {
            "type": "orderedList",
            "content": [
                {
                    "type": "listItem",
                    "content": [_adf_paragraph(step)],
                }
                for step in repro_steps
            ],
        }
    )

    blocks.append(
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Expected Result"}],
        }
    )
    blocks.append(_adf_paragraph(expected_text))

    blocks.append(
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Actual Result"}],
        }
    )
    blocks.append(_adf_paragraph(human_actual))
    if on_screen_errors:
        blocks.append(_adf_paragraph(" | ".join(f'"{e}"' for e in on_screen_errors), "Visible Error Text on Screen: "))

    api_calls = [c for c in (failed_api_calls or []) if isinstance(c, dict)][:MAX_FAILED_API_CALLS_PER_TICKET]
    if api_calls:
        blocks.append(
            {
                "type": "heading",
                "attrs": {"level": 3},
                "content": [{"type": "text", "text": "Failed Backend API Calls"}],
            }
        )
        blocks.append(
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [_adf_paragraph(format_failed_api_call(call))],
                    }
                    for call in api_calls
                ],
            }
        )

    blocks.append(
        {
            "type": "heading",
            "attrs": {"level": 3},
            "content": [{"type": "text", "text": "Attachments & Technical Reference"}],
        }
    )
    if screenshot_name:
        blocks.append(_adf_paragraph(f"Attached to this ticket: {screenshot_name}", "Failure Screenshot (UI): "))
    if network_screenshot_name:
        blocks.append(_adf_paragraph(f"Attached to this ticket: {network_screenshot_name}", "Backend Network Tab Screenshot (BE): "))
    if model.run_url:
        blocks.append(_adf_link_paragraph("GitHub Actions Run", model.run_url))
    if model.commit_url:
        blocks.append(_adf_link_paragraph("Commit", model.commit_url))

    short_class = failure.class_name.split(".")[-1] if failure.class_name else ""
    auto_filter = f"{short_class}#{failure.method_name}" if short_class else failure.method_name
    tech_lines = [
        f"Test: {failure.class_name}#{failure.method_name} (Duration: {format_duration(failure.duration_ms)}, Retries: {failure.retries})",
        f"Automated-Test-Filter: {auto_filter}",
        f"Error: [{triage.exception_class if triage else 'Error'}] {triage.clean_message if triage else 'Test failed'}",
    ]
    if triage and triage.failing_location:
        tech_lines.append(f"Location: {triage.failing_location}")
    blocks.append(
        {
            "type": "codeBlock",
            "attrs": {"language": "text"},
            "content": [{"type": "text", "text": "\n".join(tech_lines)}],
        }
    )
    return {"type": "doc", "version": 1, "content": blocks}


def build_comment_adf(
    model: ReportModel,
    failure: UnifiedTestResult,
    failed_api_calls: Optional[List[Dict[str, Any]]] = None,
    on_screen_errors: Optional[List[str]] = None,
) -> Dict[str, Any]:
    human_actual = humanize_failure_reason(failure, on_screen_errors=on_screen_errors)
    blocks: List[Dict[str, Any]] = [
        _adf_paragraph(
            f"Still reproducing on {model.environment} (App {model.app_version}, {model.device_info}) "
            f"at {model.timestamp_ksa}.",
            "[QA Recurrence Update] ",
        ),
        _adf_paragraph(human_actual, "Actual Result: "),
    ]
    api_calls = [c for c in (failed_api_calls or []) if isinstance(c, dict)][:MAX_FAILED_API_CALLS_PER_TICKET]
    if api_calls:
        primary = format_failed_api_call(api_calls[0])
        suffix = f" (+{len(api_calls) - 1} more)" if len(api_calls) > 1 else ""
        blocks.append(_adf_paragraph(f"{primary}{suffix}", "Failed Backend API Calls: "))
    if model.run_url:
        blocks.append(_adf_link_paragraph("GitHub Actions Run", model.run_url))
    return {"type": "doc", "version": 1, "content": blocks}


def build_fixed_comment_adf(model: ReportModel, method_name: str) -> Dict[str, Any]:
    blocks: List[Dict[str, Any]] = [
        _adf_paragraph(
            f"Test `{method_name}` passed on {model.environment} (App {model.app_version}, {model.device_info}) "
            f"at {model.timestamp_ksa}. Auto-closing this ticket as verified fixed.",
            "[QA Auto-Verified FIXED] ",
        ),
    ]
    if model.run_url:
        blocks.append(_adf_link_paragraph("GitHub Actions Run", model.run_url))
    return {"type": "doc", "version": 1, "content": blocks}


def build_issue_payload(
    model: ReportModel,
    failure: UnifiedTestResult,
    project_key: str,
    assignee_account_id: Optional[str],
    screenshot_name: str = "",
    failed_api_calls: Optional[List[Dict[str, Any]]] = None,
    on_screen_errors: Optional[List[str]] = None,
    network_screenshot_name: str = "",
) -> Dict[str, Any]:
    triage = failure.triage
    severity = triage.severity if triage else "High"
    is_prod_env = (model.environment or "").strip().lower() in ("prod", "production")
    priority_name = "Highest" if is_prod_env else SEVERITY_TO_PRIORITY.get(severity, "High")

    product_label = human_product_name(failure.suite_name, failure.class_name, failure.method_name)
    scenario = human_scenario_title(failure)
    short_reason = humanize_failure_reason(failure, on_screen_errors=on_screen_errors).splitlines()[0].strip()
    if len(short_reason) > 105:
        short_reason = short_reason[:102].rstrip() + "..."

    has_be_errors = bool([c for c in (failed_api_calls or []) if isinstance(c, dict)])
    if is_payment_confirmation_failure(failure):
        summary = f"[{model.environment}][{'BE - ' if has_be_errors else ''}Payment] Policy Confirmation screen not reached after Moyasar 3DS"
    elif has_be_errors:
        primary_api = [c for c in (failed_api_calls or []) if isinstance(c, dict)][0]
        api_status = primary_api.get("status")
        api_path = urllib.parse.urlparse(str(primary_api.get("url") or "")).path or str(primary_api.get("url") or "")
        summary = f"[{model.environment}][BE - {product_label}] {scenario} — HTTP {api_status} on {api_path}"
    else:
        summary = f"[{model.environment}][{product_label}] {scenario} — {short_reason}"
    if len(summary) > 250:
        summary = summary[:247].rstrip() + "..."

    dedup_label = make_dedup_label(failure.method_name, model.environment, failure=failure)
    labels = [
        "mobile-automation",
        (model.environment or "uat").lower(),
        dedup_label,
    ]
    if has_be_errors:
        labels.append("backend-api-error")
    fields: Dict[str, Any] = {
        "project": {"key": project_key},
        "issuetype": {"name": "Bug"},
        "summary": summary,
        "description": build_description_adf(
            model,
            failure,
            screenshot_name=screenshot_name,
            failed_api_calls=failed_api_calls,
            on_screen_errors=on_screen_errors,
            network_screenshot_name=network_screenshot_name,
        ),
        "priority": {"name": priority_name},
        "labels": labels,
        # UITEST required custom fields
        "customfield_10082": [{"id": map_environment_option_id(model.environment)}],
        "customfield_10517": {"id": map_product_option_id(failure.suite_name, failure.class_name, failure.method_name)},
        "customfield_10582": {"id": map_bugtype_option_id(failure)},
    }
    if assignee_account_id:
        fields["assignee"] = {"accountId": assignee_account_id}
    return {"fields": fields}


class JiraClient:
    def __init__(self, base_url: str, email: str, api_token: str) -> None:
        parsed = urllib.parse.urlparse(base_url.strip())
        if parsed.scheme and parsed.netloc:
            self.base_url = f"{parsed.scheme}://{parsed.netloc}"
        else:
            self.base_url = base_url.strip().rstrip("/")
        raw = f"{email.strip()}:{api_token.strip()}".encode("utf-8")
        self.auth_header = "Basic " + base64.b64encode(raw).decode("ascii")

    def verify_auth(self) -> None:
        try:
            me = self._request_json("GET", "/rest/api/3/myself")
            print(f"[JIRA] Authenticated as: {me.get('displayName', 'unknown')} ({me.get('emailAddress', 'unknown')}) on {self.base_url}")
        except Exception as exc:
            print(f"[JIRA] AUTH CHECK FAILED on {self.base_url}: {exc}", file=sys.stderr)
            print("[JIRA] Hint: Verify JIRA_EMAIL and JIRA_API_TOKEN GitHub Secrets belong to the same Atlassian account with access to project UITEST.", file=sys.stderr)

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = 30,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": self.auth_header,
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as err:
            err_body = ""
            try:
                err_body = err.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass
            raise RuntimeError(f"Jira {method} {path} HTTP {err.code}: {err_body}") from err

    def resolve_assignee_account_id(self, project_key: str, query: str, fallback_id: str = "") -> Optional[str]:
        if query:
            qs = urllib.parse.urlencode({"project": project_key, "query": query})
            try:
                users = self._request_json("GET", f"/rest/api/3/user/assignable/search?{qs}")
                if isinstance(users, list) and users:
                    return users[0].get("accountId") or (fallback_id or None)
            except Exception as exc:
                print(f"[JIRA] Warning: assignee lookup for '{query}' failed ({exc}); using fallback.")
        return fallback_id or None

    def find_open_issue_by_label(self, project_key: str, label: str) -> Optional[str]:
        jql = f'project = "{project_key}" AND labels = "{label}" AND statusCategory != Done ORDER BY created DESC'
        resp = self._request_json(
            "POST",
            "/rest/api/3/search/jql",
            {"jql": jql, "maxResults": 1, "fields": ["key", "status"]},
        )
        issues = resp.get("issues") or []
        if issues:
            return issues[0].get("key")
        return None

    def create_issue(self, payload: Dict[str, Any]) -> str:
        resp = self._request_json("POST", "/rest/api/3/issue", payload)
        key = resp.get("key")
        if not key:
            raise RuntimeError(f"Jira create_issue returned no key: {resp}")
        return key

    def update_issue(self, issue_key: str, summary: str, description_adf: Dict[str, Any]) -> None:
        self._request_json(
            "PUT",
            f"/rest/api/3/issue/{issue_key}",
            {"fields": {"summary": summary, "description": description_adf}},
        )

    def add_comment(self, issue_key: str, body_adf: Dict[str, Any]) -> None:
        self._request_json("POST", f"/rest/api/3/issue/{issue_key}/comment", {"body": body_adf})

    def close_issue(self, issue_key: str) -> Optional[str]:
        resp = self._request_json("GET", f"/rest/api/3/issue/{issue_key}/transitions")
        transitions = resp.get("transitions") or []
        chosen = None
        preferred_names = ("done", "closed", "close", "resolved", "resolve", "fixed")
        for pref in preferred_names:
            for tr in transitions:
                name = str(tr.get("name") or "").strip().lower()
                if name == pref:
                    chosen = tr
                    break
            if chosen:
                break
        if not chosen:
            for tr in transitions:
                cat = str(((tr.get("to") or {}).get("statusCategory") or {}).get("key") or "").lower()
                if cat == "done":
                    chosen = tr
                    break
        if not chosen:
            return None
        self._request_json(
            "POST",
            f"/rest/api/3/issue/{issue_key}/transitions",
            {"transition": {"id": str(chosen["id"])}},
        )
        return str(chosen.get("name") or chosen["id"])

    def attach_file(self, issue_key: str, file_path: Path) -> None:
        if not file_path.is_file():
            return
        boundary = f"----JiraBoundary{uuid.uuid4().hex}"
        mime_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        file_bytes = file_path.read_bytes()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        url = f"{self.base_url}/rest/api/3/issue/{issue_key}/attachments"
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": self.auth_header,
                "X-Atlassian-Token": "no-check",
                "Accept": "application/json",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
        except Exception as exc:
            print(f"[JIRA] Warning: failed to attach {file_path.name} to {issue_key}: {exc}")


def sync_failures_to_jira(
    model: ReportModel,
    screenshots_dir: Path,
    output_path: Path,
    base_url: str,
    email: str,
    api_token: str,
    project_key: str,
    assignee_query: str,
    assignee_fallback_id: str = DEFAULT_ASSIGNEE_ACCOUNT_ID,
    dry_run: bool = False,
    include_infra: bool = False,
    include_timeouts: bool = False,
    max_tickets: int = 20,
    network_summary_path: Optional[Path] = None,
) -> Tuple[int, int, int]:
    """Returns (created_count, commented_count, skipped_infra_count)."""
    created = 0
    commented = 0
    skipped_infra = 0
    links: Dict[str, Dict[str, str]] = {}
    synced_labels: Dict[str, Dict[str, str]] = {}

    passed_methods = [m for m in (getattr(model, "passed_methods", None) or []) if m]
    if not model.failures and not passed_methods:
        print("[JIRA] No failed or passed tests to sync.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(links, indent=2), encoding="utf-8")
        return (0, 0, 0)

    network_summary = load_network_summary(network_summary_path)

    client = None if dry_run else JiraClient(base_url, email, api_token)
    assignee_id = assignee_fallback_id
    if client is not None:
        client.verify_auth()
        assignee_id = client.resolve_assignee_account_id(project_key, assignee_query, assignee_fallback_id)

    processed = 0
    for failure in model.failures:
        if not include_infra and is_infrastructure_failure(failure):
            skipped_infra += 1
            print(f"[JIRA] Skipping CI/emulator infra failure: {failure.method_name}")
            continue

        dedup_label = make_dedup_label(failure.method_name, model.environment, failure=failure)
        shot_path = find_failure_screenshot(failure, screenshots_dir)
        dom_path = find_failure_dom_xml(failure, screenshots_dir)
        on_screen_errors = extract_on_screen_errors_from_dom(dom_path)
        failed_api_calls = get_failed_api_calls_for_test(network_summary, failure.method_name)

        if not include_timeouts and is_unverified_script_timeout(
            failure,
            on_screen_errors=on_screen_errors,
            failed_api_calls=failed_api_calls,
        ):
            skipped_infra += 1
            print(f"[JIRA] Skipping unverified timeout/locator failure (QA review in Teams only): {failure.method_name}")
            continue

        # Collapse duplicate shared-root-cause tickets (e.g. UAT Moyasar Policy Confirmation) in the same run
        if dedup_label in synced_labels:
            links[failure.method_name] = synced_labels[dedup_label]
            print(f"[JIRA] Consolidated {failure.method_name} under existing run ticket {synced_labels[dedup_label]['key']} ({dedup_label})")
            continue

        if processed >= max_tickets:
            print(f"[JIRA] Reached max ticket cap ({max_tickets}); skipping remaining failures.")
            break
        processed += 1

        net_shot_path: Optional[Path] = None
        if failed_api_calls:
            safe_method = re.sub(r"[^A-Za-z0-9_-]+", "_", failure.method_name or "unknown").strip("_")[:60]
            net_shot_dir = (network_summary_path.parent if network_summary_path else output_path.parent)
            net_shot_path = render_be_error_screenshot(
                test_name=failure.method_name,
                product=human_product_name(failure.suite_name, failure.class_name, failure.method_name),
                env_name=model.environment,
                app_version=model.app_version,
                failed_api_calls=failed_api_calls,
                output_path=net_shot_dir / f"network_error_{safe_method}.png",
            )

        payload = build_issue_payload(
            model,
            failure,
            project_key,
            assignee_id,
            screenshot_name=shot_path.name if shot_path else "",
            failed_api_calls=failed_api_calls,
            on_screen_errors=on_screen_errors,
            network_screenshot_name=net_shot_path.name if net_shot_path else "",
        )

        if dry_run:
            print(f"[JIRA][DRY-RUN] Would sync {failure.method_name} -> project={project_key} label={dedup_label} assignee={assignee_id} screenshot={shot_path.name if shot_path else 'none'} failed_apis={len(failed_api_calls)} on_screen_errors={len(on_screen_errors)} summary={payload['fields']['summary']}")
            link_entry = {
                "key": f"{project_key}-DRYRUN",
                "url": f"{base_url.rstrip('/')}/browse/{project_key}-DRYRUN",
                "action": "dry-run",
            }
            links[failure.method_name] = link_entry
            synced_labels[dedup_label] = link_entry
            created += 1
            continue

        assert client is not None
        try:
            existing_key = client.find_open_issue_by_label(project_key, dedup_label)
            if existing_key:
                try:
                    client.update_issue(
                        existing_key,
                        payload["fields"]["summary"],
                        payload["fields"]["description"],
                    )
                except Exception as upd_exc:
                    print(f"[JIRA] Warning: could not refresh summary/description on {existing_key}: {upd_exc}")
                client.add_comment(
                    existing_key,
                    build_comment_adf(
                        model,
                        failure,
                        failed_api_calls=failed_api_calls,
                        on_screen_errors=on_screen_errors,
                    ),
                )
                issue_key = existing_key
                action = "commented"
                commented += 1
                print(f"[JIRA] Updated existing open bug {issue_key} for {failure.method_name}")
            else:
                issue_key = client.create_issue(payload)
                action = "created"
                created += 1
                print(f"[JIRA] Created new bug {issue_key} for {failure.method_name} (assigned to {assignee_id})")

            if shot_path is not None and shot_path.is_file():
                client.attach_file(issue_key, shot_path)
                print(f"[JIRA] Attached screenshot {shot_path.name} to {issue_key}")
            if net_shot_path is not None and net_shot_path.is_file():
                client.attach_file(issue_key, net_shot_path)
                print(f"[JIRA] Attached BE network screenshot {net_shot_path.name} to {issue_key}")

            link_entry = {
                "key": issue_key,
                "url": f"{base_url.rstrip('/')}/browse/{issue_key}",
                "action": action,
            }
            links[failure.method_name] = link_entry
            synced_labels[dedup_label] = link_entry
        except Exception as exc:
            print(f"[JIRA] Warning: failed to sync {failure.method_name}: {exc}", file=sys.stderr)

    # Auto-close open Jira bugs whose tests PASSED in this run
    closed = 0
    failed_method_names = {f.method_name for f in model.failures}
    seen_passed: set[str] = set()
    for method_name in passed_methods:
        if method_name in failed_method_names or method_name in seen_passed:
            continue
        seen_passed.add(method_name)
        dedup_label = make_dedup_label(method_name, model.environment)
        if dry_run:
            continue
        assert client is not None
        try:
            existing_key = client.find_open_issue_by_label(project_key, dedup_label)
            if existing_key:
                client.add_comment(existing_key, build_fixed_comment_adf(model, method_name))
                transition_name = client.close_issue(existing_key)
                if transition_name:
                    closed += 1
                    print(f"[JIRA] Auto-closed fixed bug {existing_key} ({method_name} passed -> {transition_name})")
                else:
                    print(f"[JIRA] Warning: no Done/Close transition found for {existing_key} ({method_name})")
        except Exception as exc:
            print(f"[JIRA] Warning: failed to auto-close {method_name}: {exc}", file=sys.stderr)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(links, indent=2), encoding="utf-8")
    print(f"[JIRA] Sync complete: created={created}, commented={commented}, closed={closed}, skipped_infra={skipped_infra}")
    return (created, commented, skipped_infra)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Create/update Jira Cloud bugs for failed mobile automation tests.")
    parser.add_argument("--xml", default="target/surefire-reports/testng-results.xml")
    parser.add_argument("--telemetry", default="target/teams-report/test-run-summary.json")
    parser.add_argument("--perf", default="target/perf-reports/performance_benchmark_report.md")
    parser.add_argument("--screenshots-dir", default="target/screenshots")
    parser.add_argument("--videos-dir", default="target/videos")
    default_network_summary = os.environ.get("NETWORK_SUMMARY_PATH") or DEFAULT_NETWORK_SUMMARY_PATH
    parser.add_argument("--output", default="target/teams-report/jira-links.json")
    parser.add_argument("--network-summary", default=default_network_summary)
    parser.add_argument("--env", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--include-infra", action="store_true")
    parser.add_argument("--include-timeouts", action="store_true")
    parser.add_argument("--max-tickets", type=int, default=20)
    args = parser.parse_args(argv)

    base_url = os.environ.get("JIRA_BASE_URL", "https://treeda.atlassian.net").strip()
    email = (os.environ.get("JIRA_EMAIL") or "aashraf@tree.com.sa").strip() or "aashraf@tree.com.sa"
    api_token = os.environ.get("JIRA_API_TOKEN", "").strip()
    project_key = os.environ.get("JIRA_PROJECT_KEY", "UITEST").strip() or "UITEST"
    assignee_query = os.environ.get("JIRA_ASSIGNEE_QUERY", DEFAULT_ASSIGNEE_QUERY).strip()
    assignee_fallback_id = os.environ.get("JIRA_ASSIGNEE_ID", DEFAULT_ASSIGNEE_ACCOUNT_ID).strip()

    if not args.dry_run and (not email or not api_token):
        print("[JIRA] JIRA_EMAIL or JIRA_API_TOKEN not set; skipping Jira bug sync.")
        return 0

    model = build_report_model(
        xml_path=Path(args.xml),
        telemetry_path=Path(args.telemetry),
        perf_path=Path(args.perf),
        screenshots_dir=Path(args.screenshots_dir),
        videos_dir=Path(args.videos_dir),
        env_override=args.env or None,
    )

    sync_failures_to_jira(
        model=model,
        screenshots_dir=Path(args.screenshots_dir),
        output_path=Path(args.output),
        base_url=base_url,
        email=email,
        api_token=api_token,
        project_key=project_key,
        assignee_query=assignee_query,
        assignee_fallback_id=assignee_fallback_id,
        dry_run=args.dry_run,
        include_infra=args.include_infra,
        include_timeouts=args.include_timeouts,
        max_tickets=args.max_tickets,
        network_summary_path=Path(args.network_summary) if args.network_summary else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
