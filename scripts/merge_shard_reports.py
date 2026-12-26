#!/usr/bin/env python3
"""Merge TestNG XML, telemetry JSON, screenshots, and logs from horizontal UAT shards."""

import argparse
import json
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path


def merge_testng_xmls(xml_files: list[Path], out_path: Path) -> None:
    if not xml_files:
        print("[merge] No testng-results.xml files found across shards.")
        return

    totals = {"ignored": 0, "total": 0, "passed": 0, "failed": 0, "skipped": 0}
    merged_root = ET.Element("testng-results")
    merged_suite = ET.SubElement(merged_root, "suite", {"name": "UAT Horizontal Sharded Suite"})
    total_duration_ms = 0
    started_ats: list[str] = []
    finished_ats: list[str] = []

    for xml_file in sorted(xml_files):
        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
        except Exception as exc:
            print(f"[merge] Warning: failed to parse {xml_file}: {exc}")
            continue

        for key in totals:
            try:
                totals[key] += int(root.attrib.get(key, 0))
            except ValueError:
                pass

        for suite in root.findall("suite"):
            try:
                total_duration_ms += int(suite.attrib.get("duration-ms", 0))
            except ValueError:
                pass
            if suite.attrib.get("started-at"):
                started_ats.append(suite.attrib["started-at"])
            if suite.attrib.get("finished-at"):
                finished_ats.append(suite.attrib["finished-at"])
            for test_el in suite.findall("test"):
                merged_suite.append(test_el)

    for key, val in totals.items():
        merged_root.set(key, str(val))
    merged_suite.set("duration-ms", str(total_duration_ms))
    if started_ats:
        merged_suite.set("started-at", min(started_ats))
    if finished_ats:
        merged_suite.set("finished-at", max(finished_ats))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(merged_root).write(out_path, encoding="utf-8", xml_declaration=True)
    print(f"[merge] Wrote unified {out_path} ({totals})")


def merge_telemetry_jsons(json_files: list[Path], out_path: Path) -> None:
    if not json_files:
        return
    merged_tests: list = []
    base_meta: dict = {}
    for jf in sorted(json_files):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[merge] Warning: failed to parse {jf}: {exc}")
            continue
        if isinstance(data, dict):
            for k, v in data.items():
                if k == "tests" and isinstance(v, list):
                    merged_tests.extend(v)
                elif k not in base_meta and v:
                    base_meta[k] = v
        elif isinstance(data, list):
            merged_tests.extend(data)

    if base_meta:
        base_meta["tests"] = merged_tests
        payload = base_meta
    else:
        payload = {"tests": merged_tests}

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[merge] Wrote unified {out_path} ({len(merged_tests)} test telemetry records)")


def copy_tree_contents(src_dir: Path, dst_dir: Path, prefix: str = "") -> int:
    if not src_dir.is_dir():
        return 0
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in src_dir.rglob("*"):
        if item.is_file():
            rel = item.relative_to(src_dir)
            target = dst_dir / (f"{prefix}_{rel.name}" if prefix and rel.parent == Path(".") else rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied += 1
    return copied


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--shards-dir", default="shards", help="Directory containing downloaded shard artifacts")
    parser.add_argument("--out-dir", default="target", help="Merged output target directory")
    parser.add_argument("--meta-env", default="", help="Optional path to write merged GITHUB_ENV metadata (APP_VERSION, DEVICE_INFO)")
    args = parser.parse_args()

    shards_root = Path(args.shards_dir)
    out_root = Path(args.out_dir)

    if not shards_root.is_dir():
        print(f"[merge] Shards directory {shards_root} does not exist; nothing to merge.")
        return

    testng_xmls = list(shards_root.rglob("testng-results.xml"))
    merge_testng_xmls(testng_xmls, out_root / "surefire-reports" / "testng-results.xml")

    telemetry_jsons = list(shards_root.rglob("test-run-summary.json"))
    merge_telemetry_jsons(telemetry_jsons, out_root / "teams-report" / "test-run-summary.json")

    app_version = ""
    device_info = ""
    network_summaries: list[dict] = []
    perf_rows: list[str] = []

    for shard_dir in sorted(p for p in shards_root.iterdir() if p.is_dir()):
        shard_name = shard_dir.name
        copy_tree_contents(shard_dir / "target" / "screenshots", out_root / "screenshots")
        copy_tree_contents(shard_dir / "target" / "videos", out_root / "videos")
        copy_tree_contents(shard_dir / "target" / "perf-reports", out_root / "perf-reports", prefix=shard_name)
        copy_tree_contents(shard_dir / "target" / "extent-reports", out_root / "extent-reports", prefix=shard_name)
        copy_tree_contents(shard_dir / "target" / "network-report", out_root / "network-report", prefix=shard_name)

        # Collect performance benchmark markdown rows so send_teams_report.py sees unified SLA table
        for perf_md in (shard_dir / "target" / "perf-reports").glob("*.md") if (shard_dir / "target" / "perf-reports").is_dir() else []:
            try:
                for line in perf_md.read_text(encoding="utf-8").splitlines():
                    if line.startswith("| ") and "Product / Test Journey" not in line and ":---" not in line:
                        perf_rows.append(line)
            except Exception:
                pass

        # Copy surefire TEST-*.xml files too
        sr_dir = shard_dir / "target" / "surefire-reports"
        if sr_dir.is_dir():
            (out_root / "surefire-reports").mkdir(parents=True, exist_ok=True)
            for xml_f in sr_dir.glob("TEST-*.xml"):
                shutil.copy2(xml_f, out_root / "surefire-reports" / xml_f.name)

        # Preserve per-shard Appium & logcat logs
        logs_out = out_root / "shard-logs" / shard_name
        for log_name in ("appium_server.log", "android_logcat.log"):
            log_file = shard_dir / log_name
            if log_file.is_file():
                logs_out.mkdir(parents=True, exist_ok=True)
                shutil.copy2(log_file, logs_out / log_name)

        meta_file = shard_dir / "shard_meta.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                if not app_version and meta.get("app_version"):
                    app_version = str(meta["app_version"])
                if not device_info and meta.get("device_info"):
                    device_info = str(meta["device_info"])
            except Exception:
                pass

        net_sum = shard_dir / "target" / "network-report" / "network_summary.json"
        if net_sum.is_file():
            try:
                network_summaries.append(json.loads(net_sum.read_text(encoding="utf-8")))
            except Exception:
                pass

    if network_summaries:
        merged_net: dict = {"requests": [], "errors": []}
        for ns in network_summaries:
            if isinstance(ns, dict):
                merged_net["requests"].extend(ns.get("requests", []))
                merged_net["errors"].extend(ns.get("errors", []))
        net_out = out_root / "network-report" / "network_summary.json"
        net_out.parent.mkdir(parents=True, exist_ok=True)
        net_out.write_text(json.dumps(merged_net, indent=2), encoding="utf-8")

    if perf_rows:
        perf_out = out_root / "perf-reports" / "performance-benchmark.md"
        perf_out.parent.mkdir(parents=True, exist_ok=True)
        header = [
            "# Performance SLA Benchmark Report (Merged Shards)",
            "",
            "| Product / Test Journey | Stage | Elapsed | SLA | Status |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        perf_out.write_text("\n".join(header + perf_rows) + "\n", encoding="utf-8")
        print(f"[merge] Wrote unified {perf_out} ({len(perf_rows)} SLA rows)")

    if args.meta_env:
        env_path = Path(args.meta_env)
        lines = []
        if app_version:
            lines.append(f"APP_VERSION={app_version}\n")
        if device_info:
            lines.append(f"DEVICE_INFO={device_info}\n")
        if lines:
            with env_path.open("a", encoding="utf-8") as fh:
                fh.writelines(lines)
            print(f"[merge] Exported metadata to {env_path}: APP_VERSION='{app_version}', DEVICE_INFO='{device_info}'")


if __name__ == "__main__":
    main()
