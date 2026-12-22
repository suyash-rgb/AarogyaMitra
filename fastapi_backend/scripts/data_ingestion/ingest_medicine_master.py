"""Create the medicine_master table (with pg_trgm GIN index) and ingest unified_medicine_master.csv."""

import asyncio
import csv
import datetime
import hashlib
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BACKEND_DIR))
load_dotenv(BACKEND_DIR / ".env")

from app.db.models.medicine_master import MedicineMaster  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402

CSV_PATH = BACKEND_DIR / "datasets" / "new_medicine_pipeline" / "unified_medicine_master_clean.csv"
BATCH_SIZE = 500  # 500 * 31 cols = 15,500 args (well under asyncpg's 32,767 limit)


def _clean_str(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = val.strip()
    return s if s else None


def _parse_float(val: Optional[str]) -> Optional[float]:
    s = _clean_str(val)
    if s is None:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_bool(val: Optional[str]) -> bool:
    s = _clean_str(val)
    return s.lower() in {"true", "1", "yes"} if s else False


def _make_record_uid(row: Dict[str, Optional[str]]) -> str:
    raw = "|".join(
        [
            row.get("brand_name") or "",
            row.get("manufacturer") or "",
            row.get("pack_size_label") or "",
            row.get("canonical_salt_key") or "",
            row.get("brand_mrp") or "",
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _load_csv_records(csv_path: Path) -> List[Dict[str, Any]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Dataset not found at {csv_path}")

    now = datetime.datetime.utcnow()
    records: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()

    with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            brand_name = _clean_str(row.get("brand_name"))
            brand_name_norm = _clean_str(row.get("brand_name_norm")) or (brand_name.lower() if brand_name else None)
            canonical_salt_key = _clean_str(row.get("canonical_salt_key"))
            if not brand_name or not brand_name_norm or not canonical_salt_key:
                continue

            record_uid = _make_record_uid(row)
            if record_uid in seen_uids:
                continue
            seen_uids.add(record_uid)

            records.append(
                {
                    "record_uid": record_uid,
                    "brand_name": brand_name[:255],
                    "brand_name_norm": brand_name_norm[:255],
                    "manufacturer": (_clean_str(row.get("manufacturer")) or "")[:255] or None,
                    "brand_mrp": _parse_float(row.get("brand_mrp")),
                    "pack_size_label": (_clean_str(row.get("pack_size_label")) or "")[:150] or None,
                    "unit_count": _parse_float(row.get("unit_count")),
                    "brand_unit_price": _parse_float(row.get("brand_unit_price")),
                    "dosage_form": (_clean_str(row.get("dosage_form")) or "")[:100] or None,
                    "therapeutic_class": (_clean_str(row.get("therapeutic_class")) or "")[:150] or None,
                    "is_discontinued": _parse_bool(row.get("is_discontinued")),
                    "canonical_salt_key": canonical_salt_key[:350],
                    "raw_composition": _clean_str(row.get("raw_composition")),
                    "habit_forming": (_clean_str(row.get("habit_forming")) or "")[:30] or None,
                    "contains_paracetamol": _parse_bool(row.get("contains_paracetamol")),
                    "schedule_class": (_clean_str(row.get("schedule_class")) or "")[:20] or None,
                    "is_nlem_essential": _parse_bool(row.get("is_nlem_essential")),
                    "available_at_primary_phc": _parse_bool(row.get("available_at_primary_phc")),
                    "jan_aushadhi_code": (_clean_str(row.get("jan_aushadhi_code")) or "")[:50] or None,
                    "jan_aushadhi_name": (_clean_str(row.get("jan_aushadhi_name")) or "")[:255] or None,
                    "jan_aushadhi_unit_size": (_clean_str(row.get("jan_aushadhi_unit_size")) or "")[:100] or None,
                    "jan_aushadhi_dosage_form": (_clean_str(row.get("jan_aushadhi_dosage_form")) or "")[:100] or None,
                    "jan_aushadhi_mrp": _parse_float(row.get("jan_aushadhi_mrp")),
                    "jan_aushadhi_unit_count": _parse_float(row.get("jan_aushadhi_unit_count")),
                    "ja_unit_price": _parse_float(row.get("ja_unit_price")),
                    "match_confidence": (_clean_str(row.get("match_confidence")) or "")[:30] or None,
                    "pmbi_under_process": _parse_bool(row.get("pmbi_under_process")),
                    "savings_pct": _parse_float(row.get("savings_pct")),
                    "price_anomaly_flag": _parse_bool(row.get("price_anomaly_flag")),
                    "created_at": now,
                    "updated_at": now,
                }
            )
    return records


async def ingest_medicine_master() -> None:
    print("[1/4] Ensuring pg_trgm extension and creating 'medicine_master' table...")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm;"))
        await conn.run_sync(
            lambda sync_conn: MedicineMaster.__table__.create(sync_conn, checkfirst=True)
        )

    print(f"[2/4] Reading CSV from {CSV_PATH}...")
    records = _load_csv_records(CSV_PATH)
    print(f"      Loaded {len(records):,} unique brand records.")

    print(f"[3/4] Upserting into PostgreSQL in batches of {BATCH_SIZE}...")
    async with AsyncSessionLocal() as session:
        for idx in range(0, len(records), BATCH_SIZE):
            batch = records[idx : idx + BATCH_SIZE]
            stmt = pg_insert(MedicineMaster).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=["record_uid"],
                set_={
                    "brand_name": stmt.excluded.brand_name,
                    "brand_name_norm": stmt.excluded.brand_name_norm,
                    "manufacturer": stmt.excluded.manufacturer,
                    "brand_mrp": stmt.excluded.brand_mrp,
                    "pack_size_label": stmt.excluded.pack_size_label,
                    "unit_count": stmt.excluded.unit_count,
                    "brand_unit_price": stmt.excluded.brand_unit_price,
                    "dosage_form": stmt.excluded.dosage_form,
                    "therapeutic_class": stmt.excluded.therapeutic_class,
                    "is_discontinued": stmt.excluded.is_discontinued,
                    "canonical_salt_key": stmt.excluded.canonical_salt_key,
                    "raw_composition": stmt.excluded.raw_composition,
                    "habit_forming": stmt.excluded.habit_forming,
                    "contains_paracetamol": stmt.excluded.contains_paracetamol,
                    "schedule_class": stmt.excluded.schedule_class,
                    "is_nlem_essential": stmt.excluded.is_nlem_essential,
                    "available_at_primary_phc": stmt.excluded.available_at_primary_phc,
                    "jan_aushadhi_code": stmt.excluded.jan_aushadhi_code,
                    "jan_aushadhi_name": stmt.excluded.jan_aushadhi_name,
                    "jan_aushadhi_unit_size": stmt.excluded.jan_aushadhi_unit_size,
                    "jan_aushadhi_dosage_form": stmt.excluded.jan_aushadhi_dosage_form,
                    "jan_aushadhi_mrp": stmt.excluded.jan_aushadhi_mrp,
                    "jan_aushadhi_unit_count": stmt.excluded.jan_aushadhi_unit_count,
                    "ja_unit_price": stmt.excluded.ja_unit_price,
                    "match_confidence": stmt.excluded.match_confidence,
                    "pmbi_under_process": stmt.excluded.pmbi_under_process,
                    "savings_pct": stmt.excluded.savings_pct,
                    "price_anomaly_flag": stmt.excluded.price_anomaly_flag,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
            if (idx // BATCH_SIZE + 1) % 25 == 0:
                print(f"      Processed {min(idx + BATCH_SIZE, len(records)):,}/{len(records):,} rows...")
        await session.commit()

    print("[4/4] Verifying ingested table counts...")
    async with AsyncSessionLocal() as session:
        total = (await session.execute(select(func.count(MedicineMaster.id)))).scalar_one()
        with_ja = (
            await session.execute(
                select(func.count(MedicineMaster.id)).where(
                    MedicineMaster.jan_aushadhi_code.isnot(None)
                )
            )
        ).scalar_one()
    print(f"      Total rows in 'medicine_master': {total:,} | With Jan Aushadhi match: {with_ja:,}")


if __name__ == "__main__":
    asyncio.run(ingest_medicine_master())
