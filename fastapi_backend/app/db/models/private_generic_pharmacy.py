import datetime
from typing import Optional
from sqlalchemy import DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class PrivateGenericPharmacy(Base):
    """Unified directory of private pharmacy & generic medicine retail stores."""

    __tablename__ = "private_generic_pharmacies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    store_uid: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)

    brand_name: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    store_name: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    full_address: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    city: Mapped[Optional[str]] = mapped_column(String(120), index=True, nullable=True)
    state: Mapped[Optional[str]] = mapped_column(String(100), index=True, nullable=True)
    phone_no: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    pincode: Mapped[Optional[str]] = mapped_column(String(10), index=True, nullable=True)
    maps_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(Float, index=True, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, index=True, nullable=True)
    operating_hours: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=datetime.datetime.utcnow)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )

    __table_args__ = (
        Index("idx_pgp_state_city", "state", "city"),
        Index("idx_pgp_lat_lon", "latitude", "longitude"),
        Index("idx_pgp_brand_state", "brand_name", "state"),
    )
