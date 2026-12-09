"""Create a review queue for the next evidence-gated public profiles.

This is planning output only. It never edits reports, classifies sources, or
updates the website export. A named human reviewer must still classify every
source and the existing public-readiness validator remains the only promotion
gate.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from ai_evidence import atomic_json, slugify


ROOT = Path(__file__).resolve().parent
DEFAULT_EXPORT = ROOT.parent / "output" / "franchises" / "GETFRANCHISE_BRAND_DATA_2026-07-18.json"
DEFAULT_OUTPUT = ROOT / "workspace" / "ready_gate_queue" / "next-55.json"


def as_int(value: Any) -> int:
    try:
        return int(float(str(value or "").strip()))
    except ValueError:
        return 0


def readiness_gaps(row: dict[str, Any]) -> list[str]:
    return [item.strip() for item in str(row.get("ready_candidate_gaps") or "").split("|") if item.strip()]


def required_actions(gaps: list[str]) -> list[str]:
    actions: list[str] = []
    for gap in gaps:
        if gap == "5+ source links":
            actions.append("Archive and human-classify enough independent public sources to reach five traceable links.")
        elif gap == "Official source present":
            actions.append("Locate and human-classify a current official Canadian or brand franchising source.")
        elif gap == "4/5 money fields checked":
            actions.append("Verify four of investment, franchise fee, royalty, marketing fee, and liquid capital; preserve currency and Canadian scope.")
        elif gap == "Evidence grade B- or better":
            actions.append("Replace weak or stale support with source-backed evidence before recalculating the evidence grade.")
        elif gap == "Canadian relevance stated":
            actions.append("Add a traceable Canadian availability, operation, or scope source; do not infer Canada from a global brand.")
        elif gap == "Cross-border figures labelled":
            actions.append("Label U.S./USD/FDD figures as context only and state the required Canadian confirmation.")
        elif gap == "Franchisor confirmation boundary":
            actions.append("Add a clear statement of what still requires direct franchisor confirmation.")
        else:
            actions.append(f"Resolve readiness gap: {gap}.")
    return actions


def queue_rows(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    pending = []
    for row in rows:
        gaps = readiness_gaps(row)
        passed = as_int(row.get("ready_candidate_checks_passed"))
        total = as_int(row.get("ready_candidate_checks_total")) or 7
        if not gaps or passed >= total:
            continue
        pending.append({
            "brand": str(row.get("brand") or "").strip(),
            "slug": slugify(str(row.get("brand") or "")),
            "category": str(row.get("category") or "").strip(),
            "report_path": str(row.get("report_path") or "").strip(),
            "checks_passed": passed,
            "checks_total": total,
            "gaps": gaps,
            "actions": required_actions(gaps),
        })
    pending.sort(key=lambda item: (-item["checks_passed"], len(item["gaps"]), item["category"], item["brand"]))
    for index, item in enumerate(pending[:limit], start=1):
        item["priority"] = index
    return pending[:limit]


def write_csv(path: Path, queue: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["priority", "brand", "category", "checks", "readiness_gaps", "required_actions", "report_path"])
        writer.writeheader()
        for item in queue:
            writer.writerow({
                "priority": item["priority"],
                "brand": item["brand"],
                "category": item["category"],
                "checks": f"{item['checks_passed']}/{item['checks_total']}",
                "readiness_gaps": " | ".join(item["gaps"]),
                "required_actions": " | ".join(item["actions"]),
                "report_path": item["report_path"],
            })


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a research-only queue for the next evidence-gated profiles.")
    parser.add_argument("--export", type=Path, default=DEFAULT_EXPORT)
    parser.add_argument("--limit", type=int, default=55)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--csv", type=Path, help="Optional companion CSV path")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be at least 1")
    try:
        rows = json.loads(args.export.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        parser.error(str(error))
    if not isinstance(rows, list):
        parser.error("export must contain a JSON array")
    queue = queue_rows([row for row in rows if isinstance(row, dict)], args.limit)
    document = {
        "purpose": "Research planning only; no source has been classified, no profile has been promoted, and no website data was changed.",
        "source_export": str(args.export),
        "requested_limit": args.limit,
        "queued": len(queue),
        "human_review_required": "Every source must be classified by a named human reviewer before it can count as evidence.",
        "items": queue,
    }
    atomic_json(args.output, document)
    if args.csv:
        write_csv(args.csv, queue)
    print(json.dumps({"output": str(args.output), "queued": len(queue), "note": document["purpose"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
