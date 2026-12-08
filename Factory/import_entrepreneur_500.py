"""Import an Entrepreneur Franchise 500 extraction without weakening Canadian evidence rules.

The input must be a JSON array matching the documented Franchise 500 extractor
output. Its USD/U.S. financial fields are retained as a source-backed screening
context layer only; this importer never marks them Canadian, verified, or ready
for website publication.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from ai_evidence import atomic_json, slugify, utc_now


ROOT = Path(__file__).resolve().parent
REPORT_ROOT = ROOT.parent / "output" / "franchises"
DEFAULT_OUTPUT = ROOT / "workspace" / "ai_research" / "entrepreneur_context"
REQUIRED_FIELDS = {"rank", "brand", "category", "url", "slug", "entrepreneur_franchise_id"}
OPTIONAL_FIELDS = {
    "parent_company", "year_founded", "franchising_since", "num_units_us", "num_units_intl", "num_company_owned",
    "num_units_total", "growth_last_3yr", "initial_investment_min", "initial_investment_max", "initial_franchise_fee",
    "royalty_pct", "ad_fund_pct", "term_length_years", "ceo", "hq_city", "hq_state", "website", "logo_url", "unit_history",
}


def load_rows(path: Path) -> list[dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    rows = document.get("items") if isinstance(document, dict) else document
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("input must be a JSON array of Franchise 500 items or an object with an items array")
    return rows


def report_index() -> dict[str, Path]:
    index: dict[str, Path] = {}
    for report in REPORT_ROOT.rglob("*.txt"):
        index.setdefault(slugify(report.stem), report)
    return index


def matching_report(brand: str, index: dict[str, Path]) -> Path | None:
    candidates = [slugify(brand), slugify(f"{brand} Canada"), slugify(f"{brand} Canada Candidate")]
    for candidate in candidates:
        if candidate in index:
            return index[candidate]
    return None


def validate_row(row: dict[str, Any]) -> list[str]:
    errors = [f"missing required field: {field}" for field in sorted(REQUIRED_FIELDS) if field not in row]
    if "rank" in row and not isinstance(row["rank"], int):
        errors.append("rank must be an integer")
    if "brand" in row and not isinstance(row["brand"], str):
        errors.append("brand must be a string")
    if "url" in row and not str(row["url"]).startswith("https://www.entrepreneur.com/"):
        errors.append("url must be a canonical Entrepreneur HTTPS URL")
    if "unit_history" in row and row["unit_history"] is not None and not isinstance(row["unit_history"], list):
        errors.append("unit_history must be an array when present")
    return errors


def context_record(row: dict[str, Any], report: Path | None, source_digest: str) -> dict[str, Any]:
    retained = {key: row.get(key) for key in REQUIRED_FIELDS | OPTIONAL_FIELDS if key in row}
    return {
        "schema_version": "1.0",
        "kind": "entrepreneur_franchise_500_context",
        "imported_at": utc_now(),
        "source": {
            "name": "Entrepreneur Franchise 500 extractor output",
            "url": row["url"],
            "source_type": "directory",
            "reliability": 85,
            "retrieval_scope": "U.S./international ranking context; not Canadian disclosure evidence",
            "currency_scope": "USD where monetary fields are supplied",
            "source_file_sha256": source_digest,
        },
        "brand": row["brand"],
        "matched_report_path": str(report.relative_to(REPORT_ROOT)) if report else None,
        "canadian_evidence": False,
        "investor_scoring_eligible": False,
        "publication_eligible": False,
        "data": retained,
        "boundary": "Retain for ranking, growth, identity, and source-discovery context only. Confirm every Canadian investment, fee, royalty, marketing, and unit-economics claim against Canadian primary sources before any verification or publication.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Import Franchise 500 extraction JSON as a non-Canadian screening-context layer.")
    parser.add_argument("--input", type=Path, required=True, help="JSON output from the documented Entrepreneur extractor.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--strict", action="store_true", help="Fail the entire import if any item fails schema validation.")
    args = parser.parse_args()
    if not args.input.exists():
        parser.error(f"input not found: {args.input}")
    try:
        rows = load_rows(args.input)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        print(f"import failed: {error}", file=sys.stderr)
        return 1
    reports = report_index()
    source_digest = hashlib.sha256(args.input.read_bytes()).hexdigest()
    imported, invalid, unmatched = [], [], []
    for row in rows:
        errors = validate_row(row)
        if errors:
            invalid.append({"brand": row.get("brand", "Unknown"), "errors": errors})
            continue
        report = matching_report(str(row["brand"]), reports)
        record = context_record(row, report, source_digest)
        output = args.output / f"{slugify(str(row['brand']))}.json"
        atomic_json(output, record)
        imported.append({"brand": row["brand"], "rank": row["rank"], "output": str(output), "matched_report": record["matched_report_path"]})
        if report is None:
            unmatched.append(str(row["brand"]))
    manifest = {
        "imported_at": utc_now(), "input": str(args.input), "items_received": len(rows), "items_imported": len(imported),
        "invalid_items": invalid, "unmatched_brands": unmatched,
        "boundary": "All monetary amounts are USD context and all records remain ineligible for Canadian verification, investor scoring, or publication.",
    }
    atomic_json(args.output / "manifest.json", manifest)
    print(json.dumps({"summary": {"received": len(rows), "imported": len(imported), "invalid": len(invalid), "unmatched": len(unmatched)}, "manifest": str(args.output / "manifest.json")}, indent=2))
    return 1 if args.strict and invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
