#!/usr/bin/env python3
"""
CLI runner for the Health & Fitness data pipeline.

Loads .env and runs individual stages or the full pipeline.

Usage:
    uv run python run.py ingest                  # All sources
    uv run python run.py ingest hevy apple-health # Specific sources
    uv run python run.py transform               # dbt run
    uv run python run.py export                   # ICS calendar
    uv run python run.py export-insights          # Performance Insights models to S3
    uv run python run.py all                      # Full pipeline
    uv run python run.py dashboard                # Start Streamlit
    uv run python run.py ingest --date 2026-01-15 # With load label (cosmetic; doesn't filter data)
"""

import argparse
import os
import resource
import subprocess
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"


def _raise_fd_limit(target: int = 10240) -> None:
    """Raise the open-file-descriptor limit to avoid 'Too many open files' during Delta writes."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(target, hard), hard))


def load_env() -> None:
    """Source .env into os.environ (skips comments and blank lines).

    No-op when .env is missing (e.g. CI where env vars are set externally).
    """
    if not ENV_FILE.exists():
        return

    for line in ENV_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        if key and value:
            os.environ.setdefault(key.strip(), value.strip())


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------
INGEST_SOURCES = ["hevy", "apple-health", "openpowerlifting"]


def run_ingest(
    sources: list[str], date: str | None, strict: bool = False, all_files: bool = False
) -> list[str]:
    """Extract data from APIs to S3 landing zone.

    Args:
        all_files: When True, reprocess every Apple Health export file (backfill)
            instead of only the most recent one. Has no effect on other sources.

    Returns a list of sources that failed.
    """
    load_env()

    from pipelines.openpowerlifting import run_pipeline as run_opl
    from pipelines.pipelines.apple_health_to_s3 import run_pipeline as run_apple_health
    from pipelines.pipelines.hevy_to_s3 import run_pipeline as run_hevy

    runners = {
        "hevy": ("Hevy", lambda: run_hevy(extraction_date=date)),
        "apple-health": (
            "Apple Health",
            lambda: run_apple_health(extraction_date=date, latest_only=not all_files),
        ),
        "openpowerlifting": ("OpenPowerlifting", lambda: run_opl()),
    }

    failures: list[str] = []

    for source in sources:
        if source not in runners:
            print(f"Unknown source: {source} (choose from {INGEST_SOURCES})")
            failures.append(source)
            if strict:
                break
            continue
        label, fn = runners[source]
        print(f"\n{'=' * 60}")
        print(f"Ingesting: {label}")
        print(f"{'=' * 60}")
        try:
            fn()
        except Exception as exc:
            print(f"Warning: {label} failed — {exc}")
            failures.append(source)
            if strict:
                break

    return failures


def _write_failure_summary(failures: list[str]) -> None:
    """Append a markdown failure list to GITHUB_STEP_SUMMARY, if set.

    CI's `continue-on-error: true` on the ingest job (see refresh-data.yml) lets
    transform run even when a source fails, but that also means a persistently
    failing source (e.g. an expired API key) can fail silently every day.
    This surfaces it in the job summary so it's visible without digging through logs.
    """
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return

    lines = ["## Ingest Failures", ""]
    lines.extend(f"- {source}" for source in failures)
    with open(summary_path, "a") as f:
        f.write("\n".join(lines) + "\n")


def run_transform() -> None:
    """Run dbt transformations."""
    load_env()
    dbt_dir = ROOT / "dbt_project"
    print(f"\n{'=' * 60}")
    print("Running dbt transformations")
    print(f"{'=' * 60}")
    result = subprocess.run(
        ["uv", "run", "dbt", "run", "--profiles-dir", str(dbt_dir)],
        cwd=str(dbt_dir),
    )
    if result.returncode != 0:
        print("dbt run failed")
        sys.exit(result.returncode)


def run_export() -> None:
    """Export ICS calendar."""
    load_env()
    from pipelines.pipelines.export_to_ics import run_pipeline

    run_pipeline()


def run_export_trmnl() -> None:
    """Write the JSON snapshot the TRMNL health screen polls."""
    load_env()
    from dashboard.export_trmnl import run

    run()


def run_export_insights() -> None:
    """Run the Performance Insights models and write their tables to S3."""
    load_env()
    from dashboard.export_insights import run

    run()


def run_export_sheet_stage(dry_run: bool, list_tabs: bool) -> None:
    """Fill the weekly program Google Sheet from transformed data."""
    load_env()
    from exports.gsheet.export import run_export_sheet

    run_export_sheet(dry_run=dry_run, list_tabs=list_tabs)


def run_dashboard() -> None:
    """Start the Streamlit dashboard."""
    load_env()
    home = ROOT / "src" / "dashboard" / "Home.py"
    subprocess.run(["uv", "run", "streamlit", "run", str(home)])


def run_all(date: str | None) -> None:
    """Run the full pipeline end-to-end."""
    t0 = time.time()
    load_env()
    print("=" * 60)
    print("Health & Fitness Pipeline — Full Run")
    print("=" * 60)

    print("\n[1/3 Ingest]")
    ingest_failures = run_ingest(INGEST_SOURCES, date, strict=False)
    if ingest_failures:
        _write_failure_summary(ingest_failures)
        raise RuntimeError(f"Ingest failed for: {', '.join(ingest_failures)}")

    print("\n[2/3 Transform]")
    run_transform()

    print("\n[3/3 Export]")
    run_export()

    elapsed = time.time() - t0
    print(f"\n{'=' * 60}")
    print(f"All stages complete in {elapsed:.0f}s")
    print(f"{'=' * 60}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main() -> None:
    _raise_fd_limit()

    parser = argparse.ArgumentParser(
        description="Health & Fitness Data Pipeline CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  %(prog)s ingest                     Run all ingestion sources
  %(prog)s ingest hevy apple-health   Ingest only Hevy and Apple Health
  %(prog)s transform                  Run dbt models
  %(prog)s export                     Export ICS calendar
  %(prog)s all                        Full pipeline end-to-end
  %(prog)s dashboard                  Start Streamlit dashboard
  %(prog)s all --date 2026-01-15      Full pipeline with custom date
""",
    )

    sub = parser.add_subparsers(dest="stage", required=True)

    # ingest
    p_ingest = sub.add_parser("ingest", help="Extract data from APIs to S3 landing zone")
    p_ingest.add_argument(
        "sources",
        nargs="*",
        default=INGEST_SOURCES,
        help=f"Sources to ingest (default: all). Choices: {', '.join(INGEST_SOURCES)}",
    )
    p_ingest.add_argument(
        "--date",
        help="Label for this load (YYYY-MM-DD); cosmetic only, does not filter source data",
        default=None,
    )
    p_ingest.add_argument(
        "--all-files",
        action="store_true",
        help="Apple Health only: reprocess every export file to backfill history "
        "(default: only the most recent file)",
    )

    # transform
    sub.add_parser("transform", help="Run dbt transformations")

    # export
    sub.add_parser("export", help="Export ICS calendar to S3")
    sub.add_parser("export-trmnl", help="Write web/data/dashboard.json for the TRMNL")
    sub.add_parser("export-insights", help="Run Performance Insights models, write to S3")

    # all
    p_all = sub.add_parser("all", help="Run full pipeline end-to-end")
    p_all.add_argument(
        "--date",
        help="Label for this load (YYYY-MM-DD); cosmetic only, does not filter source data",
        default=None,
    )

    # export-sheet
    p_sheet = sub.add_parser("export-sheet", help="Fill the program Google Sheet")
    p_sheet.add_argument("--dry-run", action="store_true", help="Print writes, change nothing")
    p_sheet.add_argument("--list-tabs", action="store_true", help="List spreadsheet tab names")

    # dashboard
    sub.add_parser("dashboard", help="Start Streamlit dashboard")

    args = parser.parse_args()

    # Ensure src/ is on the Python path for pipeline imports
    src_dir = str(ROOT / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    match args.stage:
        case "ingest":
            failures = run_ingest(args.sources, args.date, all_files=args.all_files)
            if failures:
                _write_failure_summary(failures)
                raise SystemExit(1)
        case "transform":
            run_transform()
        case "export":
            run_export()
        case "export-trmnl":
            run_export_trmnl()
        case "export-insights":
            run_export_insights()
        case "export-sheet":
            run_export_sheet_stage(args.dry_run, args.list_tabs)
        case "all":
            run_all(args.date)
        case "dashboard":
            run_dashboard()


if __name__ == "__main__":
    main()
