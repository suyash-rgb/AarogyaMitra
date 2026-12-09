"""Extract and inspect FACILITY_LOCATOR sub-classes (JAN_AUSHADHI_KENDRA vs GOVT_HOSPITALS)
from the Laya SFT dataset without creating a new dataset file unless --write is passed.
"""

import argparse
import csv
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
SRC_CSV = BACKEND_DIR / "datasets" / "fine-tuning" / "laya_intent_classification_synthetic_dataset.csv"
DEFAULT_OUT = BACKEND_DIR / "datasets" / "fine-tuning" / "facility_subrouter_dataset.csv"

KENDRA_KEYWORDS = (
    "aushadhi",
    "pmbjk",
    "kendra",
    "generic",
    "medical store",
    "pharmacy",
    "chemist",
    "medicine shop",
    "tablet",
    "medicine",
    "dawa",
    "dawai",
)


def extract_pairs(src_path: Path = SRC_CSV):
    if not src_path.exists():
        raise FileNotFoundError(f"SFT dataset not found at {src_path}")

    kendra_rows = []
    facility_rows = []

    with open(src_path, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            label = (row.get("label") or "").strip().upper()
            text = (row.get("text") or "").strip()
            if label != "FACILITY_LOCATOR" or not text:
                continue

            if any(kw in text.lower() for kw in KENDRA_KEYWORDS):
                kendra_rows.append({"text": text, "sub_label": "JAN_AUSHADHI_KENDRA"})
            else:
                facility_rows.append({"text": text, "sub_label": "GOVT_HOSPITALS"})

    return kendra_rows, facility_rows


def main():
    parser = argparse.ArgumentParser(description="Count and optionally export FACILITY_LOCATOR sub-class pairs.")
    parser.add_argument("--write", action="store_true", help="Write extracted pairs to CSV (dry-run by default)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUT, help="Output CSV path")
    args = parser.parse_args()

    kendra_rows, facility_rows = extract_pairs()
    total = len(kendra_rows) + len(facility_rows)
    print(f"Source: {SRC_CSV.name}")
    print(f"Total FACILITY_LOCATOR rows : {total}")
    print(f"  JAN_AUSHADHI_KENDRA       : {len(kendra_rows)}")
    print(f"  GOVT_HOSPITALS            : {len(facility_rows)}")

    if args.write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with open(args.output, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["text", "sub_label"])
            writer.writeheader()
            writer.writerows(kendra_rows + facility_rows)
        print(f"Wrote {total} rows -> {args.output}")


if __name__ == "__main__":
    main()
