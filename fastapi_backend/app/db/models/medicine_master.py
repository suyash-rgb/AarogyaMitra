import datetime
from typing import Optional
from sqlalchemy import Boolean, DateTime, Float, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class MedicineMaster(Base):
    """Unified branded-to-Jan-Aushadhi medicine catalog (315k+ brands)."""

    __tablename__ = "medicine_master"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_uid: Mapped[str] = mapped_column(String(40), unique=True, index=True, nullable=False)

    # Brand & Pricing
    brand_name: Mapped[str] = mapped_column(String(255), nullable=False)
    brand_name_norm: Mapped[str] = mapped_column(String(255), nullable=False)
    manufacturer: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    brand_mrp: Mapped[Optional[float]] = mapped_column(Numeric(12, 2), nullable=True)
    pack_size_label: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    unit_count: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    brand_unit_price: Mapped[Optional[float]] = mapped_column(Numeric(12, 4), nullable=True)
    dosage_form: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    therapeutic_class: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    is_discontinued: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Composition & Regulatory Flags
    canonical_salt_key: Mapped[str] = mapped_column(String(350), index=True, nullable=False)
    raw_composition: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    habit_forming: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    contains_paracetamol: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    schedule_class: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    is_nlem_essential: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    available_at_primary_phc: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Jan Aushadhi Match & Savings
    jan_aushadhi_code: Mapped[Optional[str]] = mapped_column(String(50), index=True, nullable=True)
    jan_aushadhi_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    jan_aushadhi_unit_size: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    jan_aushadhi_dosage_form: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    jan_aushadhi_mrp: Mapped[Optional[float]] = mapped_column(Numeric(12, 2), nullable=True)
    jan_aushadhi_unit_count: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ja_unit_price: Mapped[Optional[float]] = mapped_column(Numeric(12, 4), nullable=True)
    match_confidence: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    pmbi_under_process: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    savings_pct: Mapped[Optional[float]] = mapped_column(Numeric(10, 2), nullable=True)
    price_anomaly_flag: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=datetime.datetime.utcnow)
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime,
        default=datetime.datetime.utcnow,
        onupdate=datetime.datetime.utcnow,
    )

    __table_args__ = (
        Index("idx_med_master_brand_trgm", "brand_name_norm", postgresql_using="gin", postgresql_ops={"brand_name_norm": "gin_trgm_ops"}),
        Index("idx_med_master_discontinued", "is_discontinued"),
        Index("idx_med_master_nlem", "is_nlem_essential"),
    )
