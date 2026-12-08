"""Run an offline Factory stage across local franchise reports.

Extraction is the default. Publishing has separate evidence gates and can
change the website's research queue, so it is intentionally not part of this
batch utility.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent
FACTORY_DIR = ROOT_DIR / "Factory"
DEFAULT_REPORTS_DIR = ROOT_DIR / "output" / "franchises"


def report_files(reports_dir: Path) -> list[Path]:
    return sorted(path for path in reports_dir.rglob("*.txt") if path.is_file())


def extract_report(report: Path, reports_dir: Path) -> tuple[bool, str]:
    """Run the extractor in an isolated Python process for one report."""
    env = os.environ.copy()
    env["FACTORY_REPORTS_DIR"] = str(reports_dir.resolve())
    result = subprocess.run(
        [sys.executable, "run_station.py", "extract", report.stem],
        cwd=FACTORY_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True, result.stdout.strip().splitlines()[-1]
    return False, (result.stderr.strip() or result.stdout.strip() or "no process output")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Extract source-ledger data from local franchise reports without publishing."
    )
    parser.add_argument("--reports-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    parser.add_argument("--limit", type=int, default=None, help="Process at most this many reports (for a smoke test).")
    args = parser.parse_args()

    reports_dir = args.reports_dir.resolve()
    if not reports_dir.is_dir():
        parser.error(f"reports directory not found: {reports_dir}")
    if not FACTORY_DIR.is_dir():
        parser.error(f"Factory directory not found: {FACTORY_DIR}")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")

    reports = report_files(reports_dir)
    if args.limit is not None:
        reports = reports[:args.limit]
    if not reports:
        print("No .txt reports found.")
        return 0

    print(f"Extracting {len(reports)} report(s) from {reports_dir}")
    successful: list[tuple[Path, str]] = []
    failures: list[tuple[Path, str]] = []
    for index, report in enumerate(reports, start=1):
        print(f"[{index}/{len(reports)}] {report.relative_to(reports_dir)}", end=" ... ", flush=True)
        ok, detail = extract_report(report, reports_dir)
        if ok:
            successful.append((report, detail))
            print("DONE")
        else:
            failures.append((report, detail))
            print("FAILED")

    print("\nFinal report")
    print(f"Extracted: {len(successful)}")
    print(f"Failed: {len(failures)}")
    if failures:
        print("\nFailure details:")
        for report, detail in failures:
            print(f"- {report.relative_to(reports_dir)}: {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
