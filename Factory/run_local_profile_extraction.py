#!/usr/bin/env python3
"""Create source-bound structured extracts from the existing franchise reports.

Uses a local Ollama model only. It never browses, sends outreach, or modifies
the source reports. Each completed JSON file represents one extracted profile.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib import error, request


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORTS = ROOT / "output" / "franchises"
DEFAULT_OUTPUT = ROOT / "Factory" / "workspace" / "local_profile_extractions"
OLLAMA = "http://127.0.0.1:11434"


def api(path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = request.Request(f"{OLLAMA}{path}", data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with request.urlopen(req, timeout=180) as response:
            return json.loads(response.read())
    except error.URLError as exc:
        raise RuntimeError(f"Cannot reach local Ollama: {exc.reason}") from exc


def check_model(model: str) -> None:
    available = {row.get("name") for row in api("/api/tags").get("models", [])}
    if model not in available:
        choices = ", ".join(sorted(name for name in available if name)) or "none"
        raise RuntimeError(f"Local model {model!r} is not installed. Available: {choices}")


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def report_name(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip() or path.stem


def parse_json(text: str) -> dict:
    text = text.replace("```json", "").replace("```", "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("model did not return a JSON object")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("model response must be a JSON object")
    return value


def extract(report: str, name: str, model: str) -> dict:
    prompt = f'''Extract a conservative structured screening record from this existing GetFranchise report for {name}.
Return JSON only: {{"summary":"", "franchise_available":"", "total_investment":"", "franchise_fee":"", "royalty":"", "marketing_fee":"", "minimum_liquid_capital":"", "training":"", "key_gaps":[""], "evidence_quotes":{{"field":"exact quote from report"}}}}.
Rules: use only facts explicitly stated in the report; use "Not Verified" for absent values; do not calculate, improve, or guess; evidence_quotes must contain only exact snippets from the report that support the associated field. Keep summary under 60 words.

REPORT:\n{report}'''
    response = api("/api/chat", {"model": model, "stream": False, "format": "json", "messages": [
        {"role": "system", "content": "You are a conservative data extraction assistant. Never infer facts."},
        {"role": "user", "content": prompt},
    ], "options": {"temperature": 0}})
    return parse_json(response.get("message", {}).get("content", ""))


def validate(record: dict, report: str) -> tuple[bool, str]:
    quotes = record.get("evidence_quotes")
    if not isinstance(quotes, dict):
        return False, "evidence_quotes is missing"
    for field, quote in quotes.items():
        if not isinstance(quote, str) or not quote.strip() or quote.casefold() not in report.casefold():
            return False, f"quote for {field!r} is missing or absent from report"
    return True, "source-bound extraction; human review required"


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract up to 400 existing franchise reports with a local Ollama model.")
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--limit", type=int, default=400)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be at least 1")

    reports = sorted(args.reports_dir.rglob("*.txt"))
    existing = {path.stem for path in args.output_dir.glob("*.json")} if args.output_dir.exists() else set()
    pending = [(path, report_name(path)) for path in reports if slugify(report_name(path)) not in existing]
    if args.dry_run:
        print(json.dumps({"reports_found": len(reports), "already_extracted": len(existing), "pending": len(pending), "will_process": min(len(pending), args.limit), "limit": args.limit, "note": "No model call was made."}))
        return 0

    check_model(args.model)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    processed = accepted = 0
    for path, name in pending[:args.limit]:
        report = path.read_text(encoding="utf-8", errors="replace")
        try:
            record = extract(report, name, args.model)
            valid, review_status = validate(record, report)
        except Exception as exc:
            record, valid, review_status = {}, False, f"extraction failed: {exc}"
        payload = {"franchise": name, "slug": slugify(name), "source_report": str(path.relative_to(ROOT)), "model": args.model, "valid": valid, "review_status": review_status, "extraction": record}
        (args.output_dir / f"{payload['slug']}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        processed += 1
        accepted += int(valid)
        print(json.dumps({"processed": processed, "accepted": accepted, "brand": name}))
    print(json.dumps({"processed": processed, "accepted": accepted, "remaining": max(0, len(pending) - processed), "note": "No browsing, emailing, or source-report edits occurred."}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
