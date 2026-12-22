"""Create the private_generic_pharmacies table and ingest unified_private_pharmacy_stores.csv."""

import asyncio
import csv
import datetime
import hashlib
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BACKEND_DIR))
load_dotenv(BACKEND_DIR / ".env")

from app.db.models.private_generic_pharmacy import PrivateGenericPharmacy  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402

CSV_PATH = BACKEND_DIR / "datasets" / "new_medicine_pipeline" / "unified_private_pharmacy_stores.csv"
BATCH_SIZE = 1000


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


def _make_store_uid(row: Dict[str, Optional[str]]) -> str:
    raw = "|".join(
        [
            row.get("brand_name") or "",
            row.get("store_name") or "",
            row.get("full_address") or "",
            row.get("city") or "",
            row.get("state") or "",
            row.get("pincode") or "",
            row.get("phone_no") or "",
            row.get("latitude") or "",
            row.get("longitude") or "",
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _load_csv_records(csv_path: Path) -> List[Dict[str, Any]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Dataset not found at {csv_path}")

    now = datetime.datetime.utcnow()
    records: List[Dict[str, Any]] = []
    seen_uids: set[str] = set()

    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            brand_name = _clean_str(row.get("brand_name"))
            store_name = _clean_str(row.get("store_name"))
            if not brand_name or not store_name:
                continue

            store_uid = _make_store_uid(row)
            if store_uid in seen_uids:
                continue
            seen_uids.add(store_uid)

            records.append(
                {
                    "store_uid": store_uid,
                    "brand_name": brand_name,
                    "store_name": store_name,
                    "full_address": _clean_str(row.get("full_address")),
                    "city": _clean_str(row.get("city")),
                    "state": _clean_str(row.get("state")),
                    "phone_no": _clean_str(row.get("phone_no")),
                    "pincode": _clean_str(row.get("pincode")),
                    "maps_url": _clean_str(row.get("maps_url")),
                    "latitude": _parse_float(row.get("latitude")),
                    "longitude": _parse_float(row.get("longitude")),
                    "operating_hours": _clean_str(row.get("operating_hours")),
                    "created_at": now,
                    "updated_at": now,
                }
            )
    return records


async def ingest_private_generic_pharmacies() -> None:
    print(f"[1/4] Creating table '{PrivateGenericPharmacy.__tablename__}' if not exists...")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: PrivateGenericPharmacy.__table__.create(sync_conn, checkfirst=True)
        )

    print(f"[2/4] Reading CSV from {CSV_PATH}...")
    records = _load_csv_records(CSV_PATH)
    print(f"      Loaded {len(records):,} unique records from CSV.")

    print(f"[3/4] Upserting into PostgreSQL in batches of {BATCH_SIZE}...")
    async with AsyncSessionLocal() as session:
        for idx in range(0, len(records), BATCH_SIZE):
            batch = records[idx : idx + BATCH_SIZE]
            stmt = pg_insert(PrivateGenericPharmacy).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=["store_uid"],
                set_={
                    "brand_name": stmt.excluded.brand_name,
                    "store_name": stmt.excluded.store_name,
                    "full_address": stmt.excluded.full_address,
                    "city": stmt.excluded.city,
                    "state": stmt.excluded.state,
                    "phone_no": stmt.excluded.phone_no,
                    "pincode": stmt.excluded.pincode,
                    "maps_url": stmt.excluded.maps_url,
                    "latitude": stmt.excluded.latitude,
                    "longitude": stmt.excluded.longitude,
                    "operating_hours": stmt.excluded.operating_hours,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
        await session.commit()

    print("[4/4] Verifying ingested table counts...")
    async with AsyncSessionLocal() as session:
        total = (await session.execute(select(func.count(PrivateGenericPharmacy.id)))).scalar_one()
        with_coords = (
            await session.execute(
                select(func.count(PrivateGenericPharmacy.id)).where(
                    PrivateGenericPharmacy.latitude.isnot(None),
                    PrivateGenericPharmacy.longitude.isnot(None),
                )
            )
        ).scalar_one()
        with_pincode = (
            await session.execute(
                select(func.count(PrivateGenericPharmacy.id)).where(
                    PrivateGenericPharmacy.pincode.isnot(None)
                )
            )
        ).scalar_one()
        brand_counts = (
            await session.execute(
                select(
                    PrivateGenericPharmacy.brand_name,
                    func.count(PrivateGenericPharmacy.id),
                )
                .group_by(PrivateGenericPharmacy.brand_name)
                .order_by(func.count(PrivateGenericPharmacy.id).desc())
            )
        ).all()

    print(f"      Total rows in '{PrivateGenericPharmacy.__tablename__}': {total:,}")
    print(f"      With coordinates: {with_coords:,} | With pincode: {with_pincode:,}")
    for brand, cnt in brand_counts:
        print(f"        - {brand:22s}: {cnt:,}")


if __name__ == "__main__":
    asyncio.run(ingest_private_generic_pharmacies())
