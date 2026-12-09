# AI research pipeline

These two no-key scripts implement the Factory's source capture and comparison stages without changing the public website data. They require the local Ollama model `qwen3.5:9b` by default; neither script calls a paid cloud model or API.

## 1. Collect candidate evidence

`ai_collect_sources.py` discovers public-source leads, checks robots rules, rate-limits requests, and archives each fetched page. It creates a structured review packet with target fields and source excerpts for AI review in this chat.

It never calls a cloud API and never writes to a report, CSV, database, or website export.

```powershell
cd Factory
python ai_collect_sources.py --brand "Amaya Express" --max-sources 6
```

The collector uses the installed local model to create the candidate response directly:

```powershell
python ai_collect_sources.py --brand "Amaya Express"
```

The script will reject any candidate whose quote is not in an archived source snapshot. A model, source, or validation failure is recorded as an error and the command returns a non-zero exit code; it never silently falls back to an empty extraction.

The collector gives the local model short passages around the unresolved fields
rather than just the top of each page. It rejects a candidate unless its exact
claimed value appears in its quoted passage and that quote appears in the
immutable archived snapshot. Monetary claims also need an explicit CAD or
Canadian-dollar marker; a Canadian web page or a bare `$` amount is not enough.

Before a page can count as A-level evidence, classify it in a local source manifest. Discovery and a local model may find and quote a page, but they cannot declare a domain official, Canadian, or reliable. Use the final fetched URL shown in the collection artifact:

```json
{
  "sources": [
    {
      "url": "https://example.ca/franchising",
      "type": "official",
      "canadian_scope": "yes",
      "reliability": 90,
      "reviewed_by": "local reviewer"
    }
  ]
}
```

To make this manageable for an existing batch, generate a deduplicated local template first. It starts every URL as unclassified and cannot be passed to the collector until a named human reviewer has completed each entry:

```powershell
python build_source_manifest_template.py
```

The practical flow is: collect once to archive pages and discover their final URLs, review and create the manifest, then collect again **without** `--resume`. Pass the manifest on every evidence-collection run. Unlisted pages remain `other` / `unknown` / reliability `10` and cannot be promoted by the model:

```powershell
python ai_collect_sources.py --brand "Amaya Express" --source-manifest .\source-manifest.json
```

Collection files made before this manifest policy do not contain the required reviewer marker and stay unverified when compared. Recollect them after review rather than attempting to patch or promote them.

The default queue is `output/franchises/GETFRANCHISE_RESEARCH_PRIORITY_2026-07-18.csv`. Each brand first reads its matching nine-section report and targets only fields currently marked `Not Verified`, `not available`, or `Estimated`; it does not use a generic field list unless you explicitly pass `--fields`.

For a quality-controlled batch of up to 500, source collection runs concurrently while the local model stays single-file and sequential so it does not degrade output quality. `--resume` safely skips brands already collected from the same report path, so an interrupted large batch can continue:

```powershell
python ai_collect_sources.py --limit 500 --workers 3 --source-timeout 12 --resume --source-manifest .\source-manifest.json
python ai_compare_evidence.py
```

Every collection run writes a batch summary under `workspace/ai_research/batch_summaries/` with the completed, skipped, failed, source, and A-level candidate counts.

To create a 500-record Qwen research batch from the 484 existing reports plus
16 current Canadian Franchise Association directory discovery candidates, run:

```powershell
python build_qwen_500_queue.py
python ai_collect_sources.py --queue .\workspace\qwen500\qwen_500_research_queue.csv --limit 500 --allow-new-candidates --output-root .\workspace\qwen500\run-2026-11-15
```

The 16 added candidates are research-only: Qwen can extract public-source
claims, but they have no report contract and cannot be scored or published
until the normal source-classification, evidence, formatting, and audit stages
are complete.

Some search providers block automated research. When that happens, supply a permitted official or independent URL discovered during manual research:

```powershell
python ai_collect_sources.py --brand "Amaya Express" --lead-url "https://example.com/public-source"
```

Repeat `--lead-url` for each independent source. The script still checks robots rules before fetching any URL.

## 2. Compare all candidate evidence

`ai_compare_evidence.py` reads every collection file, groups claims by brand and field, and compares only different source domains. It uses conservative deterministic matching plus local-Qwen review; Qwen can make an agreement stricter, but never turn a mismatch into an agreement.

- Agreement across independent Canadian sources creates a `verified` handoff record.
- Any disagreement creates a `conflict`; the script never chooses a winner.
- Every retained claim must be from an official, disclosure, government, legal, or vetted directory source with a reliability score of at least 80; lower-grade evidence is rejected.
- A record remains `HOLD_FOR_A_LEVEL_EVIDENCE` unless it has at least three independent A-level Canadian source domains, all four core financial fields independently verified, and no critical financial conflict.
- Missing, same-domain-only, or ambiguous evidence stays `unverified`.

```powershell
cd Factory
python ai_compare_evidence.py
```

To include local-model comparison review:

```powershell
python ai_compare_evidence.py
```

## Output and safety boundary

Everything is written under `Factory/workspace/ai_research/`:

```text
snapshots/<brand>/       Immutable downloaded text evidence
collection/<brand>.json  S2 candidate claims and source metadata
verification/<brand>.json S3 verified/conflicted/unverified handoff
```

These outputs must still go through S4 formatting and S5 audit before any separate publication decision. Neither script imports, calls, or writes `website_writer.py`, the website JSON export, the SQLite database, or a franchise report.

## 3. High-volume free collection from existing reports

`bulk_free_research.py` is the high-throughput option for gathering a review
corpus today without an API, key, model, package, or paid service. Unlike the
discovery-first collector, it starts with each report's existing source ledger,
so it does not rely on guessed brand domains. It checks robots.txt, rate-limits
each domain, saves permitted page text as immutable snapshots, and extracts
readable passages around the fields recorded against that source.

```powershell
cd Factory
python bulk_free_research.py --limit 500 --workers 4 --max-sources 3 --resume
```

The repository currently has 484 local brand reports; the batch summary will
state the 16-brand shortfall instead of inventing records to reach 500. Its
output is `workspace/free_research/` and is never eligible for direct website
publication. A passage still requires source classification and the normal S3+
evidence process before it can be called Canadian-verified.

## 4. Work the next readiness-gate batch

Create a research-only queue of the 55 profiles closest to the public readiness
gate. The queue ranks one-gap records first, lists the exact missing gate(s),
and never promotes a profile or classifies a source:

```powershell
cd Factory
python build_ready_gate_queue.py `
  --limit 55 `
  --csv .\workspace\ready_gate_queue\next-55.csv
```

For each row, archive permitted sources, have a named reviewer classify them,
then run the existing collection, comparison, formatting, and audit stages.
Only the existing readiness validator may change a record to public-ready.

## Franchise 500 quantity layer

If you run the documented Entrepreneur Franchise 500 extractor, import its JSON output with:

```powershell
python import_entrepreneur_500.py --input path\to\franchise-500.json
```

This creates up to 500 matched brand context files, retaining rank, category, unit history, and its provided fee fields. Entrepreneur's data is a valuable directory/ranking source, but its monetary fields are USD/U.S. context. The importer permanently marks them ineligible for Canadian verification, investor scoring, or publication until Canadian primary evidence is collected.

## Local AI without API spending

Install [Ollama](https://ollama.com/) and download `qwen3.5:9b` once. Ollama runs on `http://127.0.0.1:11434` by default and does not need an API key. Each run preflights the local model and fails closed if it is unavailable. The collector also writes review packets under `Factory/workspace/ai_research/review_packets/`; every candidate quote is validated against its saved source snapshot.
