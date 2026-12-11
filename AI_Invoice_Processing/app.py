"""AI Invoice Processing & Conversational Finance Assistant."""
from __future__ import annotations

import hmac
import json
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from html import escape
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd
import streamlit as st
from dotenv import load_dotenv
load_dotenv()

from config import get_setting

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError

from db import AuditLog, Invoice, SessionLocal, init_db
from services import (
    InvoiceInputError,
    chat_with_invoices,
    extract_invoice_from_upload,
    invoice_keys,
    invoice_status,
    sha256_bytes,
    suggested_approval_lane,
    to_invoice_context,
    validate_invoice,
)

st.set_page_config(page_title="AI Invoice Processing", page_icon="🧾", layout="wide")
init_db()
st.markdown(
    """
    <style>
    :root { --ink:#172b3a; --muted:#657887; --brand:#126e61; --brand-soft:#e7f5f1; --canvas:#f4f7fa; }
    .stApp { background:var(--canvas); color:var(--ink); }
    .block-container { max-width:1420px; padding:1.5rem 2rem 3rem; }
    [data-testid="stSidebar"] > div:first-child { background:linear-gradient(180deg,#102a3a 0%,#17384b 100%); }
    [data-testid="stSidebar"] * { color:#f3f7fa; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label { border-radius:10px; padding:.28rem .45rem; }
    [data-testid="stSidebar"] [data-testid="stRadio"] label:hover { background:#ffffff16; }
    .side-brand { display:flex; align-items:center; gap:12px; padding:10px 2px 18px; }
    .side-mark { width:42px; height:42px; display:grid; place-items:center; border-radius:13px; background:#c8f3e6; color:#0a5547; font-weight:900; font-size:1.05rem; }
    .side-title { color:white; font-size:1.05rem; font-weight:800; line-height:1.2; }
    .side-subtitle { color:#c0d4df; font-size:.76rem; margin-top:3px; }
    .page-hero { padding:24px 28px; border-radius:18px; margin:0 0 22px; color:white; background:linear-gradient(120deg,#123247,#16695e); box-shadow:0 12px 30px #16384b22; }
    .page-eyebrow { letter-spacing:.13em; text-transform:uppercase; font-size:.72rem; font-weight:800; color:#c5eee1; }
    .page-title { font-size:clamp(1.6rem,3vw,2.25rem); line-height:1.18; font-weight:850; margin:6px 0; }
    .page-subtitle { color:#e0eeef; font-size:.98rem; max-width:820px; }
    [data-testid="stMetric"] { background:white; border:1px solid #e3eaf0; padding:15px; border-radius:14px; box-shadow:0 5px 15px #17384b0b; }
    [data-testid="stDataFrame"] { border:1px solid #e3eaf0; border-radius:12px; overflow:hidden; }
    [data-testid="stForm"] { background:#fff; border:1px solid #e3eaf0; border-radius:14px; padding:16px; }
    .stButton button { border-radius:10px; font-weight:700; min-height:2.65rem; }
    [data-testid="stFileUploader"] { background:#fff; border:1px dashed #96b7ae; border-radius:14px; padding:10px; }
    </style>
    """,
    unsafe_allow_html=True,
)



def require_login() -> bool:
    configured = get_setting("APP_PASSWORD", "")
    if not configured:
        st.error("APP_PASSWORD is not configured. Add it to .env locally or to your Streamlit Cloud Secrets or environment variables.")
        st.stop()
    if st.session_state.get("authenticated"):
        return True
    st.title("🧾 Invoice Finance Assistant")
    st.caption("Sign in to this workshop demo.")
    with st.form("login_form"):
        password = st.text_input("App password", type="password")
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        if hmac.compare_digest(password.encode("utf-8"), configured.encode("utf-8")):
            st.session_state.authenticated = True
            st.rerun()
        st.error("Incorrect password.")
    st.info("This is a single shared-password demo, not a multi-user identity system.")
    return False


if not require_login():
    st.stop()


def page_header(title: str, subtitle: str, eyebrow: str = "AI FINANCE WORKSPACE") -> None:
    banner = (
        f'<div class="page-hero"><div class="page-eyebrow">{escape(eyebrow)}</div>'
        f'<div class="page-title">{escape(title)}</div><div class="page-subtitle">{escape(subtitle)}</div></div>'
    )
    st.markdown(banner, unsafe_allow_html=True)


def flash_and_rerun(message: str, level: str = "success") -> None:
    if level not in {"success", "info", "warning", "error"}:
        level = "info"
    st.session_state["flash_notice"] = (level, message)
    st.rerun()


flash_notice = st.session_state.pop("flash_notice", None)
if flash_notice:
    level, message = flash_notice
    getattr(st, level)(message)


def get_all_invoices() -> list[Invoice]:
    with SessionLocal() as session:
        return list(session.scalars(select(Invoice).order_by(Invoice.created_at.desc(), Invoice.id.desc())))


def parse_money(raw: str) -> Decimal | None:
    if not raw.strip():
        return None
    try:
        value = Decimal(raw.strip().replace(",", "").replace("$", "").replace("€", "").replace("£", ""))
        if not value.is_finite():
            raise InvalidOperation
        return value.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("Enter a valid finite number, for example 125.50.") from exc


def parse_date(raw: str) -> date | None:
    if not raw.strip():
        return None
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise ValueError("Enter a date as YYYY-MM-DD or leave it blank.") from exc


def duplicate_for(vendor: str, number: str, digest: str) -> Invoice | None:
    vendor_key, invoice_key = invoice_keys(vendor, number)
    with SessionLocal() as session:
        if vendor_key and invoice_key:
            record = session.scalar(
                select(Invoice).where(Invoice.vendor_key == vendor_key, Invoice.invoice_key == invoice_key)
            )
            if record:
                return record
        return session.scalar(select(Invoice).where(Invoice.file_sha256 == digest))


def save_invoice(values: dict[str, Any], digest: str, extraction_method: str) -> None:
    vendor_key, invoice_key = invoice_keys(values.get("vendor_name"), values.get("invoice_number"))
    with SessionLocal() as session:
        record = Invoice(
            vendor_name=(values.get("vendor_name") or "").strip() or None,
            vendor_gstin=(values.get("vendor_gstin") or "").strip().upper() or None,
            vendor_key=vendor_key,
            invoice_number=(values.get("invoice_number") or "").strip() or None,
            invoice_key=invoice_key,
            invoice_date=values.get("invoice_date"),
            due_date=values.get("due_date"),
            currency=(values.get("currency") or "USD").strip().upper()[:12] or "USD",
            subtotal=values.get("subtotal"),
            tax=values.get("tax"),
            total=values.get("total"),
            description=(values.get("description") or "").strip() or None,
            line_items=values.get("line_items") or [],
            validation_issues=values.get("validation_issues") or [],
            file_sha256=digest,
            extraction_method=extraction_method,
            approval_status="pending",
            payment_status="unpaid",
        )
        session.add(record)
        try:
            session.flush()
            session.add(AuditLog(
                entity_id=record.id,
                action="invoice.created",
                actor="system",
                note="Invoice uploaded and saved for human review.",
                details={"approval_status": "pending", "payment_status": "unpaid", "extraction_method": extraction_method},
            ))
            session.commit()
        except IntegrityError:
            session.rollback()
            raise ValueError("This invoice appears to be a duplicate (same vendor + invoice number or same file).")


def update_approval(invoice_id: int, status: str, actor: str, note: str) -> None:
    if status not in {"approved", "rejected"}:
        raise ValueError("Choose approve or reject.")
    actor = actor.strip()
    if not actor:
        raise ValueError("Enter the reviewer name for the audit trail.")
    with SessionLocal() as session:
        record = session.get(Invoice, invoice_id)
        if record is None:
            raise ValueError("Invoice no longer exists.")
        previous = record.approval_status
        record.approval_status = status
        record.approver_name = actor[:160]
        record.approval_note = note.strip() or None
        record.approval_updated_at = datetime.now(timezone.utc)
        session.add(AuditLog(
            entity_id=record.id,
            action=f"approval.{status}",
            actor=actor[:160],
            note=note.strip() or None,
            details={"from": previous, "to": status},
        ))
        session.commit()


def update_payment(invoice_id: int, status: str, actor: str, note: str) -> None:
    if status not in {"unpaid", "paid"}:
        raise ValueError("Choose unpaid or paid.")
    actor = actor.strip()
    if not actor:
        raise ValueError("Enter the operator name for the audit trail.")
    with SessionLocal() as session:
        record = session.get(Invoice, invoice_id)
        if record is None:
            raise ValueError("Invoice no longer exists.")
        previous = record.payment_status
        record.payment_status = status
        session.add(AuditLog(
            entity_id=record.id,
            action=f"payment.{status}",
            actor=actor[:160],
            note=note.strip() or None,
            details={"from": previous, "to": status},
        ))
        session.commit()


def delete_invoice_record(invoice_id: int) -> None:
    with SessionLocal() as session:
        record = session.get(Invoice, invoice_id)
        if record is None:
            return
        session.add(AuditLog(
            entity_id=record.id,
            action="invoice.deleted",
            actor="demo user",
            note="Invoice record deleted by user.",
            details={"vendor_name": record.vendor_name, "invoice_number": record.invoice_number},
        ))
        session.delete(record)
        session.commit()


def money_text(value: Any, currency: str) -> str:
    return f"{currency} {Decimal(str(value)):,.2f}" if value is not None else "—"


def render_upload() -> None:
    page_header("Invoice intake & review", "Upload a PDF or invoice image, preview it beside the extraction flow, then review every field before saving.")
    st.warning(
        "Workshop demo only: use synthetic documents. Text from ordinary PDFs, and the full document for scanned PDFs/images, "
        "is sent to Gemini when extraction runs. Source files and raw text are not saved by this app."
    )
    upload = st.file_uploader("Choose a PDF, PNG, or JPEG invoice", type=["pdf", "png", "jpg", "jpeg"])
    if upload is None:
        with st.container(border=True):
            st.markdown("### Start with a document")
            st.write("Upload a synthetic invoice to preview it, extract fields, and inspect the result before adding it to your finance workspace.")
        return

    data = upload.getvalue()
    digest = sha256_bytes(data)
    suffix = Path(upload.name).suffix.casefold()
    if st.session_state.get("pending_hash") not in (None, digest):
        for key in ("pending_invoice", "pending_hash", "pending_method"):
            st.session_state.pop(key, None)

    preview_col, control_col = st.columns([1.2, 0.8], gap="large")
    with preview_col:
        with st.container(border=True):
            st.markdown("### Document preview")
            if suffix == ".pdf":
                st.pdf(data, height=620, key=f"invoice-preview-{digest[:10]}", alt="Uploaded invoice PDF preview")
            else:
                st.image(data, caption=upload.name, width="stretch")
            st.caption("Preview only. The original file is not stored in the invoice database.")
    with control_col:
        with st.container(border=True):
            st.markdown("### File summary")
            st.metric("Upload size", f"{len(data) / 1024:.0f} KB")
            st.caption(f"Filename: {upload.name}")
            if suffix == ".pdf":
                st.info("Text PDFs are parsed locally with Python. Scanned PDFs fall back to Gemini document reading.")
            else:
                st.info("Invoice image will be sent to Gemini for visual field extraction.")
            consent = st.checkbox("I confirm this is synthetic/demo data and consent to sending its text or document to Gemini.")
            extract_clicked = st.button("Extract invoice", type="primary", disabled=not consent, width="stretch")

    if extract_clicked:
        existing = duplicate_for("", "", digest)
        if existing:
            st.error(f"This exact file was already saved as invoice #{existing.id}.")
            return
        with st.spinner("Extracting invoice fields with Gemini?"):
            try:
                extracted, extraction_method = extract_invoice_from_upload(
                    data, upload.name, get_setting("GEMINI_API_KEY", ""), get_setting("GEMINI_MODEL")
                )
                st.session_state.pending_invoice = extracted
                st.session_state.pending_hash = digest
                st.session_state.pending_method = extraction_method
            except InvoiceInputError as exc:
                st.error(str(exc))
                return
        st.success(f"Extraction complete using {extraction_method}. Review every field below.")

    pending = st.session_state.get("pending_invoice")
    pending_hash = st.session_state.get("pending_hash")
    if not pending or not pending_hash:
        return
    st.subheader("Review extracted fields")
    with st.form("review_invoice"):
        c1, c2 = st.columns(2)
        vendor = c1.text_input("Vendor name", value=str(pending.get("vendor_name") or ""))
        gstin = c2.text_input("Vendor GSTIN (India, if present)", value=str(pending.get("vendor_gstin") or ""), max_chars=20)
        number = c1.text_input("Invoice number", value=str(pending.get("invoice_number") or ""))
        invoice_date = c2.text_input("Invoice date (YYYY-MM-DD)", value=str(pending.get("invoice_date") or ""))
        due_date = c1.text_input("Due date (YYYY-MM-DD)", value=str(pending.get("due_date") or ""))
        currency = c2.text_input("Currency", value=str(pending.get("currency") or "USD"), max_chars=12)
        subtotal = c1.text_input("Subtotal", value=str(pending.get("subtotal") if pending.get("subtotal") is not None else ""))
        tax = c2.text_input("Tax", value=str(pending.get("tax") if pending.get("tax") is not None else ""))
        total = c1.text_input("Total", value=str(pending.get("total") if pending.get("total") is not None else ""))
        description = st.text_area("Description", value=str(pending.get("description") or ""), height=90)
        line_items_json = st.text_area(
            "Line items (JSON)",
            value=json.dumps(pending.get("line_items") or [], ensure_ascii=False, indent=2),
            height=160,
            help="Edit as a JSON array, or leave as [] if there are no line items.",
        )
        save = st.form_submit_button("Validate and save invoice", type="primary")
    if not save:
        return
    try:
        items = json.loads(line_items_json or "[]")
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ValueError("Line items must be a JSON array of objects.")
        values = {
            "vendor_name": vendor,
            "vendor_gstin": gstin,
            "invoice_number": number,
            "invoice_date": parse_date(invoice_date),
            "due_date": parse_date(due_date),
            "currency": currency,
            "subtotal": parse_money(subtotal),
            "tax": parse_money(tax),
            "total": parse_money(total),
            "description": description,
            "line_items": items[:100],
        }
        issues = validate_invoice(values)
        values["validation_issues"] = issues
        save_invoice(values, pending_hash, st.session_state.get("pending_method", "Manual review"))
        for key in ("pending_invoice", "pending_hash", "pending_method"):
            st.session_state.pop(key, None)
        st.success(f"Invoice saved for approval. Validation: {invoice_status(issues)}")
        if issues:
            for issue in issues:
                st.write(f"- {issue}")
    except (ValueError, json.JSONDecodeError) as exc:
        st.error(str(exc))


def render_invoices(invoices: list[Invoice]) -> None:
    page_header("Invoice workspace", "Search records, inspect extraction details, and update payment status.")
    if not invoices:
        st.info("No invoices yet. Start from **Upload invoice**.")
        return
    query = st.text_input("Search vendor, GSTIN, or invoice number")
    filtered = [
        item for item in invoices
        if not query
        or query.casefold() in (item.vendor_name or "").casefold()
        or query.casefold() in (item.invoice_number or "").casefold()
        or query.casefold() in (item.vendor_gstin or "").casefold()
    ]
    rows = [
        {
            "ID": item.id,
            "Vendor": item.vendor_name or "?",
            "GSTIN": item.vendor_gstin or "?",
            "Invoice #": item.invoice_number or "?",
            "Invoice date": item.invoice_date.isoformat() if item.invoice_date else "?",
            "Due date": item.due_date.isoformat() if item.due_date else "?",
            "Currency": item.currency,
            "Total": float(item.total) if item.total is not None else None,
            "Validation": invoice_status(item.validation_issues or []),
            "Approval": item.approval_status.title(),
            "Payment": item.payment_status.title(),
            "Extraction": item.extraction_method,
        }
        for item in filtered
    ]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    if not filtered:
        return
    labels = {
        f"#{item.id} ? {item.vendor_name or 'Unknown vendor'} ? {item.invoice_number or 'No number'}": item
        for item in filtered
    }
    item = labels[st.selectbox("Inspect an invoice", list(labels))]
    a, b, c, d = st.columns(4)
    a.metric("Invoice total", money_text(item.total, item.currency))
    b.metric("Invoice date", item.invoice_date.isoformat() if item.invoice_date else "?")
    c.metric("Due date", item.due_date.isoformat() if item.due_date else "?")
    d.metric("Payment", item.payment_status.title())
    st.write(f"**Vendor GSTIN:** {item.vendor_gstin or '?'} (format checked only; not verified against the GST portal)")
    st.write(f"**Approval:** {item.approval_status.title()} ? Suggested lane: {suggested_approval_lane(item.total, item.currency)}")
    if item.approver_name:
        st.write(f"**Reviewed by:** {item.approver_name} ? {item.approval_note or 'No note'}")
    st.write(f"**Extraction method:** {item.extraction_method}")
    st.write(f"**Description:** {item.description or '?'}")
    st.write(f"**Validation:** {invoice_status(item.validation_issues or [])}")
    for issue in item.validation_issues or []:
        st.write(f"- {issue}")
    st.write("**Line items**")
    st.json(item.line_items or [])

    with st.expander("Record a payment status (demo only; no payment is initiated)"):
        with st.form(f"payment-form-{item.id}"):
            actor = st.text_input("Recorded by", key=f"payment-actor-{item.id}")
            payment_status = st.selectbox("Payment status", ["unpaid", "paid"], index=0 if item.payment_status == "unpaid" else 1, key=f"payment-status-{item.id}")
            payment_note = st.text_input("Payment note / reference (optional)", key=f"payment-note-{item.id}")
            payment_submit = st.form_submit_button("Save payment status")
        if payment_submit:
            try:
                update_payment(item.id, payment_status, actor, payment_note)
                flash_and_rerun("Payment status updated.", "success")
            except ValueError as exc:
                st.error(str(exc))

    with st.expander("Delete this demo record"):
        confirm = st.checkbox(f"Confirm deletion of invoice #{item.id}", key=f"delete-confirm-{item.id}")
        if st.button("Delete invoice", disabled=not confirm, key=f"delete-{item.id}"):
            delete_invoice_record(item.id)
            flash_and_rerun("Invoice deleted; its audit event is retained.")


def render_dashboard(invoices: list[Invoice]) -> None:
    page_header("Finance overview", "A clean snapshot of approvals, outstanding balances, and upcoming due dates.")
    try:
        today = datetime.now(ZoneInfo(get_setting("APP_TIMEZONE", "Asia/Kolkata"))).date()
    except ZoneInfoNotFoundError:
        today = date.today()
    overdue = [i for i in invoices if i.payment_status == "unpaid" and i.due_date and i.due_date < today]
    due_soon = [i for i in invoices if i.payment_status == "unpaid" and i.due_date and today <= i.due_date <= today + timedelta(days=7)]
    pending_approvals = [i for i in invoices if i.approval_status == "pending"]
    metrics = st.columns(4)
    metrics[0].metric("Invoices", len(invoices))
    metrics[1].metric("Awaiting approval", len(pending_approvals))
    metrics[2].metric("Overdue unpaid", len(overdue))
    metrics[3].metric("Due in 7 days", len(due_soon))
    if not invoices:
        st.info("Add a few synthetic invoices to see analytics and workflow status.")
        return

    currencies: dict[str, Decimal] = {}
    unpaid: dict[str, Decimal] = {}
    for item in invoices:
        if item.total is not None:
            amount = Decimal(item.total)
            currencies[item.currency] = currencies.get(item.currency, Decimal("0")) + amount
            if item.payment_status == "unpaid":
                unpaid[item.currency] = unpaid.get(item.currency, Decimal("0")) + amount
    st.subheader("Recorded totals by currency")
    cols = st.columns(max(1, min(4, len(currencies))))
    for idx, (currency, total) in enumerate(sorted(currencies.items())):
        cols[idx % len(cols)].metric(f"{currency} total", f"{total:,.2f}")
    st.subheader("Outstanding balances by currency")
    cols = st.columns(max(1, min(4, len(unpaid))))
    for idx, (currency, total) in enumerate(sorted(unpaid.items())):
        cols[idx % len(cols)].metric(f"{currency} unpaid", f"{total:,.2f}")

    rows = []
    for item in invoices:
        if item.total is not None and item.invoice_date:
            rows.append({"Month": item.invoice_date.strftime("%Y-%m"), "Currency": item.currency, "Total": float(item.total)})
    if rows:
        st.subheader("Invoice totals by month and currency")
        frame = pd.DataFrame(rows).groupby(["Month", "Currency"], as_index=False)["Total"].sum()
        chart = frame.pivot(index="Month", columns="Currency", values="Total").fillna(0).sort_index()
        st.bar_chart(chart)
    vendor_rows = [
        {"Vendor": item.vendor_name, "Currency": item.currency, "Total": float(item.total)}
        for item in invoices if item.vendor_name and item.total is not None
    ]
    if vendor_rows:
        st.subheader("Totals by vendor (currencies remain separate)")
        vendor_frame = pd.DataFrame(vendor_rows).groupby(["Vendor", "Currency"], as_index=False)["Total"].sum()
        st.dataframe(vendor_frame.sort_values("Total", ascending=False), hide_index=True, width="stretch")
    if overdue:
        st.subheader("Overdue unpaid invoices")
        st.dataframe(pd.DataFrame([
            {"ID": i.id, "Vendor": i.vendor_name, "Invoice #": i.invoice_number,
             "Due date": i.due_date.isoformat(), "Currency": i.currency,
             "Total": float(i.total) if i.total is not None else None}
            for i in overdue
        ]), hide_index=True, width="stretch")



def render_approvals(invoices: list[Invoice]) -> None:
    page_header("Approval queue", "Review invoices and record human decisions with an audit note.")
    st.caption("Human review only. The typed reviewer name is an audit label, not verified identity or role-based access control.")
    pending = [item for item in invoices if item.approval_status == "pending"]
    if not pending:
        st.success("No invoices are waiting for approval.")
        return
    queue = pd.DataFrame([
        {"ID": i.id, "Vendor": i.vendor_name or "?", "Invoice #": i.invoice_number or "?",
         "Amount": money_text(i.total, i.currency), "Suggested lane": suggested_approval_lane(i.total, i.currency),
         "Validation": invoice_status(i.validation_issues or [])}
        for i in pending
    ])
    st.dataframe(queue, hide_index=True, width="stretch")
    labels = {f"#{i.id} ? {i.vendor_name or 'Unknown vendor'} ? {i.invoice_number or 'No number'}": i for i in pending}
    item = labels[st.selectbox("Select invoice for review", list(labels))]
    st.write(f"**Amount:** {money_text(item.total, item.currency)} ? **Suggested lane:** {suggested_approval_lane(item.total, item.currency)}")
    for issue in item.validation_issues or []:
        st.write(f"- {issue}")
    with st.form(f"approval-{item.id}"):
        actor = st.text_input("Reviewer name")
        decision = st.radio("Decision", ["Approve", "Reject"], horizontal=True)
        note = st.text_area("Review note (required for rejection, optional otherwise)")
        submit = st.form_submit_button("Record decision", type="primary")
    if submit:
        if decision == "Reject" and not note.strip():
            st.error("Add a brief reason when rejecting an invoice.")
            return
        try:
            status = "approved" if decision == "Approve" else "rejected"
            update_approval(item.id, status, actor, note)
            flash_and_rerun(f"Invoice {status}.")
        except ValueError as exc:
            st.error(str(exc))


def render_audit_trail() -> None:
    page_header("Audit trail", "A chronological record of invoice, approval, and payment changes.")
    st.caption("Records who changed invoice approval/payment states. In this workshop app, names are user-entered, not authenticated identities.")
    with SessionLocal() as session:
        logs = list(session.scalars(select(AuditLog).order_by(desc(AuditLog.created_at), desc(AuditLog.id)).limit(200)))
    if not logs:
        st.info("No activity has been recorded yet.")
        return
    rows = [{
        "Time (UTC)": item.created_at.isoformat(),
        "Invoice ID": item.entity_id,
        "Action": item.action,
        "Actor": item.actor,
        "Note": item.note or "?",
    } for item in logs]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    with st.expander("Inspect audit details"):
        for item in logs[:30]:
            st.markdown(f"**#{item.id} ? Invoice {item.entity_id} ? {item.action}**")
            st.json(item.details or {})


def render_reports(invoices: list[Invoice]) -> None:
    page_header("Reports & exports", "Download a tidy workbook or CSV for finance review.")
    if not invoices:
        st.info("Add invoices to export a workbook.")
        return
    rows = [{
        "Invoice ID": i.id,
        "Vendor": i.vendor_name,
        "Vendor GSTIN": i.vendor_gstin,
        "Invoice number": i.invoice_number,
        "Invoice date": i.invoice_date.isoformat() if i.invoice_date else None,
        "Due date": i.due_date.isoformat() if i.due_date else None,
        "Currency": i.currency,
        "Subtotal": float(i.subtotal) if i.subtotal is not None else None,
        "Tax": float(i.tax) if i.tax is not None else None,
        "Total": float(i.total) if i.total is not None else None,
        "Approval status": i.approval_status,
        "Payment status": i.payment_status,
        "Extraction method": i.extraction_method,
        "Validation status": invoice_status(i.validation_issues or []),
    } for i in invoices]
    frame = pd.DataFrame(rows)
    summary = frame.groupby(["Currency", "Approval status", "Payment status"], dropna=False, as_index=False)["Total"].sum()
    workbook = BytesIO()
    with pd.ExcelWriter(workbook, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name="Invoices", index=False)
        summary.to_excel(writer, sheet_name="Summary", index=False)
    st.download_button(
        "Download Excel workbook",
        data=workbook.getvalue(),
        file_name="invoice_finance_report.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        type="primary",
    )
    st.download_button(
        "Download CSV",
        data=frame.to_csv(index=False).encode("utf-8-sig"),
        file_name="invoice_finance_report.csv",
        mime="text/csv",
    )
    st.dataframe(frame, hide_index=True, width="stretch")


def render_assistant(invoices: list[Invoice]) -> None:
    page_header("Finance assistant", "Ask questions about one invoice or your latest saved records.")
    st.warning("Only synthetic/demo data. Questions and selected invoice fields are sent to Gemini; do not submit confidential financial data.")
    if not invoices:
        st.info("Save an invoice first to start asking questions.")
        return
    options = ["All invoices (latest 50)"] + [
        f"#{item.id} ? {item.vendor_name or 'Unknown vendor'} ? {item.invoice_number or 'No number'}" for item in invoices
    ]
    choice = st.selectbox("Scope", options)
    if choice == options[0]:
        selected = invoices[:50]
        if len(invoices) > 50:
            st.caption("To keep the prompt manageable, only the 50 most recently added invoices are included.")
    else:
        label = choice.split(" ? ", 1)[0]
        selected = [item for item in invoices if f"#{item.id}" == label]
    key = f"assistant:{choice}"
    chats = st.session_state.setdefault("chats", {})
    chats.setdefault(key, [])
    steps_by_scope = st.session_state.setdefault("interaction_steps", {})
    steps_by_scope.setdefault(key, [])
    if st.button("Clear this conversation", key=f"clear-chat-{choice}"):
        chats[key] = []
        steps_by_scope[key] = []
        st.rerun()
    for message in chats[key]:
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
    question = st.chat_input("Ask about totals, vendors, dates, or invoice details")
    if question:
        chats[key].append({"role": "user", "content": question})
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            with st.spinner("Checking the selected invoice records?"):
                try:
                    answer, updated_steps = chat_with_invoices(
                        question,
                        [to_invoice_context(item) for item in selected],
                        get_setting("GEMINI_API_KEY", ""),
                        get_setting("GEMINI_MODEL"),
                        interaction_history=steps_by_scope[key],
                    )
                    steps_by_scope[key] = updated_steps
                except InvoiceInputError as exc:
                    answer = f"I couldn't complete that request: {exc}"
                st.markdown(answer)
        chats[key].append({"role": "assistant", "content": answer})


def render_settings() -> None:
    page_header("Setup & privacy", "Configuration status and the boundaries of this workshop demo.")
    st.markdown(
        """
        - **Authentication:** one shared `APP_PASSWORD` protects this workshop instance; it is not per-user authentication.
        - **Gemini:** `GEMINI_API_KEY` is read from local environment or Streamlit Secrets. `GEMINI_MODEL` overrides the default. In this demo, text layers are extracted locally; scanned PDFs and images use Gemini document/image OCR.
        - **Storage:** SQLite at `SQLITE_PATH`. Local default is `./data/invoices.db`; Community Cloud defaults to `/tmp/invoices.db`, which is temporary.
        - **Timezone:** `APP_TIMEZONE` controls the dashboard's due/overdue date calculation (default `Asia/Kolkata`).
        - **Approvals/payments:** human approval and payment-state tracking only. No payments are initiated. INR approval lanes are suggestions with configurable thresholds, not policy.
        - **GSTIN:** basic format check only; the value is not verified against the GST portal and this is not tax advice.
        - **Privacy:** PDFs/images and extracted text are not persisted; structured fields and audit history are stored. Use synthetic data only.
        - **Limits:** 10 MB per upload, 30 pages for PDFs, 40,000 extracted characters for text PDFs.
        - **Scope:** LangGraph, natural-language SQL, multi-user roles, and autonomous payments are intentionally not enabled in this workshop build.
        """
    )
    st.caption(f"SQLite file: {get_setting('SQLITE_PATH', '/tmp/invoices.db')}. Cloud storage is temporary.")


st.sidebar.markdown(
    '<div class="side-brand"><div class="side-mark">IF</div><div>'
    '<div class="side-title">Invoice Finance</div><div class="side-subtitle">AI operations workspace</div>'
    '</div></div>',
    unsafe_allow_html=True,
)
pages = ["Dashboard", "Upload invoice", "Invoices", "Approvals", "Reports & exports", "Audit trail", "Ask assistant", "Setup & privacy"]
page_labels = {
    "Dashboard": "01  Overview",
    "Upload invoice": "02  Intake & review",
    "Invoices": "03  Invoices",
    "Approvals": "04  Approval queue",
    "Reports & exports": "05  Reports & exports",
    "Audit trail": "06  Audit trail",
    "Ask assistant": "07  Finance assistant",
    "Setup & privacy": "08  Setup & privacy",
}
page = st.sidebar.radio("WORKSPACE", pages, format_func=lambda value: page_labels[value])

invoices = get_all_invoices()
if page == "Dashboard":
    render_dashboard(invoices)
elif page == "Upload invoice":
    render_upload()
elif page == "Invoices":
    render_invoices(invoices)
elif page == "Approvals":
    render_approvals(invoices)
elif page == "Reports & exports":
    render_reports(invoices)
elif page == "Audit trail":
    render_audit_trail()
elif page == "Ask assistant":
    render_assistant(invoices)
else:
    render_settings()

st.sidebar.divider()
if st.sidebar.button("Sign out"):
    st.session_state.authenticated = False
    st.rerun()
st.sidebar.caption("Workshop demo · Do not upload real financial data")
