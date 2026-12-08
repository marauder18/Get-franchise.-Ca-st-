"""Build a 500-record, research-only queue for local Qwen extraction.

The queue combines every existing GetFranchise research record with the first
non-duplicate expansion candidates.  It never changes reports, evidence,
scores, or public website data.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any

from ai_evidence import slugify, utc_now


ROOT = Path(__file__).resolve().parent
DEFAULT_QUEUE = ROOT.parent / "output" / "franchises" / "GETFRANCHISE_RESEARCH_PRIORITY_2026-07-18.csv"
DEFAULT_EXPANSION = ROOT.parent / "franchise-intel" / "data" / "franchise_targets_200.json"
DEFAULT_OUTPUT = ROOT / "workspace" / "qwen500" / "qwen_500_research_queue.csv"
EXTRA_CANDIDATES = (
    "All-Brite Glass & Tint",
    "Ideal Caregivers 4u",
    "PZA Pizzeria",
    "Canuck Windows",
    "Sandouchon Sandwiches Gourmets Inc.",
    "Jimmy John's",
    "Bolt Battery",
    "Sabai Thai Spa",
    "Serious Coffee",
    "Servus Cleaning Canada",
    "Studio Kiku",
    "Kekuli Cafe Coffee",
    "TheRentalGuys.ca",
    "Hellamaid",
    "Living LIGHTING",
    "Graze Craze",
)
CFA_LISTING_URL = "https://cfa.ca/lookforafranchise/listings/"


def load_expansion(path: Path) -> list[dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, list):
        raise ValueError("expansion file must be a JSON array")
    return [item for item in document if isinstance(item, dict) and str(item.get("name", "")).strip()]


def build_rows(existing: list[dict[str, str]], expansion: list[dict[str, Any]], limit: int) -> list[dict[str, str]]:
    if len(existing) > limit:
        raise ValueError(f"existing queue has {len(existing)} rows, exceeding requested limit {limit}")
    rows = [dict(row) for row in existing]
    seen = {slugify(row.get("brand", "")) for row in rows}
    for candidate in expansion:
        name = str(candidate["name"]).strip()
        key = slugify(name)
        if not key or key in seen:
            continue
        rows.append({
            "brand": name,
            "report_path": "",
            "research_track": "new_candidate_research_only",
            "queue_source": "franchise_targets_200",
            "source_boundary": "Expansion candidate only; Qwen research output is unverified and not publishable.",
        })
        seen.add(key)
        if len(rows) == limit:
            break
    for name in EXTRA_CANDIDATES:
        key = slugify(name)
        if key in seen:
            continue
        rows.append({
            "brand": name,
            "report_path": "",
            "research_track": "new_candidate_research_only",
            "queue_source": "CFA listings discovery seed",
            "seed_url": CFA_LISTING_URL,
            "source_boundary": "Current CFA directory discovery seed only; Qwen research output is unverified and not publishable.",
        })
        seen.add(key)
        if len(rows) == limit:
            break
    if len(rows) != limit:
        raise ValueError(f"only {len(rows)} unique records are available; cannot build a {limit}-record queue")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a research-only 500-record queue for local Qwen extraction.")
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--expansion", type=Path, default=DEFAULT_EXPANSION)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=500)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    if not args.queue.exists() or not args.expansion.exists():
        parser.error("queue or expansion input was not found")
    with args.queue.open(newline="", encoding="utf-8-sig") as handle:
        existing = list(csv.DictReader(handle))
    try:
        rows = build_rows(existing, load_expansion(args.expansion), args.limit)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))
    fieldnames = sorted({field for row in rows for field in row})
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    manifest = args.output.with_suffix(".json")
    manifest.write_text(json.dumps({
        "created_at": utc_now(),
        "records": len(rows),
        "existing_report_records": len(existing),
        "new_research_only_candidates": len(rows) - len(existing),
        "boundary": "This is a local-Qwen research queue. New candidates have no report contract and remain unverified and unpublished until they complete the normal evidence and review stages.",
    }, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"queue": str(args.output), "manifest": str(manifest), "records": len(rows), "new_candidates": len(rows) - len(existing)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
