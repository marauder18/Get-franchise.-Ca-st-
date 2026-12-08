"""S3 local-AI-assisted evidence comparison for GetFranchise.

Reads only collection artifacts produced by ai_collect_sources.py. It compares
candidate claims across independent domains and writes verification handoffs. It
cannot edit reports, database records, or the public website export.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from ai_evidence import CRITICAL_FIELDS, DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, atomic_json, canonical_value, ensure_ollama_model, ollama_json, slugify, utc_now


ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT = ROOT / "workspace" / "ai_research" / "collection"
DEFAULT_OUTPUT = ROOT / "workspace" / "ai_research" / "verification"
QUALITY_SOURCE_TYPES = {"official", "disclosure", "government", "legal", "directory"}
CORE_FINANCIAL_FIELDS = {"financials.initial_investment", "financials.franchise_fee", "financials.royalty", "financials.marketing_fee"}
SYSTEM_PROMPT = (
    "You compare evidence claims for a Canadian franchise research database. Use only the supplied values, quotes, source domains, scopes, and dates. "
    "Do not invent a value or choose a winner. Return JSON only. An agreement requires the same Canadian/currency/time scope; otherwise use conflict or insufficient."
)


def collection_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    return sorted(candidate for candidate in path.rglob("*.json") if candidate.is_file())


def read_collection(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("kind") != "ai_collection" or not isinstance(document.get("candidate_claims"), list):
        raise ValueError(f"not a collection artifact: {path}")
    return document


def independent(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return bool(left["source"].get("domain")) and left["source"].get("domain") != right["source"].get("domain")


def a_level_canadian(claim: dict[str, Any]) -> bool:
    source = claim.get("source", {})
    try:
        reliability = int(source.get("reliability", 0))
    except (TypeError, ValueError):
        return False
    return (
        source.get("type") in QUALITY_SOURCE_TYPES
        and source.get("canadian_scope") == "yes"
        and reliability >= 80
        and bool(str(source.get("classification_reviewed_by", "")).strip())
    )


def deterministic_pair(left: dict[str, Any], right: dict[str, Any]) -> str:
    """Conservative comparison that never infers equivalence between unlike values."""
    if not independent(left, right):
        return "insufficient"
    return "agree" if canonical_value(left["field_id"], left["value"]) == canonical_value(right["field_id"], right["value"]) else "conflict"


def pair_prompt(brand: str, field_id: str, pairs: list[tuple[dict[str, Any], dict[str, Any]]]) -> str:
    payload = [{
        "left_claim_id": left["claim_id"], "left_value": left["value"], "left_quote": left["quote"], "left_source": left["source"],
        "right_claim_id": right["claim_id"], "right_value": right["value"], "right_quote": right["quote"], "right_source": right["source"],
    } for left, right in pairs]
    return json.dumps({"brand": brand, "field_id": field_id, "task": "Classify every source pair; never create a value or choose a winner.", "response": {"pairs": [{"left_claim_id": "", "right_claim_id": "", "result": "agree|conflict|insufficient"}]}, "pairs": payload}, ensure_ascii=False)


def compare_pairs(brand: str, field_id: str, pairs: list[tuple[dict[str, Any], dict[str, Any]]], ollama_model: str | None, ollama_url: str) -> dict[tuple[str, str], str]:
    results = {(left["claim_id"], right["claim_id"]): deterministic_pair(left, right) for left, right in pairs}
    if not ollama_model or not pairs:
        return results
    # The command preflights the required local model.  Do not silently use a
    # deterministic-only result if it disappears during a run: the batch must
    # be retried so its recorded quality level remains truthful.
    response = ollama_json(SYSTEM_PROMPT, pair_prompt(brand, field_id, pairs), model=ollama_model, base_url=ollama_url)
    for item in response.get("pairs", []):
        if not isinstance(item, dict):
            continue
        key = (str(item.get("left_claim_id", "")), str(item.get("right_claim_id", "")))
        proposal = str(item.get("result", "")).lower()
        if key not in results or proposal not in {"agree", "conflict", "insufficient"}:
            continue
        # A local model may make the decision stricter, but it cannot promote a
        # deterministic mismatch into an agreement.
        if results[key] == "agree":
            results[key] = proposal
        elif proposal in {"conflict", "insufficient"}:
            results[key] = proposal
    return results


def source_handoff(claim: dict[str, Any]) -> dict[str, Any]:
    source = claim["source"]
    return {"name": source.get("name", ""), "url": source.get("url", ""), "access_date": source.get("access_date", ""), "reliability": source.get("reliability", 0), "type": source.get("type", "other"), "canadian_scope": source.get("canadian_scope", "unknown"), "quote": claim.get("quote", "")}


def compare_brand(document: dict[str, Any], ollama_model: str | None = None, ollama_url: str = DEFAULT_OLLAMA_URL) -> dict[str, Any]:
    brand = str(document["brand"])
    by_field: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for claim in document.get("candidate_claims", []):
        if isinstance(claim, dict) and claim.get("field_id") and claim.get("source") and claim.get("quote"):
            by_field[str(claim["field_id"])].append(claim)
    verified: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    still_unverified: set[str] = set(document.get("unfilled_gaps", []))
    comparison_log: list[dict[str, Any]] = []
    sections = {gap.get("field_id"): gap.get("section") for gap in document.get("report_contract", {}).get("gaps", []) if isinstance(gap, dict)}
    for field_id, claims in sorted(by_field.items()):
        pairs = [(claims[left], claims[right]) for left in range(len(claims)) for right in range(left + 1, len(claims)) if independent(claims[left], claims[right]) and a_level_canadian(claims[left]) and a_level_canadian(claims[right])]
        if not pairs:
            still_unverified.add(field_id)
            comparison_log.append({"field_id": field_id, "result": "unverified", "reason": "no independent source domain"})
            continue
        results = compare_pairs(brand, field_id, pairs, ollama_model, ollama_url)
        conflict_pair = next(((left, right) for left, right in pairs if results[(left["claim_id"], right["claim_id"])] == "conflict"), None)
        if conflict_pair:
            left, right = conflict_pair
            conflicts.append({"field_id": field_id, "value_a": left["value"], "source_a": source_handoff(left), "value_b": right["value"], "source_b": source_handoff(right)})
            comparison_log.append({"field_id": field_id, "result": "conflict", "claim_ids": [left["claim_id"], right["claim_id"]]})
            continue
        agreement = next(((left, right) for left, right in pairs if results[(left["claim_id"], right["claim_id"])] == "agree"), None)
        if not agreement:
            still_unverified.add(field_id)
            comparison_log.append({"field_id": field_id, "result": "unverified", "reason": "no independently supported agreement"})
            continue
        left, right = agreement
        # Canadian financial terms need both sources to say they apply to Canada.
        canadian_required = field_id in CRITICAL_FIELDS
        scopes = {left["source"].get("canadian_scope"), right["source"].get("canadian_scope")}
        if canadian_required and scopes != {"yes"}:
            still_unverified.add(field_id)
            comparison_log.append({"field_id": field_id, "result": "unverified", "reason": "financial claim lacks two Canadian-scope sources"})
            continue
        verified.append({"field_id": field_id, "section": sections.get(field_id, left.get("section")), "value": left["value"], "source_primary": source_handoff(left), "source_second": source_handoff(right)})
        comparison_log.append({"field_id": field_id, "result": "verified", "claim_ids": [left["claim_id"], right["claim_id"]]})
    critical_conflicts = sorted({item["field_id"] for item in conflicts if item["field_id"] in CRITICAL_FIELDS})
    a_level_domains = {claim["source"].get("domain") for claims in by_field.values() for claim in claims if a_level_canadian(claim) and claim["source"].get("domain")}
    verified_field_ids = {item["field_id"] for item in verified}
    verified_core = sorted(CORE_FINANCIAL_FIELDS & verified_field_ids)
    hold_reasons: list[str] = []
    if len(a_level_domains) < 3:
        hold_reasons.append("fewer than three independent A-level Canadian source domains")
    if len(verified_core) < len(CORE_FINANCIAL_FIELDS):
        hold_reasons.append("four core Canadian financial fields are not independently verified")
    if critical_conflicts:
        hold_reasons.append("critical financial conflicts require franchisor confirmation")
    return {
        "schema_version": "1.0", "kind": "ai_verification", "created_at": utc_now(), "franchise_name": brand,
        "source_collection": document.get("brand"), "verified": verified, "conflicts": conflicts,
        "critical_conflicts": critical_conflicts, "still_unverified": sorted(still_unverified),
        "counts": {"pass": len(verified), "conflict": len(conflicts), "unverified": len(still_unverified)},
        "comparison_log": comparison_log,
        "quality_review": {
            "a_level_canadian_source_domains": sorted(a_level_domains),
            "verified_core_financial_fields": verified_core,
            "status": "PASS_TO_S4" if not hold_reasons else "HOLD_FOR_A_LEVEL_EVIDENCE",
            "hold_reasons": hold_reasons,
        },
        "safety": "S3 verification handoff only. This output does not update reports, databases, or the website export.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare collection artifacts with required local-Qwen review. It never publishes data.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Collection JSON file or directory.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--brand", help="Compare one exact brand slug/name.")
    parser.add_argument("--ollama-model", default=DEFAULT_OLLAMA_MODEL, help=f"Required local Ollama review model (default: {DEFAULT_OLLAMA_MODEL}). No API key is used.")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Local Ollama server URL.")
    args = parser.parse_args()
    if not args.input.exists():
        parser.error(f"input not found: {args.input}")
    try:
        ensure_ollama_model(args.ollama_model, base_url=args.ollama_url)
    except RuntimeError as error:
        parser.error(str(error))
    wanted = slugify(args.brand) if args.brand else ""
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for path in collection_files(args.input):
        try:
            collection = read_collection(path)
            if wanted and slugify(str(collection["brand"])) != wanted:
                continue
            verification = compare_brand(collection, args.ollama_model, args.ollama_url)
            output = args.output / f"{slugify(verification['franchise_name'])}.json"
            atomic_json(output, verification)
            results.append({"brand": verification["franchise_name"], "output": str(output), **verification["counts"]})
        except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as error:
            errors.append({"file": str(path), "error": str(error)})
    print(json.dumps({"results": results, "errors": errors, "note": "Inspect conflicts and unverified fields before S4 formatting or any publication."}, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
