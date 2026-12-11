import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from db import Base, Invoice, init_db


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self):
        self.engine.dispose()

    def make_invoice(self, *, invoice_number="INV-1", digest="a" * 64):
        return Invoice(
            vendor_name="Acme",
            vendor_gstin="29ABCDE1234F1Z5",
            vendor_key="acme",
            invoice_number=invoice_number,
            invoice_key=invoice_number.casefold(),
            invoice_date=date(2026, 1, 1),
            currency="USD",
            subtotal=Decimal("100.00"),
            tax=Decimal("10.00"),
            total=Decimal("110.00"),
            line_items=[{"description": "demo", "amount": 110}],
            validation_issues=[],
            file_sha256=digest,
        )

    def test_invoice_round_trip(self):
        with self.Session() as session:
            session.add(self.make_invoice())
            session.commit()
        with self.Session() as session:
            saved = session.scalar(select(Invoice))
            self.assertEqual(saved.total, Decimal("110.00"))
            self.assertEqual(saved.line_items[0]["description"], "demo")
            self.assertEqual(saved.invoice_date, date(2026, 1, 1))
            self.assertEqual(saved.approval_status, "pending")
            self.assertEqual(saved.payment_status, "unpaid")
            self.assertEqual(saved.vendor_gstin, "29ABCDE1234F1Z5")

    def test_existing_schema_receives_workflow_columns(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TABLE invoices (
                    id INTEGER PRIMARY KEY, created_at DATETIME NOT NULL,
                    vendor_name VARCHAR(300), vendor_key VARCHAR(300),
                    invoice_number VARCHAR(160), invoice_key VARCHAR(160),
                    invoice_date DATE, due_date DATE, currency VARCHAR(12) NOT NULL DEFAULT 'USD',
                    subtotal NUMERIC(14,2), tax NUMERIC(14,2), total NUMERIC(14,2), description TEXT,
                    line_items JSON NOT NULL, validation_issues JSON NOT NULL,
                    file_sha256 VARCHAR(64) NOT NULL UNIQUE
                )
            """)
        init_db(engine)
        columns = {column["name"] for column in inspect(engine).get_columns("invoices")}
        self.assertTrue({"vendor_gstin", "extraction_method", "approval_status", "payment_status"}.issubset(columns))
        engine.dispose()

    def test_concurrent_database_initialization_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            url = "sqlite:///" + (Path(directory) / "concurrent.db").as_posix()
            engine = create_engine(url, connect_args={"check_same_thread": False})
            with ThreadPoolExecutor(max_workers=8) as workers:
                list(workers.map(lambda _: init_db(engine), range(12)))
            table_names = set(inspect(engine).get_table_names())
            self.assertTrue({"invoices", "audit_logs"}.issubset(table_names))
            engine.dispose()

    def test_duplicate_vendor_invoice_is_rejected(self):
        with self.Session() as session:
            session.add(self.make_invoice())
            session.commit()
            session.add(self.make_invoice(digest="b" * 64))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_duplicate_file_hash_is_rejected(self):
        with self.Session() as session:
            session.add(self.make_invoice())
            session.commit()
            session.add(self.make_invoice(invoice_number="INV-2"))
            with self.assertRaises(IntegrityError):
                session.commit()


if __name__ == "__main__":
    unittest.main()
