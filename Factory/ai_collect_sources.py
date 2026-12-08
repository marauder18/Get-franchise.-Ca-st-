"""AI-assisted S2 research collector for GetFranchise.

It captures permitted public source pages, optionally asks a local Ollama model
to extract candidate claims with quotations, and never writes site data.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urljoin

from ai_evidence import CANADIAN_SCOPES, DEFAULT_OLLAMA_MODEL, DEFAULT_OLLAMA_URL, MAX_MODEL_SOURCE_CHARS, SOURCE_TYPES, atomic_json, canadian_money_supported, claim_supported, discover, ensure_ollama_model, fetch_public_html, ollama_json, slugify, source_domain, today, utc_now


ROOT = Path(__file__).resolve().parent
DEFAULT_QUEUE = ROOT.parent / "output" / "franchises" / "GETFRANCHISE_RESEARCH_PRIORITY_2026-07-18.csv"
DEFAULT_OUTPUT_ROOT = ROOT / "workspace" / "ai_research"
TARGET_FIELDS = ["profile.founded", "profile.headquarters", "profile.canadian_owned", "profile.industry", "profile.category", "profile.cuisine", "locations.units_canada", "financials.initial_investment", "financials.franchise_fee", "financials.royalty", "financials.marketing_fee", "financials.liquid_capital", "financials.auv"]
REPORT_ROOT = ROOT.parent / "output" / "franchises"
QUALITY_SOURCE_TYPES = {"official", "disclosure", "government", "legal", "directory"}
REPORT_FIELD_MAP = {
    "Founded": ("profile.founded", 2), "HQ": ("profile.headquarters", 2), "Canadian Owned": ("profile.canadian_owned", 2),
    "Industry": ("profile.industry", 2), "Category / Service": ("profile.category", 2), "Franchising in Canada": ("profile.franchising_canada", 2),
    "Franchising Internationally": ("profile.franchising_internationally", 2), "Total Canadian Units": ("locations.units_canada", 2),
    "Total International Units": ("locations.units_international", 2), "Systemwide Revenue": ("financials.systemwide_revenue", 2),
    "Average Unit Revenue": ("financials.auv", 3), "Total Investment Range": ("financials.initial_investment", 3),
    "Openings 12mo": ("locations.openings_12mo", 2), "Closures 12mo": ("locations.closures_12mo", 2),
    "Net Growth %": ("locations.net_growth_pct", 2), "3-Year Unit Trend": ("locations.unit_trend_3y", 2),
    "Franchise Fee": ("financials.franchise_fee", 3), "Royalty %": ("financials.royalty", 3),
    "Marketing Fund %": ("financials.marketing_fee", 3), "Min Liquid Capital": ("financials.liquid_capital", 3),
    "Min Net Worth": ("financials.net_worth", 3), "Term Length": ("financials.term_length", 3),
    "Territory Protection": ("financials.territory_protection", 3), "Franchisor Financing": ("financials.franchisor_financing", 3),
    "Technology Fee": ("financials.technology_fee", 3), "Training Fee": ("financials.training_fee", 3),
    "Renewal Fee": ("financials.renewal_fee", 3), "Transfer Fee": ("financials.transfer_fee", 3),
    "Other Mandatory Fees": ("financials.other_mandatory_fees", 3), "Item 19 Avg Revenue": ("financials.item19_avg_revenue", 3),
    "Item 19 Gross Profit": ("financials.item19_gross_profit", 3), "Item 19 Net Profit": ("financials.item19_net_profit", 3),
    "Payback": ("financials.payback", 3), "Profit Margin": ("financials.profit_margin", 3),
    "Market saturation": ("locations.market_saturation", 4), "Differentiation": ("locations.differentiation", 4), "Threat level": ("locations.threat_level", 4),
    "Google Rating": ("signals.google_rating", 5), "Review Volume": ("signals.review_volume", 5),
    "Customer Sentiment Trend": ("signals.customer_sentiment", 5), "Franchisee Satisfaction": ("signals.franchisee_satisfaction", 5),
    "Training Quality": ("signals.training_quality", 5), "Support Quality": ("signals.support_quality", 5),
    "Litigation History 5yr": ("signals.litigation_history", 5),
}
PROVINCE_CODES = {"BC", "Alberta", "SK", "MB", "Ontario", "Quebec", "NB", "NS", "PE", "NL"}
FIELD_TERMS = {
    "profile.founded": ("founded", "established", "since"),
    "profile.headquarters": ("head office", "headquarters", "based in"),
    "profile.canadian_owned": ("canadian owned", "canadian company"),
    "profile.industry": ("industry", "restaurant", "retail", "service"),
    "profile.category": ("category", "restaurant", "franchise"),
    "profile.cuisine": ("cuisine", "menu", "food"),
    "locations.units_canada": ("canadian locations", "locations in canada", "canada locations", "restaurants in canada"),
    "financials.initial_investment": ("initial investment", "total investment", "investment range", "startup cost"),
    "financials.franchise_fee": ("franchise fee", "initial fee"),
    "financials.royalty": ("royalty", "royalties"),
    "financials.marketing_fee": ("marketing fee", "advertising fee", "marketing fund"),
    "financials.liquid_capital": ("liquid capital", "liquid assets", "cash requirement"),
    "financials.auv": ("average unit volume", "average sales", "annual sales", "unit revenue"),
}
SYSTEM_PROMPT = (
    "You are an evidence extraction assistant for a Canadian franchise research database. "
    "Use only supplied archived source excerpts. Do not search, infer, calculate, or fill gaps. "
    "A candidate must have a supporting quote from one supplied source ID. Never claim verification. "
    "Return only A-level Canadian evidence: official, disclosure, government, legal, or directory sources at reliability 80-100 and Canadian scope yes. "
    "Treat U.S. FDD and USD information as context only, not Canadian investment evidence. Return JSON only."
)


def read_queue(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def parse_fields(value: str | None) -> list[str]:
    if not value:
        return TARGET_FIELDS
    fields = [item.strip() for item in value.split(",") if item.strip()]
    if not fields:
        raise ValueError("--fields must contain at least one field ID")
    return fields


def report_gap_metadata(row: dict[str, str], fields_override: list[str] | None = None) -> tuple[list[str], list[dict[str, Any]], str]:
    """Read the founder's report, preserving its exact field IDs and gap boundary."""
    relative_path = row.get("report_path", "").strip()
    report_path = REPORT_ROOT / relative_path
    if not relative_path or not report_path.exists():
        return (fields_override or TARGET_FIELDS), [], "report file was not found"
    text = report_path.read_text(encoding="utf-8", errors="replace")
    if any(f"{number}. " not in text for number in range(1, 10)):
        return (fields_override or TARGET_FIELDS), [], "report does not match the nine-section template"
    gaps: list[dict[str, Any]] = []
    current_section = 0
    for raw_line in text.splitlines():
        heading = re.match(r"^(\d+)\. ", raw_line)
        if heading:
            current_section = int(heading.group(1))
            continue
        match = re.match(r"^- (?P<label>[^:]+): (?P<value>.+)$", raw_line)
        if not match:
            continue
        label, value = match.group("label").strip(), match.group("value").strip()
        mapping = REPORT_FIELD_MAP.get(label)
        if current_section == 4 and label in PROVINCE_CODES:
            mapping = (f"locations.provinces.{label.lower()}", 4)
        if not mapping or not re.search(r"not verified|not available|estimated", value, re.IGNORECASE):
            continue
        field_id, section = mapping
        gaps.append({"field_id": field_id, "section": section, "current_value": value, "placeholder": value})
    if fields_override:
        requested = set(fields_override)
        gaps = [gap for gap in gaps if gap["field_id"] in requested]
    unique_gaps = {gap["field_id"]: gap for gap in gaps}
    gaps = list(unique_gaps.values())
    fields = list(unique_gaps)
    return fields, gaps, ""


def select_brands(rows: list[dict[str, str]], brand: str | None, limit: int, queue_name: str) -> list[dict[str, str]]:
    if brand:
        wanted = slugify(brand)
        selected = [row for row in rows if slugify(row.get("brand", "")) == wanted]
        if not selected:
            raise ValueError(f"{brand!r} was not found in {queue_name}")
        return selected
    return rows[:limit]


def search_queries(brand: str) -> list[str]:
    return [f'"{brand}" Canada franchise official', f'"{brand}" franchise investment Canada', f'"{brand}" franchise fee royalty']


def official_url_guesses(brand: str) -> list[dict[str, str]]:
    """Try likely first-party domains before a search provider; redirects are recorded."""
    normalized = brand.lower().replace("candidate", "").replace("canada", "").strip()
    dashed = slugify(normalized)
    compact = dashed.replace("-", "")
    labels = [dashed, compact]
    urls: list[dict[str, str]] = []
    for suffix in (".com", ".ca"):
        for label in dict.fromkeys(item for item in (compact, dashed) if item):
            urls.append({"title": "Likely official brand domain", "url": f"https://{label}{suffix}/"})
    return urls


def source_type_hint(url: str) -> str:
    domain = source_domain(url)
    if domain.endswith((".gc.ca", ".gov", ".gov.bc.ca", ".ontario.ca", ".gov.mb.ca", ".gnb.ca", ".canlii.org")):
        return "government"
    if any(token in domain for token in ("frandata", "franchisebusinessreview", "franchisedirect", "cfa.ca")):
        return "directory"
    if any(token in domain for token in ("globeandmail", "financialpost", "cbc.ca", "bnnbloomberg", "ctvnews")):
        return "news"
    return "other"


def load_source_manifest(path: Path | None) -> dict[str, dict[str, Any]]:
    """Load human-reviewed source classifications.

    Discovery and a local model can find a page or quote it, but neither can
    establish that a domain is an official Canadian franchisor source.  That
    judgement is deliberately kept in a small, reviewable local manifest.
    """
    if path is None:
        return {}
    document = json.loads(path.read_text(encoding="utf-8"))
    entries = document.get("sources", document) if isinstance(document, dict) else document
    if not isinstance(entries, list):
        raise ValueError("--source-manifest must be a JSON array or an object with a sources array")
    manifest: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"source manifest entry {index} must be an object")
        url = str(item.get("url", "")).strip()
        source_type = str(item.get("type", "")).lower()
        canadian_scope = str(item.get("canadian_scope", "")).lower()
        try:
            reliability = int(item.get("reliability", 0))
        except (TypeError, ValueError):
            reliability = 0
        if not url or source_type not in SOURCE_TYPES or canadian_scope not in CANADIAN_SCOPES or not 10 <= reliability <= 100:
            raise ValueError(f"source manifest entry {index} needs url, valid type, Canadian scope, and reliability 10-100")
        reviewed_by = str(item.get("reviewed_by", "")).strip()
        if not reviewed_by or reviewed_by.upper().startswith("PENDING"):
            raise ValueError(f"source manifest entry {index} must name the reviewer; pending entries cannot be used")
        manifest[url.rstrip("/")] = {
            "type": source_type,
            "canadian_scope": canadian_scope,
            "reliability": reliability,
            "reviewed_by": reviewed_by,
        }
    return manifest


def source_classification(source: dict[str, Any]) -> dict[str, Any]:
    """Return only a human-reviewed classification; unknown pages stay weak."""
    classification = source.get("classification")
    if isinstance(classification, dict):
        return classification
    return {"type": "other", "canadian_scope": "unknown", "reliability": 10, "reviewed_by": "unclassified"}


def archive_sources(brand: str, leads: list[dict[str, str]], snapshots_dir: Path, max_sources: int, pause_seconds: float, source_timeout: int, source_manifest: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Fetch a bounded lead set and preserve every accepted page before AI use."""
    accepted: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    pending = list(leads)
    seen_urls: set[str] = set()
    fetched_per_domain: dict[str, int] = {}
    brand_dir = snapshots_dir / slugify(brand)
    while pending and len(accepted) < max_sources:
        lead = pending.pop(0)
        if lead["url"] in seen_urls:
            continue
        seen_urls.add(lead["url"])
        domain = source_domain(lead["url"])
        if fetched_per_domain.get(domain, 0) >= 2:
            continue
        try:
            page = fetch_public_html(lead["url"], timeout=source_timeout)
        except (ValueError, OSError) as error:
            failures.append({"url": lead["url"], "reason": str(error)})
            if pause_seconds:
                time.sleep(pause_seconds)
            continue
        text = str(page["text"]).strip()
        if len(text) < 160:
            failures.append({"url": lead["url"], "reason": "page contained too little extractable text"})
            continue
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if any(source["content_sha256"] == digest or source["url"] == page["url"] for source in accepted):
            # A redirect or anchor link can return the homepage again. Preserve
            # one immutable snapshot instead of presenting duplicate evidence.
            continue
        snapshot = brand_dir / f"{digest[:20]}.txt"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(text + "\n", encoding="utf-8")
        classification = source_manifest.get(str(page["url"]).rstrip("/"), {"type": "other", "canadian_scope": "unknown", "reliability": 10, "reviewed_by": "unclassified"})
        accepted.append({
            "source_id": f"src_{len(accepted) + 1}", "url": page["url"], "domain": source_domain(page["url"]),
            "title": page["title"] or lead["title"], "source_type_hint": source_type_hint(page["url"]),
            "classification": classification,
            "retrieved_at": utc_now(), "http_status": page["status"], "content_sha256": digest,
            "snapshot_path": str(snapshot), "text_chars": len(text),
        })
        final_domain = source_domain(page["url"])
        fetched_per_domain[final_domain] = fetched_per_domain.get(final_domain, 0) + 1
        for href, label in page.get("links", []):
            link = urljoin(page["url"], href)
            if source_domain(link) == final_domain and ("franchis" in label.lower() or "franchis" in link.lower()):
                pending.append({"title": f"Franchise link from {page['title'] or final_domain}", "url": link})
        if pause_seconds:
            time.sleep(pause_seconds)
    return accepted, failures


def evidence_excerpt(text: str, fields: list[str], budget: int) -> str:
    """Select field-relevant, readable windows instead of blindly taking page top copy."""
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= budget:
        return compact
    windows: list[str] = []
    seen: set[str] = set()
    # Cost and fee claims carry the greatest consumer-risk if extracted
    # incorrectly.  Put those passages in the constrained local-model context
    # before descriptive profile fields while retaining the caller's order
    # within each class.
    prioritized_fields = sorted(
        fields,
        key=lambda field_id: (
            0 if field_id.startswith("financials.") else 1 if field_id.startswith("locations.") else 2,
            fields.index(field_id),
        ),
    )
    for field_id in prioritized_fields:
        for term in FIELD_TERMS.get(field_id, (field_id.rsplit(".", 1)[-1].replace("_", " "),)):
            match = re.search(re.escape(term), compact, re.IGNORECASE)
            if not match:
                continue
            # On very small context budgets, keeping a fixed 110-character
            # lead-in would cut the matched term back out during final trim.
            lead_in = min(110, max(20, budget // 3))
            start = max(0, match.start() - lead_in)
            end = min(len(compact), match.end() + max(80, budget - lead_in))
            window = compact[start:end].strip()
            key = window.lower()
            if key not in seen:
                windows.append(window)
                seen.add(key)
            if sum(len(item) + 2 for item in windows) >= budget:
                return "\n\n".join(windows)[:budget]
    # Keep a little document context when no requested-field language occurs.
    return ("\n\n".join(windows) + ("\n\n" if windows else "") + compact[:budget])[:budget]


def candidate_prompt(brand: str, fields: list[str], sources: list[dict[str, Any]]) -> str:
    excerpts = []
    # Three excerpts plus the JSON instructions must fit the local model's
    # 4k context window.  The complete snapshots remain archived separately.
    per_source_budget = max(300, min(MAX_MODEL_SOURCE_CHARS, 1_800 // max(1, len(sources))))
    for source in sources:
        archived_text = Path(source["snapshot_path"]).read_text(encoding="utf-8", errors="replace")
        text = evidence_excerpt(archived_text, fields, per_source_budget)
        excerpts.append({"source_id": source["source_id"], "url": source["url"], "title": source["title"], "source_type_hint": source["source_type_hint"], "classification": source_classification(source), "excerpt": text})
    return json.dumps({
        "task": "Extract all defensible candidate claims. Multiple candidates for the same field are allowed when different sources state values. Copy each source's supplied classification exactly; never upgrade an unclassified source.",
        "brand": brand, "target_fields": fields,
        "reliability_guide": {"disclosure_or_legal": "95-100", "government": "90-95", "official_company": "85-95", "franchise_directory": "80-90", "established_news": "70-85", "other": "10-69"},
        "required_response": {"candidate_claims": [{"field_id": "one supplied target field", "value": "directly stated value only", "source_id": "one supplied source ID", "quote": "supporting source passage", "source_type": "official|disclosure|government|legal|directory|news|other", "canadian_scope": "yes|no|unknown", "reliability": "integer 10-100", "scoring_eligible": "boolean; false for U.S./USD/FDD-only or uncertain Canadian terms", "note": "short scope/currency/date caveat"}], "unfilled_gaps": ["target field IDs"]},
        "sources": excerpts,
    }, ensure_ascii=False)


def validate_candidates(response: dict[str, Any], fields: list[str], sources: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    source_by_id = {source["source_id"]: source for source in sources}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    for index, item in enumerate(response.get("candidate_claims", []), start=1):
        if not isinstance(item, dict):
            rejected.append({"candidate": str(index), "reason": "candidate was not an object"})
            continue
        field_id, source_id = str(item.get("field_id", "")).strip(), str(item.get("source_id", "")).strip()
        value, quote = str(item.get("value", "")).strip(), str(item.get("quote", "")).strip()
        source = source_by_id.get(source_id)
        if field_id not in fields:
            rejected.append({"candidate": str(index), "reason": "field ID is not in the requested target set"})
            continue
        if not source or not value:
            rejected.append({"candidate": str(index), "reason": "missing supported source ID or value"})
            continue
        snapshot_text = Path(source["snapshot_path"]).read_text(encoding="utf-8", errors="replace")
        if not claim_supported(value, quote, snapshot_text):
            rejected.append({"candidate": str(index), "reason": "claimed value was not stated in the archived supporting quote"})
            continue
        source_type, canadian_scope = str(item.get("source_type", "other")).lower(), str(item.get("canadian_scope", "unknown")).lower()
        try:
            reliability = int(item.get("reliability", 0))
        except (TypeError, ValueError):
            reliability = 0
        if source_type not in SOURCE_TYPES or canadian_scope not in CANADIAN_SCOPES or not 10 <= reliability <= 100:
            rejected.append({"candidate": str(index), "reason": "source type, Canadian scope, or reliability failed validation"})
            continue
        classification = source_classification(source)
        if (source_type, canadian_scope, reliability) != (
            classification.get("type"),
            classification.get("canadian_scope"),
            classification.get("reliability"),
        ):
            rejected.append({"candidate": str(index), "reason": "candidate classification does not match the local source manifest"})
            continue
        if source_type not in QUALITY_SOURCE_TYPES or reliability < 80 or canadian_scope != "yes":
            rejected.append({"candidate": str(index), "reason": "below A-level Canadian evidence threshold"})
            continue
        if not canadian_money_supported(field_id, value, quote):
            rejected.append({"candidate": str(index), "reason": "monetary claim does not explicitly establish CAD"})
            continue
        accepted.append({
            "claim_id": f"claim_{len(accepted) + 1}", "field_id": field_id, "value": value, "source_id": source_id,
            "source": {
                "name": source["title"], "url": source["url"], "domain": source["domain"], "access_date": today(),
                "reliability": reliability, "type": source_type, "canadian_scope": canadian_scope,
                "classification_reviewed_by": classification.get("reviewed_by", ""),
            },
            "quote": quote, "scoring_eligible": bool(item.get("scoring_eligible", False)), "note": str(item.get("note", "")).strip(), "status": "candidate",
        })
    return accepted, rejected


def collect_brand(row: dict[str, str], output_root: Path, fields_override: list[str] | None, args: argparse.Namespace) -> dict[str, Any]:
    brand = row["brand"].strip()
    fields, report_gaps, template_issue = report_gap_metadata(row, fields_override)
    if template_issue == "report file was not found" and args.allow_new_candidates:
        # A new candidate has no founder report yet.  It may enter the
        # research-only collection queue with the standard target fields, but
        # it has no report contract and therefore cannot be published from
        # this stage.
        fields, report_gaps, template_issue = (fields_override or TARGET_FIELDS), [], ""
    if template_issue:
        return {"brand": brand, "error": template_issue, "sources": 0, "candidates": 0}
    seed_urls = [url.strip() for url in str(row.get("seed_url", "")).split("|") if url.strip()]
    leads: list[dict[str, str]] = (
        official_url_guesses(brand)
        + [{"title": "Research-queue public source", "url": url} for url in seed_urls]
        + [{"title": "Founder-provided public source", "url": url} for url in args.lead_url]
    )
    discovery_failures: list[dict[str, str]] = []
    seen_urls: set[str] = {lead["url"] for lead in leads}
    queries = search_queries(brand)
    for query in queries:
        try:
            for lead in discover(query, limit=args.leads_per_query, pause_seconds=args.request_pause):
                if lead["url"] not in seen_urls:
                    leads.append(lead)
                    seen_urls.add(lead["url"])
        except (ValueError, OSError) as error:
            discovery_failures.append({"query": query, "reason": str(error)})
    sources, fetch_failures = archive_sources(brand, leads, output_root / "snapshots", args.max_sources, args.request_pause, args.source_timeout, args.source_manifest)
    review_packet = {"system": SYSTEM_PROMPT, "request": json.loads(candidate_prompt(brand, fields, sources))}
    packet_path = output_root / "review_packets" / f"{slugify(brand)}.json"
    atomic_json(packet_path, review_packet)
    response = {"candidate_claims": []}
    local_model_error = ""
    source_domains = {source["domain"] for source in sources}
    # Extract from every archived source.  S3, not the extractor, decides
    # whether the brand has the three independent Canadian domains required to
    # advance.  This ensures missing data is surfaced early without lowering
    # the publication gate.
    model_attempted = bool(sources)
    local_model_used = False
    if model_attempted:
        try:
            with args.model_lock:
                response = ollama_json(SYSTEM_PROMPT, candidate_prompt(brand, fields, sources), model=args.ollama_model, base_url=args.ollama_url)
            local_model_used = True
        except (RuntimeError, ValueError) as error:
            local_model_error = str(error)
    candidates, rejected = validate_candidates(response, fields, sources)
    sections = {gap["field_id"]: gap["section"] for gap in report_gaps}
    for candidate in candidates:
        candidate["section"] = sections.get(candidate["field_id"])
    covered = {candidate["field_id"] for candidate in candidates}
    document = {
        "schema_version": "1.0", "kind": "ai_collection", "created_at": utc_now(), "brand": brand, "brand_queue_row": row,
        "report_contract": {"report_path": row.get("report_path", ""), "template_ok": True, "gaps": report_gaps},
        "target_fields": fields, "queries": queries, "official_url_guesses": official_url_guesses(brand), "sources": sources, "candidate_claims": candidates,
        "unfilled_gaps": sorted(set(fields) - covered), "low_source_alert": len({source["domain"] for source in sources}) < 3,
        "rejected_ai_candidates": rejected, "review_packet": str(packet_path), "failures": {"discovery": discovery_failures, "fetch": fetch_failures, "local_model": local_model_error},
        "safety": "Candidate evidence only. No claim is verified and this file cannot update the website export.",
    }
    document["local_model_extraction"] = {
        "model": args.ollama_model if local_model_used else None,
        "attempted": model_attempted,
        "raw_candidate_count": len(response.get("candidate_claims", [])) if isinstance(response.get("candidate_claims"), list) else 0,
        # Keep Qwen's original research-only response even when a claim fails
        # the evidence gate.  That makes every extraction auditable without
        # allowing an unclassified or unsupported claim into candidate_claims.
        "raw_response": response if local_model_used else None,
        "validation_boundary": "Raw model output is not verified, scoring-eligible, or publishable. Use only candidate_claims after source review.",
    }
    document["quality_intake"] = {
        "report_gap_count": len(report_gaps),
        "a_level_candidate_count": len(candidates),
        "distinct_source_domains": len(source_domains),
        "local_model": args.ollama_model if local_model_used else None,
        "local_model_used": local_model_used,
        "status": "READY_FOR_S3" if len(candidates) and len(source_domains) >= 3 else "HOLD_FOR_MORE_INDEPENDENT_CANADIAN_EVIDENCE",
    }
    output = output_root / "collection" / f"{slugify(brand)}.json"
    atomic_json(output, document)
    result = {"brand": brand, "output": str(output), "review_packet": str(packet_path), "sources": len(sources), "candidates": len(candidates), "local_model_error": local_model_error}
    if model_attempted and local_model_error:
        result["error"] = local_model_error
    elif not sources:
        result["error"] = "no public source pages could be archived; local extraction was not possible"
    return result


def collect_safely(row: dict[str, str], output_root: Path, fields_override: list[str] | None, args: argparse.Namespace) -> dict[str, Any]:
    try:
        existing = output_root / "collection" / f"{slugify(row.get('brand', ''))}.json"
        if args.resume and existing.exists():
            previous = json.loads(existing.read_text(encoding="utf-8"))
            if previous.get("kind") == "ai_collection" and previous.get("brand_queue_row", {}).get("report_path") == row.get("report_path"):
                return {"brand": row.get("brand", "Unknown brand"), "output": str(existing), "skipped": True, "sources": len(previous.get("sources", [])), "candidates": len(previous.get("candidate_claims", []))}
        return collect_brand(row, output_root, fields_override, args)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        return {"brand": row.get("brand", "Unknown brand"), "error": str(error), "sources": 0, "candidates": 0}


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture public-source evidence with required local-Qwen candidate extraction. It never publishes data.")
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE, help="Research-priority CSV containing a brand column.")
    parser.add_argument("--brand", help="Run one exact brand from the queue.")
    parser.add_argument("--limit", type=int, default=10, help="Number of queue brands when --brand is omitted.")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent source-collection workers; local-model calls remain one at a time for quality.")
    parser.add_argument("--fields", help="Optional comma-separated field IDs. Without this, every report's actual unresolved fields are used.")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--max-sources", type=int, default=6)
    parser.add_argument("--leads-per-query", type=int, default=6)
    parser.add_argument("--request-pause", type=float, default=1.0, help="Seconds between discovery requests.")
    parser.add_argument("--source-timeout", type=int, default=12, help="Maximum seconds for each public source or robots request.")
    parser.add_argument("--ollama-model", default=DEFAULT_OLLAMA_MODEL, help=f"Required local Ollama extraction model (default: {DEFAULT_OLLAMA_MODEL}). No API key is used.")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="Local Ollama server URL.")
    parser.add_argument("--lead-url", action="append", default=[], help="Extra permitted public source URL; repeat for independent sources. Use only with --brand.")
    parser.add_argument("--resume", action="store_true", help="Skip brands that already have a collection artifact for the same report path.")
    parser.add_argument("--source-manifest", type=Path, help="Human-reviewed JSON source classifications. Required before a source can be A-level evidence.")
    parser.add_argument("--allow-new-candidates", action="store_true", help="Allow queue rows without a report only for research-only collection; they cannot be published from this stage.")
    args = parser.parse_args()
    if args.limit < 1 or args.workers < 1 or args.workers > 8 or args.max_sources < 1 or args.leads_per_query < 1 or args.source_timeout < 3 or args.request_pause < 0:
        parser.error("limits must be positive, workers must be 1-8, source timeout must be at least 3 seconds, and request pause cannot be negative")
    if not args.queue.exists():
        parser.error(f"queue not found: {args.queue}")
    try:
        fields = parse_fields(args.fields) if args.fields else None
        selected = select_brands(read_queue(args.queue), args.brand, args.limit, args.queue.name)
        if args.lead_url and len(selected) != 1:
            raise ValueError("--lead-url is allowed only for one brand at a time")
        ensure_ollama_model(args.ollama_model, base_url=args.ollama_url)
        args.model_lock = Lock()
        args.source_manifest = load_source_manifest(args.source_manifest)
        if args.workers == 1 or len(selected) == 1:
            results = [collect_safely(row, args.output_root, fields, args) for row in selected]
        else:
            with ThreadPoolExecutor(max_workers=min(args.workers, len(selected))) as executor:
                results = list(executor.map(lambda row: collect_safely(row, args.output_root, fields, args), selected))
    except (ValueError, RuntimeError, OSError) as error:
        print(f"collection failed: {error}", file=sys.stderr)
        return 1
    summary = {
        "created_at": utc_now(), "requested": len(selected), "completed": sum("error" not in result for result in results),
        "skipped": sum(bool(result.get("skipped")) for result in results), "errors": sum("error" in result for result in results),
        "sources_archived": sum(int(result.get("sources", 0)) for result in results), "a_level_candidates": sum(int(result.get("candidates", 0)) for result in results),
        "quality_note": "A completed batch is not publication-ready. Only S3 records with independent A-level Canadian evidence can move forward.",
    }
    summary_path = args.output_root / "batch_summaries" / f"collection-{utc_now().replace(':', '').replace('+00:00', 'Z')}.json"
    atomic_json(summary_path, {"summary": summary, "results": results})
    print(json.dumps({"results": results, "summary": summary, "summary_path": str(summary_path), "note": "Qwen extraction is local-only; no cloud API or key is used. Failed source capture or model extraction returns a non-zero exit code."}, indent=2))
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
