from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from threading import Lock
from unittest.mock import patch

import ai_collect_sources
import ai_compare_evidence
import build_qwen_500_queue
import bulk_free_research
import import_entrepreneur_500
from ai_evidence import DEFAULT_OLLAMA_MODEL, canonical_value, canadian_money_supported, claim_supported, quote_supported


def source(source_id: str, domain: str, scope: str = "yes") -> dict[str, object]:
    return {
        "source_id": source_id,
        "url": f"https://{domain}/franchise",
        "domain": domain,
        "title": domain,
        "source_type_hint": "official",
        "retrieved_at": "2026-10-28T00:00:00+00:00",
        "http_status": 200,
        "content_sha256": "a" * 64,
        "snapshot_path": "",
        "text_chars": 100,
        "classification": {"type": "official", "canadian_scope": "yes", "reliability": 90, "reviewed_by": "test"},
    }


def claim(claim_id: str, field_id: str, value: str, domain: str, scope: str = "yes") -> dict[str, object]:
    return {
        "claim_id": claim_id,
        "field_id": field_id,
        "value": value,
        "source_id": f"src_{claim_id}",
        "source": {"name": domain, "url": f"https://{domain}/franchise", "domain": domain, "access_date": "2026-10-28", "reliability": 90, "type": "official", "canadian_scope": scope, "classification_reviewed_by": "test reviewer"},
        "quote": f"The {field_id} is {value} for Canadian franchisees.",
        "scoring_eligible": True,
        "status": "candidate",
    }


class AiResearchPipelineTests(unittest.TestCase):
    def test_local_qwen_is_the_default_extraction_and_comparison_model(self) -> None:
        self.assertEqual(DEFAULT_OLLAMA_MODEL, "qwen3.5:9b")

    def test_qwen_500_queue_adds_only_research_only_candidates(self) -> None:
        existing = [{"brand": f"Existing Brand {index}", "report_path": f"report-{index}.txt"} for index in range(484)]
        rows = build_qwen_500_queue.build_rows(existing, [], 500)
        self.assertEqual(len(rows), 500)
        additions = rows[484:]
        self.assertEqual(len(additions), 16)
        self.assertTrue(all(row["research_track"] == "new_candidate_research_only" for row in additions))
        self.assertTrue(all(row["seed_url"] == build_qwen_500_queue.CFA_LISTING_URL for row in additions))

    def test_free_collector_reads_only_existing_report_ledger_urls(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "Test Brand.txt"
            report.write_text("- Franchise Fee: CAD $25,000 | Source: https://example.ca/franchise | Date: today\n", encoding="utf-8")
            entries = bulk_free_research.ledger_entries(report)
            self.assertEqual(entries, [bulk_free_research.LedgerEntry("Franchise Fee", "CAD $25,000", "https://example.ca/franchise")])

    def test_free_collector_uses_legacy_sources_section_as_unmapped_leads(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "Test Brand.txt"
            report.write_text("9. SOURCES\n- official.example | https://official.example/franchise\n", encoding="utf-8")
            entries = bulk_free_research.ledger_entries(report)
            self.assertEqual(entries, [bulk_free_research.LedgerEntry("source discovery", "", "https://official.example/franchise")])

    def test_free_collector_guesses_bounded_brand_domains_and_checks_identity(self) -> None:
        guessed = bulk_free_research.domain_guess_entries("Big O Tires Canada Candidate")
        self.assertIn(bulk_free_research.LedgerEntry("source discovery", "", "https://bigotires.ca/"), guessed)
        self.assertTrue(bulk_free_research.page_mentions_brand("Big O Tires Canada", {"title": "Big O Tires", "text": "Canadian tire services"}))
        self.assertFalse(bulk_free_research.page_mentions_brand("Big O Tires Canada", {"title": "Tires", "text": "A generic tire directory"}))

    def test_free_collector_extracts_context_without_inventing_value(self) -> None:
        text = "Intro. The franchise fee is CAD $25,000 for qualified Canadian franchisees. End."
        quote = bulk_free_research.passage(text, ("franchise fee",))
        self.assertIn("franchise fee is CAD $25,000", quote)
        matches = bulk_free_research.ledger_matches(text, "https://example.ca/franchise", [bulk_free_research.LedgerEntry("Franchise Fee", "CAD $25,000", "https://example.ca/franchise")])
        self.assertTrue(matches[0]["reported_number_seen_in_quote"])

    def test_free_collector_prioritizes_financial_source_pages(self) -> None:
        entries = [
            bulk_free_research.LedgerEntry("Total Canadian Units", "100", "https://locations.example/"),
            bulk_free_research.LedgerEntry("Franchise Fee", "CAD $25,000", "https://fees.example/franchise"),
        ]
        ranked = bulk_free_research.rank_sources(entries, 1)
        self.assertEqual(ranked[0][0], "https://fees.example/franchise")

    def test_free_collector_summarizes_resumable_corpus(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            collection = root / "collection"
            collection.mkdir()
            (collection / "one.json").write_text('{"kind":"free_public_research_collection","sources":[{}],"candidate_extractions":[{},{}]}', encoding="utf-8")
            self.assertEqual(bulk_free_research.corpus_totals(root), {"records": 1, "records_with_archived_sources": 1, "source_pages_archived": 1, "candidate_passages": 2, "franchise_data_candidates": 0})

    def test_free_collector_extracts_structured_franchise_fields(self) -> None:
        source = {"final_url": "https://example.ca/franchise", "snapshot_path": "snapshot.txt"}
        text = "The initial investment is CAD $150,000 to CAD $300,000. The franchise fee is CAD $25,000. Royalty fee is 6%. Marketing fee is 3%."
        fields = bulk_free_research.franchise_data_candidates(text, source)
        extracted = {item["field_id"]: item["raw_values"] for item in fields}
        self.assertEqual(extracted["financials.franchise_fee"], ["CAD $25,000"])
        self.assertEqual(extracted["financials.royalty"], ["6%"])
        self.assertEqual(extracted["financials.marketing_fee"], ["3%"])

    def test_free_collector_does_not_assign_neighbouring_money_or_currency(self) -> None:
        source = {"final_url": "https://example.ca/franchise", "snapshot_path": "snapshot.txt"}
        fields = bulk_free_research.franchise_data_candidates("Minimum liquid capital is $100,000 and net worth is $300,000.", source)
        liquid = next(item for item in fields if item["field_id"] == "financials.liquid_capital")
        self.assertEqual(liquid["raw_values"], ["$100,000"])
        self.assertFalse(liquid["currency_explicit"])

    def test_entrepreneur_import_is_context_only(self) -> None:
        row = {"rank": 1, "brand": "Test Brand", "category": "Food", "url": "https://www.entrepreneur.com/franchises/directory/test-brand/1", "slug": "test-brand", "entrepreneur_franchise_id": "1", "initial_franchise_fee": 18500}
        self.assertEqual(import_entrepreneur_500.validate_row(row), [])
        record = import_entrepreneur_500.context_record(row, None, "a" * 64)
        self.assertFalse(record["canadian_evidence"])
        self.assertFalse(record["investor_scoring_eligible"])
        self.assertFalse(record["publication_eligible"])

    def test_official_url_guesses_cover_ca_and_com_domains(self) -> None:
        urls = {item["url"] for item in ai_collect_sources.official_url_guesses("Amaya Express Canada")}
        self.assertIn("https://amayaexpress.ca/", urls)
        self.assertIn("https://amayaexpress.com/", urls)

    def test_source_manifest_requires_a_named_human_reviewer(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "manifest.json"
            path.write_text('[{"url":"https://example.ca/franchise","type":"official","canadian_scope":"yes","reliability":90,"reviewed_by":"PENDING HUMAN REVIEW"}]', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must name the reviewer"):
                ai_collect_sources.load_source_manifest(path)
            path.write_text('[{"url":"https://example.ca/franchise","type":"official","canadian_scope":"yes","reliability":90,"reviewed_by":"A. Reviewer"}]', encoding="utf-8")
            manifest = ai_collect_sources.load_source_manifest(path)
            self.assertEqual(manifest["https://example.ca/franchise"]["type"], "official")

    def test_report_gap_intake_uses_the_founder_template(self) -> None:
        fields, gaps, issue = ai_collect_sources.report_gap_metadata({"report_path": "food franchises/subs and sandwiches/Amaya Express.txt"})
        self.assertEqual(issue, "")
        self.assertIn("financials.franchise_fee", fields)
        self.assertIn({"field_id": "financials.franchise_fee", "section": 3, "current_value": "Estimated (industry benchmark) (20% confidence)", "placeholder": "Estimated (industry benchmark) (20% confidence)"}, gaps)

    def test_quote_validation_requires_archived_text(self) -> None:
        self.assertTrue(quote_supported("Franchise fee is $25,000 CAD", "Terms: Franchise fee is $25,000 CAD. Apply now."))
        self.assertFalse(quote_supported("Franchise fee is $25,000 CAD", "Terms: No fee is published."))

    def test_candidate_value_must_be_in_the_cited_quote(self) -> None:
        source = "Terms: Franchise fee is $25,000 CAD. Apply now."
        self.assertTrue(claim_supported("$25,000 CAD", "Franchise fee is $25,000 CAD", source))
        self.assertFalse(claim_supported("$30,000 CAD", "Franchise fee is $25,000 CAD", source))

    def test_money_claims_need_explicit_cad_not_just_canadian_page_scope(self) -> None:
        self.assertTrue(canadian_money_supported("financials.franchise_fee", "$25,000 CAD", "Canadian franchise fee is $25,000 CAD."))
        self.assertFalse(canadian_money_supported("financials.franchise_fee", "$25,000", "Canadian franchise fee is $25,000."))
        self.assertFalse(canadian_money_supported("financials.franchise_fee", "US$25,000", "Franchise fee is US$25,000."))

    def test_field_aware_excerpt_reaches_financial_content_after_page_header(self) -> None:
        text = "Navigation " * 100 + " The franchise fee is $25,000 CAD for Canadian operators. " + "Footer " * 100
        excerpt = ai_collect_sources.evidence_excerpt(text, ["financials.franchise_fee"], 280)
        self.assertIn("franchise fee is $25,000 CAD", excerpt)

    def test_excerpt_prioritizes_financial_evidence_when_context_is_short(self) -> None:
        text = "Founded in 1995. " + ("Background " * 40) + " Franchise fee is $25,000 CAD. "
        excerpt = ai_collect_sources.evidence_excerpt(text, ["profile.founded", "financials.franchise_fee"], 100)
        self.assertIn("Franchise fee", excerpt)

    def test_candidate_validation_rejects_unsourced_ai_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            snapshot = Path(temp) / "source.txt"
            snapshot.write_text("The franchise fee is $25,000 CAD for Canada.", encoding="utf-8")
            source_record = source("src_1", "official.example")
            source_record["snapshot_path"] = str(snapshot)
            response = {"candidate_claims": [{"field_id": "financials.franchise_fee", "value": "$25,000 CAD", "source_id": "src_1", "quote": "This quote does not exist in the source", "source_type": "official", "canadian_scope": "yes", "reliability": 90}]}
            accepted, rejected = ai_collect_sources.validate_candidates(response, ["financials.franchise_fee"], [source_record])
            self.assertEqual(accepted, [])
            self.assertEqual(len(rejected), 1)

    def test_candidate_validation_does_not_let_a_model_upgrade_an_unclassified_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            snapshot = Path(temp) / "source.txt"
            snapshot.write_text("The franchise fee is $25,000 CAD for Canada.", encoding="utf-8")
            source_record = source("src_1", "official.example")
            source_record["snapshot_path"] = str(snapshot)
            source_record["classification"] = {"type": "other", "canadian_scope": "unknown", "reliability": 10, "reviewed_by": "unclassified"}
            response = {"candidate_claims": [{"field_id": "financials.franchise_fee", "value": "$25,000 CAD", "source_id": "src_1", "quote": "The franchise fee is $25,000 CAD for Canada.", "source_type": "official", "canadian_scope": "yes", "reliability": 90}]}
            accepted, rejected = ai_collect_sources.validate_candidates(response, ["financials.franchise_fee"], [source_record])
            self.assertEqual(accepted, [])
            self.assertEqual(rejected[0]["reason"], "candidate classification does not match the local source manifest")

    def test_collection_reports_a_local_model_failure_as_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            report_root = Path(temp) / "reports"
            report_root.mkdir()
            report = report_root / "Test Brand.txt"
            report.write_text("1. COMPANY\n2. MARKET\n3. FINANCIALS\n- Franchise Fee: Not Verified\n4. OPERATIONS\n5. REPUTATION\n6. RISK\n7. FIT\n8. NEXT STEPS\n9. SOURCES\n", encoding="utf-8")
            snapshot = Path(temp) / "source.txt"
            snapshot.write_text("The franchise fee is CAD $25,000 for Canadian franchisees.", encoding="utf-8")
            archived_source = source("src_1", "official.example")
            archived_source["snapshot_path"] = str(snapshot)
            original_root = ai_collect_sources.REPORT_ROOT
            ai_collect_sources.REPORT_ROOT = report_root
            try:
                args = type("Args", (), {"lead_url": [], "leads_per_query": 1, "request_pause": 0, "max_sources": 1, "source_timeout": 3, "source_manifest": {}, "candidate_response_document": None, "ollama_model": "qwen3.5:9b", "ollama_url": "http://127.0.0.1:9", "model_lock": Lock()})()
                with patch.object(ai_collect_sources, "discover", return_value=[]), patch.object(ai_collect_sources, "archive_sources", return_value=([archived_source], [])):
                    result = ai_collect_sources.collect_brand({"brand": "Test Brand", "report_path": "Test Brand.txt"}, Path(temp) / "output", None, args)
                self.assertIn("error", result)
                self.assertIn("could not reach local Ollama", result["error"])
            finally:
                ai_collect_sources.REPORT_ROOT = original_root

    def test_comparator_verifies_only_independent_matching_canadian_claims(self) -> None:
        document = {
            "kind": "ai_collection",
            "brand": "Test Franchise",
            "unfilled_gaps": [],
            "candidate_claims": [
                claim("1", "profile.founded", "1995", "official.example"),
                claim("2", "profile.founded", "1995", "directory.example"),
                claim("3", "financials.royalty", "6%", "official.example"),
                claim("4", "financials.royalty", "6%", "directory.example"),
                claim("5", "financials.marketing_fee", "4%", "official.example"),
                claim("6", "financials.marketing_fee", "5%", "directory.example"),
            ],
        }
        result = ai_compare_evidence.compare_brand(document)
        self.assertEqual({item["field_id"] for item in result["verified"]}, {"profile.founded", "financials.royalty"})
        self.assertEqual(result["critical_conflicts"], ["financials.marketing_fee"])
        self.assertEqual(result["quality_review"]["status"], "HOLD_FOR_A_LEVEL_EVIDENCE")

    def test_money_comparison_does_not_equate_unknown_currency_with_cad(self) -> None:
        self.assertNotEqual(canonical_value("financials.franchise_fee", "$25,000"), canonical_value("financials.franchise_fee", "$25,000 CAD"))


if __name__ == "__main__":
    unittest.main()
