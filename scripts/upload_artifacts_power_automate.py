#!/usr/bin/env python3
"""
Upload failure screenshots, network_tab.html, and daily_report.md to SharePoint
via a Power Automate Premium HTTP trigger so devs & managers can view them
directly in the browser (no GitHub login or .zip extraction required).

100% Python stdlib. Never fails CI if POWER_AUTOMATE_SHAREPOINT_UPLOAD_URL is
not configured or unreachable. If the Power Automate flow responds with JSON
containing {"folder_url": "https://..."}, saves that URL to
target/teams-report/sharepoint_folder_url.txt so send_teams_report.py adds a
"View Screenshots in SharePoint" button to the daily Teams card.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Tuple


def collect_files(
    screenshots_dir: Path,
    network_dir: Path,
    teams_dir: Path,
    max_screenshots: int = 15,
) -> List[Tuple[str, Path]]:
    picked: List[Tuple[str, Path]] = []

    daily_md = teams_dir / "daily_report.md"
    if daily_md.is_file():
        picked.append((daily_md.name, daily_md))

    if network_dir.is_dir():
        for html_file in sorted(network_dir.glob("*network_tab*.html"))[:5]:
            picked.append((html_file.name, html_file))

    if screenshots_dir.is_dir():
        pngs = sorted(
            [p for p in screenshots_dir.glob("*.png") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        # Prioritize failure screenshots (skip PASSED_ confirmation shots if over cap)
        failure_pngs = [p for p in pngs if not p.name.startswith("PASSED_")]
        selected_pngs = failure_pngs[:max_screenshots] or pngs[:max_screenshots]
        for png in selected_pngs:
            picked.append((png.name, png))

    return picked


def upload_file(url: str, folder_path: str, file_name: str, file_path: Path, timeout: int = 25) -> str:
    raw = file_path.read_bytes()
    payload = {
        "folder_path": folder_path,
        "file_name": file_name,
        "content_base64": base64.b64encode(raw).decode("ascii"),
        "size_bytes": len(raw),
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace").strip()
        if body:
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and parsed.get("folder_url"):
                    return str(parsed["folder_url"]).strip()
            except Exception:
                pass
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload QA failure artifacts to SharePoint via Power Automate.")
    parser.add_argument("--screenshots-dir", default="target/screenshots")
    parser.add_argument("--network-dir", default="target/network-report")
    parser.add_argument("--teams-dir", default="target/teams-report")
    parser.add_argument("--max-screenshots", type=int, default=15)
    parser.add_argument("--env", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    env_name = (args.env or os.environ.get("APP_ENV", "uat")).strip().upper()
    run_id = os.environ.get("GITHUB_RUN_ID", "local").strip() or "local"
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    folder_path = f"QA Reports/{env_name}/{date_str}/run-{run_id}"

    files = collect_files(
        screenshots_dir=Path(args.screenshots_dir),
        network_dir=Path(args.network_dir),
        teams_dir=Path(args.teams_dir),
        max_screenshots=args.max_screenshots,
    )
    print(f"[SHAREPOINT] Collected {len(files)} artifact(s) for '{folder_path}'.")

    if args.dry_run:
        for fname, fpath in files:
            print(f"[SHAREPOINT] --dry-run would upload: {fname} ({fpath.stat().st_size} bytes)")
        return 0

    webhook_url = os.environ.get("POWER_AUTOMATE_SHAREPOINT_UPLOAD_URL", "").strip()
    if not webhook_url:
        print("[SHAREPOINT] POWER_AUTOMATE_SHAREPOINT_UPLOAD_URL secret not set; skipping SharePoint upload.")
        return 0

    uploaded = 0
    folder_url = ""
    for fname, fpath in files:
        try:
            returned_url = upload_file(webhook_url, folder_path, fname, fpath)
            uploaded += 1
            if returned_url and not folder_url:
                folder_url = returned_url
        except urllib.error.HTTPError as exc:
            print(f"[SHAREPOINT] Warning: HTTP {exc.code} uploading {fname}; continuing.")
        except Exception as exc:
            print(f"[SHAREPOINT] Warning: failed uploading {fname} ({exc}); continuing.")

    print(f"[SHAREPOINT] Uploaded {uploaded}/{len(files)} artifact(s) to '{folder_path}'.")
    if folder_url:
        out_url_file = Path(args.teams_dir) / "sharepoint_folder_url.txt"
        out_url_file.parent.mkdir(parents=True, exist_ok=True)
        out_url_file.write_text(folder_url + "\n", encoding="utf-8")
        print(f"[SHAREPOINT] Saved SharePoint folder URL for Teams card -> {out_url_file}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
