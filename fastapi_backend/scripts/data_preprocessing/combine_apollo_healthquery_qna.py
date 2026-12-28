"""Combine and deduplicate all Apollo HealthQuery sitemap CSVs into one clean CSV.

Reads clean sitemap CSVs (and part2) from:
    datasets/new_medicine_pipeline/Patient Doctor QnA/
Deduplicates strictly by url, canonical_url, and normalized (question, answer) pair,
writes:
    datasets/new_medicine_pipeline/Patient Doctor QnA/apollo_healthquery_combined_qna.csv
verifies integrity, and removes the individual sitemap_* source files.
"""

from __future__ import annotations

import csv
import logging
import re
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("combine_apollo_qna")

QNA_DIR = (
    Path(__file__).resolve().parents[2]
    / "datasets"
    / "new_medicine_pipeline"
    / "Patient Doctor QnA"
)
OUT_CSV = QNA_DIR / "apollo_healthquery_combined_qna.csv"

EXPECTED_COLUMNS = [
    "url",
    "canonical_url",
    "product_slug",
    "question",
    "answer",
    "doctor_name",
    "doctor_qualification",
    "doctor_profile_url",
    "answered_ago",
    "asker_info",
    "asker_gender",
    "asker_age",
]


def _norm_qa(q: str, a: str) -> tuple[str, str]:
    nq = re.sub(r"\s+", " ", (q or "").strip().lower())
    na = re.sub(r"\s+", " ", (a or "").strip().lower())
    return nq, na


def main() -> None:
    if not QNA_DIR.exists():
        raise FileNotFoundError(f"Directory not found: {QNA_DIR}")

    # Prefer *_clean.csv + *_part2_qna.csv (all QUOTE_ALL 12-col CSVs)
    clean_files = sorted(QNA_DIR.glob("apollo_healthquery_sitemap_*_clean.csv"))
    part2_files = sorted(QNA_DIR.glob("apollo_healthquery_sitemap_*_part2_qna.csv"))
    source_files = clean_files + part2_files
    if not source_files:
        raise RuntimeError("No clean/part2 sitemap CSVs found to combine.")

    seen_urls: set[str] = set()
    seen_canon: set[str] = set()
    seen_qa: set[tuple[str, str]] = set()
    combined: list[dict[str, str]] = []

    raw_total = 0
    dupes_url = 0
    dupes_canon = 0
    dupes_qa = 0
    empty_qa = 0

    for src in source_files:
        file_rows = 0
        file_kept = 0
        with src.open("r", encoding="utf-8", errors="replace", newline="") as fin:
            reader = csv.DictReader(fin)
            for row in reader:
                raw_total += 1
                file_rows += 1
                url = (row.get("url") or "").strip()
                canon = (row.get("canonical_url") or "").strip()
                q = (row.get("question") or "").strip()
                a = (row.get("answer") or "").strip()

                if not q or not a:
                    empty_qa += 1
                    continue
                if url and url in seen_urls:
                    dupes_url += 1
                    continue
                if canon and canon in seen_canon:
                    dupes_canon += 1
                    continue
                qa_key = _norm_qa(q, a)
                if qa_key in seen_qa:
                    dupes_qa += 1
                    continue

                if url:
                    seen_urls.add(url)
                if canon:
                    seen_canon.add(canon)
                seen_qa.add(qa_key)

                combined.append({col: (row.get(col) or "").strip() for col in EXPECTED_COLUMNS})
                file_kept += 1

        logger.info(f"Read {src.name}: {file_rows:,} rows -> kept {file_kept:,} unique")

    # Write combined QUOTE_ALL CSV
    with OUT_CSV.open("w", encoding="utf-8", newline="") as fout:
        writer = csv.DictWriter(fout, fieldnames=EXPECTED_COLUMNS, quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(combined)

    # Verify written file before deleting source files
    with OUT_CSV.open("r", encoding="utf-8", newline="") as fchk:
        rchk = csv.DictReader(fchk)
        assert rchk.fieldnames == EXPECTED_COLUMNS
        verified_count = sum(1 for _ in rchk)
    assert verified_count == len(combined) and verified_count > 0

    size_mb = OUT_CSV.stat().st_size / (1024 * 1024)
    print(f"\nVerified combined CSV: {OUT_CSV.name} ({verified_count:,} unique rows, {size_mb:.2f} MB)")
    print(
        f"Stats: raw={raw_total:,} | dupes_url={dupes_url:,} | dupes_canon={dupes_canon:,} | "
        f"dupes_qa={dupes_qa:,} | empty_qa={empty_qa:,}"
    )

    # Delete all individual sitemap_* files (.csv and .xls)
    removed = 0
    for old_file in sorted(QNA_DIR.glob("apollo_healthquery_sitemap_*")):
        if old_file.is_file() and old_file != OUT_CSV:
            old_file.unlink()
            removed += 1
    print(f"Removed {removed} individual sitemap files from {QNA_DIR}")


if __name__ == "__main__":
    main()
