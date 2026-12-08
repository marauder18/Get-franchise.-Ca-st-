"""High-volume, no-key public-web evidence collector for local franchise reports.

This is a collection tool, not a publishing tool. It starts with URLs already
recorded in each local report, checks robots.txt before every page request,
archives permitted responses, and writes deterministic passages around
franchise terms. It uses only Python's standard library and local helpers --
no API, account, package, model, or payment is required.

Examples:
    python bulk_free_research.py --limit 500 --workers 4 --resume
    python bulk_free_research.py --brand "SUBWAY CANADA" --max-sources 5
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ai_evidence import atomic_json, fetch_public_html, slugify, source_domain, utc_now


ROOT = Path(__file__).resolve().parent
DEFAULT_REPORTS = ROOT.parent / "output" / "franchises"
DEFAULT_OUTPUT = ROOT / "workspace" / "free_research"
LEDGER_RE = re.compile(r"^- (?P<field>[^:]+): (?P<value>.*?) \| Source: (?P<url>https?://\S+)", re.MULTILINE)
URL_RE = re.compile(r"https?://[^\s|]+")
URL_TRIM = ".,;:)]}"
FIELD_TERMS: dict[str, tuple[str, ...]] = {
    "total investment": ("total investment", "initial investment", "investment range", "startup cost"),
    "franchise fee": ("franchise fee", "initial franchise fee", "initial fee"),
    "royalty": ("royalty", "royalties", "royalty fee"),
    "marketing fund": ("marketing fund", "marketing fee", "advertising fee", "ad fund"),
    "liquid capital": ("liquid capital", "liquid assets", "cash requirement"),
    "net worth": ("net worth",),
    "average unit revenue": ("average unit volume", "average unit revenue", "average sales", "annual sales"),
    "total canadian units": ("canadian locations", "locations in canada", "canadian units", "canada locations"),
    "founded": ("founded", "established", "since"),
    "hq": ("headquarters", "head office", "based in"),
    "term length": ("term length", "franchise term", "agreement term"),
}
DATA_FIELDS: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("financials.initial_investment", "Total investment", FIELD_TERMS["total investment"], "money"),
    ("financials.franchise_fee", "Franchise fee", FIELD_TERMS["franchise fee"], "money"),
    ("financials.royalty", "Royalty", FIELD_TERMS["royalty"], "percent"),
    ("financials.marketing_fee", "Marketing fee", FIELD_TERMS["marketing fund"], "percent"),
    ("financials.liquid_capital", "Liquid capital", FIELD_TERMS["liquid capital"], "money"),
    ("financials.net_worth", "Net worth", FIELD_TERMS["net worth"], "money"),
    ("financials.auv", "Average unit revenue", FIELD_TERMS["average unit revenue"], "money"),
    ("financials.term_length", "Term length", FIELD_TERMS["term length"], "years"),
    ("locations.units_canada", "Canadian units", FIELD_TERMS["total canadian units"], "count"),
    ("profile.founded", "Founded", FIELD_TERMS["founded"], "year"),
)
MONEY_RE = re.compile(r"(?:(?:CAD|CAN|C)\s*)?(?:\$\s*)?\d[\d,]*(?:\.\d+)?(?:\s*(?:-|–|to)\s*(?:(?:CAD|CAN|C)\s*)?(?:\$\s*)?\d[\d,]*(?:\.\d+)?)?\s*(?:CAD|Canadian dollars?|USD|US dollars?)?", re.IGNORECASE)
PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*%")
YEAR_RE = re.compile(r"\b(?:18|19|20)\d{2}\b")
YEARS_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:years?|yrs?)\b", re.IGNORECASE)
COUNT_RE = re.compile(r"\b\d[\d,]*\b")


@dataclass(frozen=True)
class LedgerEntry:
    field_label: str
    value: str
    url: str


class DomainPacer:
    """Apply a minimum interval per domain while allowing unrelated domains in parallel."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.lock = threading.Lock()
        self.next_allowed: dict[str, float] = {}

    def wait(self, url: str) -> None:
        domain = source_domain(url) or "unknown"
        with self.lock:
            now = time.monotonic()
            allowed = self.next_allowed.get(domain, now)
            delay = max(0.0, allowed - now)
            self.next_allowed[domain] = max(now, allowed) + self.seconds
        if delay:
            time.sleep(delay)


def ledger_entries(report_path: Path) -> list[LedgerEntry]:
    """Read existing field-linked and Sources-section URLs; never invent a URL."""
    text = report_path.read_text(encoding="utf-8", errors="replace")
    entries: list[LedgerEntry] = []
    seen_urls: set[str] = set()
    for match in LEDGER_RE.finditer(text):
        url = match.group("url").rstrip(URL_TRIM)
        if urlparse(url).scheme in {"http", "https"}:
            entries.append(LedgerEntry(match.group("field").strip(), match.group("value").strip(), url))
            seen_urls.add(url)
    # Older reports often have a useful Sources section without tying every URL
    # to an individual field.  Treat those as unclassified discovery leads, not
    # as evidence for any report value.
    sources_section = re.split(r"^9\. SOURCES\s*$", text, flags=re.MULTILINE)
    if len(sources_section) > 1:
        for raw_url in URL_RE.findall(sources_section[-1]):
            url = raw_url.rstrip(URL_TRIM)
            if urlparse(url).scheme in {"http", "https"} and url not in seen_urls:
                entries.append(LedgerEntry("source discovery", "", url))
                seen_urls.add(url)
    return entries


def domain_guess_entries(brand: str) -> list[LedgerEntry]:
    """Make bounded discovery leads; a fetched page must still name the brand."""
    stem = re.sub(r"\b(?:canada|candidate|franchise)\b", "", brand, flags=re.IGNORECASE)
    dashed = slugify(stem)
    compact = dashed.replace("-", "")
    leads: list[LedgerEntry] = []
    for label in dict.fromkeys((compact, dashed)):
        if not label:
            continue
        for suffix in (".ca", ".com"):
            leads.append(LedgerEntry("source discovery", "", f"https://{label}{suffix}/"))
    return leads


def page_mentions_brand(brand: str, page: dict[str, Any]) -> bool:
    """Avoid archiving a guessed domain unless the resulting page identifies its brand."""
    stem = re.sub(r"\b(?:canada|candidate|franchise)\b", "", brand, flags=re.IGNORECASE)
    words = [word for word in re.findall(r"[a-z0-9]+", stem.lower()) if len(word) > 2 and word not in {"the", "and"}]
    haystack = normalized(f"{page.get('title', '')} {page.get('text', '')}").lower()
    return bool(words) and all(re.search(rf"\b{re.escape(word)}\b", haystack) for word in words)


def rank_sources(entries: list[LedgerEntry], max_sources: int) -> list[tuple[str, list[LedgerEntry]]]:
    """Favor existing source pages with core financial terms and Canada cues."""
    grouped: dict[str, list[LedgerEntry]] = defaultdict(list)
    for entry in entries:
        grouped[entry.url].append(entry)

    def score(item: tuple[str, list[LedgerEntry]]) -> tuple[int, int, str]:
        url, linked = item
        text = url.lower()
        canada_bonus = 3 if any(token in text for token in ("canada", ".ca", "franchisecanada")) else 0
        franchise_bonus = 2 if "franchis" in text else 0
        financial_terms = ("investment", "franchise fee", "royalty", "marketing", "liquid", "net worth", "revenue", "term")
        financial_weight = sum(30 for entry in linked if any(term in entry.field_label.lower() for term in financial_terms))
        return (financial_weight + len(linked) * 10 + canada_bonus + franchise_bonus, len(linked), url)

    return sorted(grouped.items(), key=score, reverse=True)[:max_sources]


def normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def field_terms(label: str) -> tuple[str, ...]:
    key = label.lower().strip()
    if key in FIELD_TERMS:
        return FIELD_TERMS[key]
    for candidate, terms in FIELD_TERMS.items():
        if candidate in key or key in candidate:
            return terms
    return (key,)


def passage(text: str, terms: tuple[str, ...], *, length: int = 440) -> str:
    """Return one readable context passage around a source term, if present."""
    compact = normalized(text)
    for term in terms:
        match = re.search(re.escape(term), compact, re.IGNORECASE)
        if match:
            start = max(0, match.start() - 150)
            end = min(len(compact), match.end() + length - 150)
            return compact[start:end]
    return ""


def value_passage(text: str, terms: tuple[str, ...], *, length: int = 300) -> str:
    """Return only the forward field context used to parse a field's values."""
    compact = normalized(text)
    for term in terms:
        match = re.search(re.escape(term), compact, re.IGNORECASE)
        if match:
            forward = compact[match.start() : match.start() + length]
            # Financial pages commonly place several fee statements next to
            # each other. Parse only this field's sentence so a marketing fee
            # is not mistakenly assigned to a royalty field.
            return re.split(r"(?<=[.!?])\s+", forward, maxsplit=1)[0]
    return ""


def amount_tokens(value: str) -> list[str]:
    return re.findall(r"\d[\d,]*(?:\.\d+)?", value)


def ledger_matches(text: str, source_url: str, entries: list[LedgerEntry]) -> list[dict[str, Any]]:
    """Save source passages, never normalize or assert the report's values."""
    matches: list[dict[str, Any]] = []
    for entry in entries:
        if entry.field_label == "source discovery":
            continue
        quote = passage(text, field_terms(entry.field_label))
        if not quote:
            continue
        numbers = amount_tokens(entry.value)
        value_seen = bool(numbers) and all(number.replace(",", "") in quote.replace(",", "") for number in numbers[:2])
        matches.append({
            "field_label": entry.field_label,
            "reported_value": entry.value,
            "source_url": source_url,
            "quote": quote,
            "reported_number_seen_in_quote": value_seen,
            "status": "candidate_only",
        })
    return matches


def generic_matches(text: str, source_url: str, linked_entries: list[LedgerEntry]) -> list[dict[str, Any]]:
    """Extract labelled source passages when a legacy report has no field mapping."""
    mapped_labels = {entry.field_label.lower() for entry in linked_entries}
    matches: list[dict[str, Any]] = []
    for label, terms in FIELD_TERMS.items():
        if label in mapped_labels:
            continue
        quote = passage(text, terms)
        if quote:
            matches.append({
                "field_label": label,
                "reported_value": None,
                "source_url": source_url,
                "quote": quote,
                "reported_number_seen_in_quote": None,
                "status": "candidate_only",
                "extraction_method": "unmapped_source_term",
            })
    return matches


def raw_values(quote: str, kind: str) -> list[str]:
    """Return only text literally present in a source passage; no conversion or inference."""
    expression = {"money": MONEY_RE, "percent": PERCENT_RE, "year": YEAR_RE, "years": YEARS_RE, "count": COUNT_RE}[kind]
    values: list[str] = []
    for match in expression.finditer(quote):
        value = match.group(0).strip(" ,.;:")
        # A bare number is not a usable monetary amount. It must show either a
        # currency marker or dollar sign; currency remains unverified metadata.
        if kind == "money" and not any(marker in value.lower() for marker in ("$", "cad", "can", "usd", "us dollars", "canadian dollars")):
            continue
        if value and value not in values:
            values.append(value)
    return values


def franchise_data_candidates(text: str, source: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically extract direct franchise facts from one archived page.

    Values remain raw source strings.  In particular, this function never
    turns a bare dollar amount into CAD, resolves a range, or declares a source
    official.  Those decisions remain in the evidence-verification workflow.
    """
    candidates: list[dict[str, Any]] = []
    for field_id, label, terms, kind in DATA_FIELDS:
        quote = passage(text, terms)
        values = raw_values(value_passage(text, terms), kind)
        if kind == "money" and field_id != "financials.initial_investment":
            # A page can state liquid capital and net worth in one sentence.
            # The nearest amount after the field label is the only defensible
            # automated extraction for a single-value field.
            values = values[:1]
        if not values:
            continue
        candidates.append({
            "field_id": field_id,
            "field_label": label,
            "raw_values": values,
            "quote": quote,
            "source_url": source["final_url"],
            "snapshot_path": source["snapshot_path"],
            "currency_explicit": kind != "money" or any(any(marker in value.lower() for marker in ("cad", "canadian dollars", "usd", "us dollars")) for value in values),
            "status": "extracted_unverified",
        })
    return candidates


def report_record(report_path: Path, reports_dir: Path, output_root: Path, max_sources: int, pacer: DomainPacer, timeout: int, allow_domain_guesses: bool = False) -> dict[str, Any]:
    brand = report_path.stem
    entries = ledger_entries(report_path)
    if not entries and allow_domain_guesses:
        entries = domain_guess_entries(brand)
    selected = rank_sources(entries, max_sources)
    snapshots_dir = output_root / "snapshots" / slugify(brand)
    sources: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for source_url, linked_entries in selected:
        try:
            pacer.wait(source_url)
            page = fetch_public_html(source_url, timeout=timeout)
            if not page_mentions_brand(brand, page):
                raise ValueError("guessed source page did not identify the target brand")
            text = normalized(str(page["text"]))
            if len(text) < 160:
                raise ValueError("page contained too little extractable text")
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            snapshot = snapshots_dir / f"{digest[:20]}.txt"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_text(text + "\n", encoding="utf-8")
            sources.append({
                "requested_url": source_url, "final_url": page["url"], "domain": source_domain(str(page["url"])),
                "title": page["title"], "http_status": page["status"], "retrieved_at": utc_now(),
                "content_sha256": digest, "snapshot_path": str(snapshot),
                "ledger_fields": [entry.field_label for entry in linked_entries],
            })
            candidates.extend(ledger_matches(text, str(page["url"]), linked_entries))
            candidates.extend(generic_matches(text, str(page["url"]), linked_entries))
        except (OSError, ValueError) as error:
            failures.append({"url": source_url, "reason": str(error)})
    franchise_data = [candidate for source in sources for candidate in franchise_data_candidates(Path(source["snapshot_path"]).read_text(encoding="utf-8", errors="replace"), source)]
    record = {
        "schema_version": "1.0", "kind": "free_public_research_collection", "created_at": utc_now(), "brand": brand,
        "report_path": str(report_path.relative_to(reports_dir)), "source_leads_from_local_report": len(entries),
        "sources_requested": len(selected), "sources": sources, "candidate_extractions": candidates,
        "franchise_data_candidates": franchise_data, "failures": failures,
        "boundary": "Collected without an API from public pages that allowed this fetch. Candidate passages are not source classifications, Canadian verification, financial advice, or publication approval.",
    }
    output = output_root / "collection" / f"{slugify(brand)}.json"
    atomic_json(output, record)
    return {"brand": brand, "output": str(output), "sources": len(sources), "candidates": len(candidates), "failures": len(failures)}


def reextract_record(path: Path) -> dict[str, Any]:
    """Regenerate structured fields from saved snapshots without another web request."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("kind") != "free_public_research_collection":
        raise ValueError("not a free research collection")
    candidates: list[dict[str, Any]] = []
    unreadable = 0
    for source in document.get("sources", []):
        try:
            text = Path(source["snapshot_path"]).read_text(encoding="utf-8", errors="replace")
        except (KeyError, OSError):
            unreadable += 1
            continue
        candidates.extend(franchise_data_candidates(text, source))
    document["franchise_data_candidates"] = candidates
    document["structured_extracted_at"] = utc_now()
    atomic_json(path, document)
    return {"brand": document.get("brand", path.stem), "output": str(path), "franchise_data_candidates": len(candidates), "unreadable_snapshots": unreadable}


def select_reports(reports_dir: Path, brand: str | None, limit: int) -> list[Path]:
    reports = sorted(reports_dir.rglob("*.txt"))
    if brand:
        wanted = slugify(brand)
        reports = [path for path in reports if slugify(path.stem) == wanted]
        if not reports:
            raise ValueError(f"brand was not found: {brand}")
    return reports[:limit]


def corpus_totals(output_root: Path) -> dict[str, int]:
    """Report the whole resumable corpus, not merely the latest pass."""
    records = 0
    with_sources = 0
    source_pages = 0
    candidate_passages = 0
    franchise_data_candidates = 0
    for path in (output_root / "collection").glob("*.json"):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if document.get("kind") != "free_public_research_collection":
            continue
        records += 1
        source_count = len(document.get("sources", []))
        source_pages += source_count
        candidate_passages += len(document.get("candidate_extractions", []))
        franchise_data_candidates += len(document.get("franchise_data_candidates", []))
        if source_count:
            with_sources += 1
    return {"records": records, "records_with_archived_sources": with_sources, "source_pages_archived": source_pages, "candidate_passages": candidate_passages, "franchise_data_candidates": franchise_data_candidates}


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect source-led public franchise evidence with no API or paid dependency.")
    parser.add_argument("--reports", type=Path, default=DEFAULT_REPORTS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--brand", help="Run one exact local report name.")
    parser.add_argument("--limit", type=int, default=500, help="Maximum local reports to process (current workspace: 484).")
    parser.add_argument("--max-sources", type=int, default=3, help="Maximum existing-ledger source pages per brand.")
    parser.add_argument("--workers", type=int, default=4, help="Parallel brands; use 1-6 to remain respectful of source sites.")
    parser.add_argument("--domain-pause", type=float, default=1.25, help="Minimum seconds between requests to one domain.")
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--resume", action="store_true", help="Skip brands whose collection JSON already exists.")
    parser.add_argument("--retry-empty", action="store_true", help="With --resume, retry records that archived no source pages.")
    parser.add_argument("--reextract", action="store_true", help="Extract structured franchise fields from already archived snapshots only; no web request.")
    parser.add_argument("--guess-domains", action="store_true", help="For reports with no source URL, try bounded .ca/.com brand-domain leads; pages must identify the brand before archiving.")
    args = parser.parse_args()
    if not args.reports.exists():
        parser.error(f"reports directory not found: {args.reports}")
    if args.limit < 1 or args.max_sources < 1 or not 1 <= args.workers <= 6 or args.domain_pause < 0 or args.timeout < 3:
        parser.error("limit, max-sources, and timeout must be positive; workers must be 1-6; domain-pause cannot be negative")
    try:
        reports = select_reports(args.reports, args.brand, args.limit)
    except ValueError as error:
        parser.error(str(error))
    if args.reextract:
        paths = [args.output / "collection" / f"{slugify(report.stem)}.json" for report in reports]
        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(reextract_record, path): path for path in paths if path.exists()}
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except (OSError, ValueError, json.JSONDecodeError) as error:
                    results.append({"error": str(error)})
        summary = {"created_at": utc_now(), "mode": "local_snapshot_reextract", "selected_reports": len(reports), "processed": len(results), "franchise_data_candidates": sum(int(item.get("franchise_data_candidates", 0)) for item in results), "corpus_total": corpus_totals(args.output), "boundary": "No web request, API, source classification, verification, or publication occurred."}
        atomic_json(args.output / "batch_summary.json", summary)
        print(json.dumps({"summary": summary, "batch_summary": str(args.output / "batch_summary.json")}, indent=2))
        return 0
    pending: list[Path] = []
    skipped = 0
    for report in reports:
        output = args.output / "collection" / f"{slugify(report.stem)}.json"
        if args.resume and output.exists():
            if args.retry_empty:
                try:
                    previous = json.loads(output.read_text(encoding="utf-8"))
                    if previous.get("kind") == "free_public_research_collection" and not previous.get("sources"):
                        pending.append(report)
                        continue
                except (OSError, json.JSONDecodeError):
                    pending.append(report)
                    continue
            skipped += 1
            continue
        pending.append(report)
    pacer = DomainPacer(args.domain_pause)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(report_record, report, args.reports, args.output, args.max_sources, pacer, args.timeout, args.guess_domains): report for report in pending}
        for future in as_completed(futures):
            report = futures[future]
            try:
                result = future.result()
            except (OSError, ValueError) as error:
                result = {"brand": report.stem, "error": str(error), "sources": 0, "candidates": 0, "failures": 1}
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    summary = {
        "created_at": utc_now(), "requested_limit": args.limit, "available_reports": len(list(args.reports.rglob("*.txt"))),
        "selected_reports": len(reports), "processed": len(results), "skipped": skipped,
        "source_pages_archived": sum(int(item.get("sources", 0)) for item in results),
        "candidate_passages": sum(int(item.get("candidates", 0)) for item in results),
        "records_with_errors": sum(1 for item in results if item.get("error") or item.get("failures", 0)),
        "shortfall_to_requested_limit": max(0, args.limit - len(reports)),
        "boundary": "No API, paid source, model, or website update was used. Review candidate passages and source scope before verification.",
        "corpus_total": corpus_totals(args.output),
    }
    atomic_json(args.output / "batch_summary.json", summary)
    print(json.dumps({"summary": summary, "batch_summary": str(args.output / "batch_summary.json")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
