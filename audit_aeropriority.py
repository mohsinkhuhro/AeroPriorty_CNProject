#!/usr/bin/env python3
"""
AeroPriority diagnostic audit
-----------------------------
Run from the project root:
    python audit_aeropriority.py

Optional:
    python audit_aeropriority.py --root "C:/path/to/AeroPriorty_CNProject"
    python audit_aeropriority.py --out audit_report.txt

This is a diagnostic collector, not a performance benchmark. It checks source
code patterns and audits existing CSV/JSON/JSONL experiment files. It does not
modify project files or claim that a suspicious pattern is definitely a bug.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SOURCE_EXTS = {".py", ".js", ".html"}
DATA_EXTS = {".csv", ".json", ".jsonl"}
SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", "node_modules",
    ".pytest_cache", "dist", "build"
}
MAX_FILE_BYTES = 20 * 1024 * 1024

PATTERNS = {
    "writable_socket_feedback_poll": (
        re.compile(r"select\.select\s*\(\s*\[\s*\]\s*,\s*\[\s*\w+\s*\]"),
        "Checks socket writability, not feedback readability. Inspect whether feedback can be delayed."
    ),
    "adaptive_replan_after_each_tile": (
        re.compile(r"if\s+self\.method\s*==\s*[\"']adaptive[\"']\s*:\s*\n\s*self\._plan_all\s*\("),
        "Adaptive planning appears to rerun after a tile. Measure its CPU cost; cache/replan only on meaningful state changes."
    ),
    "per_tile_ack_or_wait": (
        re.compile(r"(?:ACK|acknowledg|wait_for_ack|stop.and.wait)", re.I),
        "ACK/wait-related code exists. Determine whether it is per tile and on the critical path."
    ),
    "repeated_full_tile_estimation": (
        re.compile(r"_full_tile_bytes\s*\("),
        "Tile byte estimation exists. Check whether it repeatedly crops/resizes tiles during scheduling."
    ),
    "tcp_nodelay": (
        re.compile(r"TCP_NODELAY"),
        "TCP_NODELAY is configured somewhere in this file."
    ),
    "latency_stage_instrumentation": (
        re.compile(r"(?:det_start|det_end|enc_start|enc_end|tx_start|tx_end|feedback|checkpoint)", re.I),
        "Some latency-stage instrumentation is present."
    ),
    "recognition_metric": (
        re.compile(r"time.?to.?recognition|recognition.?time|first.?detect|first.?detection", re.I),
        "Recognition timing terminology exists. Verify the timestamp and success criterion."
    ),
}

TIME_ALIASES = {
    "transfer_s": ["transfer_s", "transfer_time_s", "tx_s"],
    "end_to_end_s": ["end_to_end_s", "e2e_s", "total_time_s", "elapsed_s"],
    "detection_s": ["detection_s", "detect_s", "inference_s"],
    "encode_s": ["encode_s", "encode_cpu_s", "encoding_s"],
    "feedback_s": ["feedback_s", "feedback_wait_s"],
    "roi_psnr": ["roi_psnr"],
    "bg_psnr": ["bg_psnr"],
    "full_ssim": ["full_ssim", "ssim"],
}

def read_text(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

def walk_files(root: Path, exts: set[str]):
    for p in root.rglob("*"):
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.is_file() and p.suffix.lower() in exts:
            yield p

def git_info(root: Path) -> str:
    try:
        p = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root, capture_output=True, text=True, timeout=5
        )
        if p.returncode == 0:
            return p.stdout.strip()
    except Exception:
        pass
    return "not available (not a Git checkout or Git unavailable)"

def source_audit(root: Path):
    findings = []
    inventory = []
    for path in walk_files(root, SOURCE_EXTS):
        rel = path.relative_to(root).as_posix()
        content = read_text(path)
        if not content:
            continue
        inventory.append((rel, len(content.splitlines())))
        lines = content.splitlines()
        for key, (pattern, explanation) in PATTERNS.items():
            hits = [i + 1 for i, line in enumerate(lines) if pattern.search(line)]
            if hits:
                findings.append((key, rel, hits[:12], explanation))
    return inventory, findings

def flatten_records(obj: Any):
    if isinstance(obj, list):
        for item in obj:
            yield from flatten_records(item)
    elif isinstance(obj, dict):
        # Common benchmark wrappers
        for key in ("results", "runs", "records", "data", "comparisons"):
            if key in obj and isinstance(obj[key], (list, dict)):
                yield from flatten_records(obj[key])
                return
        yield obj

def load_data_file(path: Path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return []
        if path.suffix.lower() == ".csv":
            with path.open(newline="", encoding="utf-8-sig") as f:
                return list(csv.DictReader(f))
        if path.suffix.lower() == ".json":
            return list(flatten_records(json.loads(path.read_text(encoding="utf-8"))))
        if path.suffix.lower() == ".jsonl":
            out = []
            with path.open(encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            out.extend(flatten_records(json.loads(line)))
                        except json.JSONDecodeError:
                            pass
            return out
    except Exception:
        return []
    return []

def pick(record: dict, aliases: list[str]):
    low = {str(k).lower(): v for k, v in record.items()}
    for name in aliases:
        if name.lower() in low:
            return low[name.lower()]
    return None

def as_float(value):
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None

def result_audit(root: Path):
    summaries = []
    all_records = []
    for path in walk_files(root, DATA_EXTS):
        records = load_data_file(path)
        if records:
            summaries.append((path.relative_to(root).as_posix(), len(records), sorted(records[0].keys())[:30]))
            for row in records:
                row = dict(row)
                row["__source_file"] = path.relative_to(root).as_posix()
                all_records.append(row)

    strategy_counts = Counter()
    frame_names = set()
    per_strategy_times = defaultdict(list)
    metric_missing = Counter()
    for row in all_records:
        strategy = str(row.get("strategy", row.get("method", row.get("mode", "unknown")))).lower()
        strategy_counts[strategy] += 1
        frame = row.get("frame", row.get("image", row.get("filename", row.get("image_name"))))
        if frame:
            frame_names.add(str(frame))
        for metric, aliases in TIME_ALIASES.items():
            value = as_float(pick(row, aliases))
            if value is None:
                metric_missing[metric] += 1
            elif metric in ("transfer_s", "end_to_end_s"):
                per_strategy_times[(strategy, metric)].append(value)

    return summaries, all_records, strategy_counts, frame_names, per_strategy_times, metric_missing

def report(root: Path) -> str:
    inventory, findings = source_audit(root)
    data_files, records, strategy_counts, frames, times, missing = result_audit(root)
    out = []
    add = out.append
    add("AEROPRIORITY DIAGNOSTIC AUDIT")
    add("=" * 72)
    add(f"Project root: {root}")
    add(f"Git commit:   {git_info(root)}")
    add("")
    add("1) SOURCE FILE INVENTORY")
    add("-" * 72)
    for name, lines in sorted(inventory):
        add(f"{name}: {lines} lines")
    add(f"Total source files scanned: {len(inventory)}")
    add("")
    add("2) SOURCE-CODE FLAGS (manual review required)")
    add("-" * 72)
    if findings:
        for key, name, lines, explanation in findings:
            add(f"[{key}] {name}:{', '.join(map(str, lines))}")
            add(f"  {explanation}")
    else:
        add("No matching source patterns found.")
    add("")
    add("3) EXPERIMENT DATA FILES")
    add("-" * 72)
    if data_files:
        for name, count, columns in sorted(data_files):
            add(f"{name}: {count} records")
            add(f"  columns/keys: {', '.join(columns)}")
    else:
        add("No readable CSV/JSON/JSONL result files found.")
    add("")
    add("4) EXPERIMENT COVERAGE")
    add("-" * 72)
    add(f"Total structured records: {len(records)}")
    add(f"Distinct frame/image names found: {len(frames)}")
    if frames:
        add("Frames: " + ", ".join(sorted(frames)[:80]))
    add("Records per strategy/method:")
    if strategy_counts:
        for name, count in sorted(strategy_counts.items()):
            add(f"  {name}: {count}")
    else:
        add("  Could not identify strategy fields.")
    add("")
    add("5) TIMING METRIC COVERAGE")
    add("-" * 72)
    for metric, count in sorted(missing.items()):
        add(f"Rows missing {metric}: {count}")
    for (strategy, metric), vals in sorted(times.items()):
        if vals:
            avg = sum(vals) / len(vals)
            add(f"{strategy} {metric}: n={len(vals)}, min={min(vals):.4f}s, "
                f"median={sorted(vals)[len(vals)//2]:.4f}s, mean={avg:.4f}s, max={max(vals):.4f}s")
    add("")
    add("6) AUTOMATIC INTERPRETATION LIMITS")
    add("-" * 72)
    add("* A source-code match is a flag for inspection, not proof of a defect.")
    add("* Existing result files cannot prove packet loss was actually injected.")
    add("* Repeated runs require identifiable trial/run IDs; rows alone may not be independent trials.")
    add("* Time-to-Recognition requires a defined recognition threshold and timestamp source.")
    add("* A complete latency breakdown must define whether stages overlap; do not add overlapping timings.")
    add("* For realistic loss/latency/bandwidth tests, use a shaped network path, not plain loopback TCP.")
    add("")
    add("7) WHAT TO SEND BACK")
    add("-" * 72)
    add("Send this audit_report.txt plus the project ZIP or the listed source/results files.")
    add("Do not send model weights or private credentials.")
    return "\n".join(out)

def main():
    parser = argparse.ArgumentParser(description="Audit AeroPriority source and existing experiment data.")
    parser.add_argument("--root", default=".", help="Project root (default: current directory)")
    parser.add_argument("--out", default="audit_report.txt", help="Output report path")
    args = parser.parse_args()
    root = Path(args.root).expanduser().resolve()
    if not root.exists():
        raise SystemExit(f"Project directory does not exist: {root}")
    result = report(root)
    out_path = Path(args.out).expanduser().resolve()
    out_path.write_text(result, encoding="utf-8")
    print(result)
    print(f"\nSaved report to: {out_path}")

if __name__ == "__main__":
    main()
