"""Database configuration, models, and small in-place schema migrations."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import threading
import time

from sqlalchemy import Date, DateTime, Integer, JSON, Numeric, String, Text, UniqueConstraint, create_engine, inspect, text
from sqlalchemy.engine import Engine, URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from config import get_setting



# The Community Cloud source mount can be read-only. Use /tmp there by default,
# while local development keeps its database inside the project data/ folder.
_DEFAULT_SQLITE_PATH = "/tmp/invoices.db" if Path("/mount/src").exists() else "./data/invoices.db"
SQLITE_PATH = str(get_setting("SQLITE_PATH", _DEFAULT_SQLITE_PATH)).strip()
if SQLITE_PATH == ":memory:":
    DATABASE_URL = "sqlite:///:memory:"
else:
    _sqlite_path = Path(SQLITE_PATH).expanduser()
    _sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    if _sqlite_path.is_absolute():
        DATABASE_URL = URL.create("sqlite", database=_sqlite_path.as_posix()).render_as_string(hide_password=False)
    else:
        DATABASE_URL = "sqlite:///" + _sqlite_path.as_posix()
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (UniqueConstraint("vendor_key", "invoice_key", name="uq_invoice_vendor_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    vendor_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    vendor_gstin: Mapped[str | None] = mapped_column(String(20), nullable=True)
    vendor_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    invoice_number: Mapped[str | None] = mapped_column(String(160), nullable=True)
    invoice_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    currency: Mapped[str] = mapped_column(String(12), default="USD", nullable=False)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    tax: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    line_items: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    validation_issues: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(80), default="Text extraction", nullable=False)
    approval_status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    approver_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    approval_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_status: Mapped[str] = mapped_column(String(20), default="unpaid", nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(40), default="invoice", nullable=False)
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    actor: Mapped[str] = mapped_column(String(160), default="demo user", nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


# create_all does not add columns to an already-existing SQLite table.
# Keep this small migration list compatible with SQLite.
_INVOICE_MIGRATIONS = {
    "extraction_method": "VARCHAR(80) NOT NULL DEFAULT 'Text extraction'",
    "vendor_gstin": "VARCHAR(20) NULL",
    "approval_status": "VARCHAR(20) NOT NULL DEFAULT 'pending'",
    "approver_name": "VARCHAR(160) NULL",
    "approval_note": "TEXT NULL",
    "approval_updated_at": "TIMESTAMP NULL",
    "payment_status": "VARCHAR(20) NOT NULL DEFAULT 'unpaid'",
}


_INIT_LOCK = threading.RLock()


def init_db(bind: Engine | None = None) -> None:
    """Create/migrate the schema safely when multiple Streamlit sessions start together."""
    target = bind or engine
    with _INIT_LOCK:
        # Streamlit can run this module for concurrent sessions. SQLite's CREATE TABLE
        # is not atomic with SQLAlchemy's check-first probe, so retry that one race.
        for attempt in range(3):
            try:
                Base.metadata.create_all(bind=target)
                break
            except OperationalError as exc:
                if "already exists" not in str(exc).casefold() or attempt == 2:
                    raise
                time.sleep(0.05 * (attempt + 1))
        columns = {column["name"] for column in inspect(target).get_columns("invoices")}
        with target.begin() as connection:
            for name, declaration in _INVOICE_MIGRATIONS.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE invoices ADD COLUMN {name} {declaration}"))
