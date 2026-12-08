"""Station 3: gate, split, and write a clean record into local website data."""
from __future__ import annotations

import argparse
from pathlib import Path

from common import log, now, read_contract, read_json, require_valid, valid_source, write_json
from config import LOG_DIR, PUBLISHED_DIR, ensure_workspace
from integration.tier_splitter import split_fields
from integration.website_writer import write_to_website


def publish(clean_path: Path, published_dir: Path = PUBLISHED_DIR, log_dir: Path = LOG_DIR) -> Path:
    ensure_workspace()
    read_contract("publish_prompt.txt")
    clean = read_json(clean_path)
    require_valid(clean, "franchise_clean.schema.json")
    failed_gates = [gate["name"] for gate in clean["evidence_gates"] if gate["result"] != "PASS"]
    if failed_gates:
        raise ValueError("publish refused: all eight evidence gates must PASS; failed: " + "; ".join(failed_gates))
    for field in clean["fields"]:
        if field["status"] not in {"verified", "Not Verified"}:
            raise ValueError(f"publish refused: unsupported status for {field['field_id']}")
        if field["status"] == "verified" and not valid_source(field.get("source")):
            raise ValueError(f"publish refused: verified field lacks valid source metadata: {field['field_id']}")
    tiers = split_fields(clean["fields"], clean["evidence_gates"], clean["deletions"])
    document = {
        "schema_version": "1.0",
        "franchise": clean["franchise"],
        "slug": clean["slug"],
        "clean_path": str(clean_path.resolve()),
        "published_at": now(),
        **tiers,
        # Persist a valid evidence record before mutating the website dataset.
        "website_write": {"operation": "pending", "confirmed": False},
    }
    require_valid(document, "franchise_published.schema.json")
    output = published_dir / f"{clean['slug']}.json"
    write_json(output, document)
    website_write = write_to_website(clean["franchise"], clean["fields"], clean["evidence_gates"])
    document["website_write"] = website_write
    write_json(output, document)
    log(log_dir / f"{clean['slug']}.publish.log", {"station": "publish", "status": "done", **website_write})
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish one strict local clean record. No network access.")
    parser.add_argument("clean_path", type=Path)
    args = parser.parse_args()
    print(publish(args.clean_path))


if __name__ == "__main__":
    main()
