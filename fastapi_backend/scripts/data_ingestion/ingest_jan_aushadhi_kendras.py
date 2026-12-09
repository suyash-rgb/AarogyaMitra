"""Create the jan_aushadhi_kendras table and ingest datasets/jan_aushadhi_kendras.csv."""

import asyncio
import csv
import datetime
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BACKEND_DIR))
load_dotenv(BACKEND_DIR / ".env")

from app.db.models.jan_aushadhi_kendra import JanAushadhiKendra  # noqa: E402
from app.db.session import AsyncSessionLocal, engine  # noqa: E402

CSV_PATH = BACKEND_DIR / "datasets" / "jan_aushadhi_kendras.csv"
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


def _load_csv_records(csv_path: Path) -> List[Dict[str, Any]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Dataset not found at {csv_path}")

    now = datetime.datetime.utcnow()
    records: List[Dict[str, Any]] = []
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            kendra_id = _clean_str(row.get("kendra_id"))
            kendra_name = _clean_str(row.get("kendra_name"))
            district = _clean_str(row.get("district")) or ""
            state = _clean_str(row.get("state")) or ""
            if not kendra_id or not kendra_name:
                continue

            records.append(
                {
                    "kendra_id": kendra_id,
                    "kendra_name": kendra_name,
                    "contact_person": _clean_str(row.get("contact_person")),
                    "address": _clean_str(row.get("address")),
                    "pincode": _clean_str(row.get("pincode")),
                    "district": district,
                    "state": state,
                    "phone": _clean_str(row.get("phone")),
                    "latitude": _parse_float(row.get("latitude")),
                    "longitude": _parse_float(row.get("longitude")),
                    "created_at": now,
                    "updated_at": now,
                }
            )
    return records


async def ingest_jan_aushadhi_kendras() -> None:
    print(f"[1/4] Creating table '{JanAushadhiKendra.__tablename__}' if not exists...")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: JanAushadhiKendra.__table__.create(sync_conn, checkfirst=True)
        )

    print(f"[2/4] Reading CSV from {CSV_PATH}...")
    records = _load_csv_records(CSV_PATH)
    print(f"      Loaded {len(records)} records from CSV.")

    print(f"[3/4] Upserting into PostgreSQL in batches of {BATCH_SIZE}...")
    async with AsyncSessionLocal() as session:
        for idx in range(0, len(records), BATCH_SIZE):
            batch = records[idx : idx + BATCH_SIZE]
            stmt = pg_insert(JanAushadhiKendra).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=["kendra_id"],
                set_={
                    "kendra_name": stmt.excluded.kendra_name,
                    "contact_person": stmt.excluded.contact_person,
                    "address": stmt.excluded.address,
                    "pincode": stmt.excluded.pincode,
                    "district": stmt.excluded.district,
                    "state": stmt.excluded.state,
                    "phone": stmt.excluded.phone,
                    "latitude": stmt.excluded.latitude,
                    "longitude": stmt.excluded.longitude,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            await session.execute(stmt)
        await session.commit()

    print("[4/4] Verifying ingested table counts...")
    async with AsyncSessionLocal() as session:
        total = (await session.execute(select(func.count(JanAushadhiKendra.id)))).scalar_one()
        with_contact = (
            await session.execute(
                select(func.count(JanAushadhiKendra.id)).where(
                    JanAushadhiKendra.contact_person.isnot(None)
                )
            )
        ).scalar_one()
        with_phone = (
            await session.execute(
                select(func.count(JanAushadhiKendra.id)).where(
                    JanAushadhiKendra.phone.isnot(None)
                )
            )
        ).scalar_one()
        with_coords = (
            await session.execute(
                select(func.count(JanAushadhiKendra.id)).where(
                    JanAushadhiKendra.latitude.isnot(None),
                    JanAushadhiKendra.longitude.isnot(None),
                )
            )
        ).scalar_one()
        distinct_states = (
            await session.execute(select(func.count(func.distinct(JanAushadhiKendra.state))))
        ).scalar_one()

    print(
        f"Verification complete:\n"
        f"  total_rows      = {total}\n"
        f"  with_contact    = {with_contact}\n"
        f"  with_phone      = {with_phone}\n"
        f"  with_coords     = {with_coords}\n"
        f"  distinct_states = {distinct_states}"
    )
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(ingest_jan_aushadhi_kendras())
