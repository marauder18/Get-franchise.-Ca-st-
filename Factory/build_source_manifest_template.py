"""Create a review-only source manifest template from archived collection files.

This utility never classifies a source, fetches the web, or changes collection
artifacts. It gives a reviewer one deduplicated local list of final URLs to
classify before they are used in a new evidence-collection run.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DEFAULT_COLLECTION = ROOT / "workspace" / "ai_research" / "collection"
DEFAULT_OUTPUT = ROOT / "workspace" / "ai_research" / "source-manifest-template.json"


def collection_sources(path: Path) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for artifact in sorted(path.rglob("*.json")):
        try:
            document = json.loads(artifact.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if document.get("kind") != "ai_collection":
            continue
        for source in document.get("sources", []):
            if isinstance(source, dict) and str(source.get("url", "")).startswith(("https://", "http://")):
                sources.append(source)
    return sources


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a review-only source classification template from local collection artifacts.")
    parser.add_argument("--collection", type=Path, default=DEFAULT_COLLECTION)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing template file.")
    args = parser.parse_args()
    if not args.collection.exists():
        parser.error(f"collection directory not found: {args.collection}")
    if args.output.exists() and not args.overwrite:
        parser.error(f"output already exists: {args.output} (use --overwrite to replace it)")

    entries: dict[str, dict[str, str | int]] = {}
    for source in collection_sources(args.collection):
        url = str(source["url"]).rstrip("/")
        entries[url] = {
            "url": url,
            "type": "other",
            "canadian_scope": "unknown",
            "reliability": 10,
            "reviewed_by": "PENDING HUMAN REVIEW",
        }
    document = {
        "purpose": "Review template only. Change every field only after checking the archived source and final URL; never use PENDING entries as evidence.",
        "sources": [entries[url] for url in sorted(entries)],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(args.output), "sources": len(entries), "note": "No source was classified or promoted."}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
