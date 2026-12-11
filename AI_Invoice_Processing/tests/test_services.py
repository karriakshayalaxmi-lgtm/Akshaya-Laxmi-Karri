import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from datetime import date
from decimal import Decimal
from io import BytesIO

from pypdf import PdfWriter

from services import (
    InvoiceInputError,
    extract_pdf_text,
    extract_invoice_from_upload,
    invoice_status,
    invoice_keys,
    parse_invoice_json,
    sha256_bytes,
    chat_with_invoices,
    suggested_approval_lane,
    validate_invoice,
)


class ServiceTests(unittest.TestCase):
    def test_pdf_rejects_non_pdf(self):
        with self.assertRaisesRegex(InvoiceInputError, "does not look like a PDF"):
            extract_pdf_text(b"not a pdf")

    def test_pdf_rejects_empty(self):
        with self.assertRaisesRegex(InvoiceInputError, "empty"):
            extract_pdf_text(b"")

    def test_pdfplumber_extracts_local_text_and_tables(self):
        reader = SimpleNamespace(is_encrypted=False, pages=[object()])
        page = MagicMock()
        page.extract_text.return_value = "Vendor: Acme\nInvoice: A-9"
        page.extract_tables.return_value = [[["Description", "Amount"], ["Consulting", "100.00"]]]
        document = MagicMock()
        document.pages = [page]
        pdf_context = MagicMock()
        pdf_context.__enter__.return_value = document
        with patch("services.PdfReader", return_value=reader), patch("services.pdfplumber.open", return_value=pdf_context):
            text = extract_pdf_text(b"%PDF-test-document")
        self.assertIn("Vendor: Acme", text)
        self.assertIn("PAGE 1 TABLE 1", text)
        self.assertIn("Consulting | 100.00", text)

    def test_scanned_pdf_uses_gemini_document_input(self):
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=200)
        pdf = BytesIO()
        writer.write(pdf)
        response = SimpleNamespace(output_text='{"vendor_name":"Acme", "line_items": []}')
        with patch("services.genai.Client") as make_client:
            make_client.return_value.interactions.create.return_value = response
            parsed, method = extract_invoice_from_upload(pdf.getvalue(), "scan.pdf", "test-key")
            request = make_client.return_value.interactions.create.call_args.kwargs
        self.assertEqual(method, "Gemini document OCR")
        self.assertEqual(parsed["vendor_name"], "Acme")
        self.assertEqual(request["input"][0]["type"], "document")
        self.assertEqual(request["input"][0]["mime_type"], "application/pdf")
        self.assertFalse(request["store"])

    def test_image_invoice_uses_gemini_vision_input(self):
        image = b"\x89PNG\r\n\x1a\n" + b"demo image bytes"
        response = SimpleNamespace(output_text='{"vendor_name":"Acme", "line_items": []}')
        with patch("services.genai.Client") as make_client:
            make_client.return_value.interactions.create.return_value = response
            parsed, method = extract_invoice_from_upload(image, "scan.png", "test-key")
            request = make_client.return_value.interactions.create.call_args.kwargs
        self.assertEqual(method, "Gemini image OCR")
        self.assertEqual(parsed["vendor_name"], "Acme")
        self.assertEqual(request["input"][0]["type"], "image")
        self.assertEqual(request["input"][0]["mime_type"], "image/png")

    def test_image_extension_requires_matching_file_signature(self):
        with self.assertRaisesRegex(InvoiceInputError, "valid PDF, PNG, or JPEG"):
            extract_invoice_from_upload(b"not an image", "invoice.png", "test-key")

    def test_hash_is_stable(self):
        self.assertEqual(sha256_bytes(b"abc"), sha256_bytes(b"abc"))
        self.assertNotEqual(sha256_bytes(b"abc"), sha256_bytes(b"abcd"))

    def test_parse_json_and_code_fence(self):
        value = parse_invoice_json('```json\n{"vendor_name":"Acme", "line_items": []}\n```')
        self.assertEqual(value["vendor_name"], "Acme")
        self.assertEqual(value["line_items"], [])

    def test_invalid_json_raises_helpful_error(self):
        with self.assertRaises(InvoiceInputError):
            parse_invoice_json("not json")

    def test_gstin_is_format_checked_not_required(self):
        valid = validate_invoice({
            "vendor_name": "Acme", "invoice_number": "A-1", "vendor_gstin": "29ABCDE1234F1Z5", "total": "1.00"
        })
        invalid = validate_invoice({
            "vendor_name": "Acme", "invoice_number": "A-1", "vendor_gstin": "bad-gstin", "total": "1.00"
        })
        self.assertFalse(any("GSTIN" in issue for issue in valid))
        self.assertTrue(any("GSTIN" in issue for issue in invalid))

    def test_approval_lane_is_inr_only_and_configurable(self):
        self.assertEqual(suggested_approval_lane("9999", "INR"), "Manager")
        self.assertEqual(suggested_approval_lane("10000", "INR"), "Finance manager")
        self.assertEqual(suggested_approval_lane("50001", "INR"), "Admin")
        self.assertEqual(suggested_approval_lane("100", "USD"), "Manual review")

    def test_validation_success(self):
        issues = validate_invoice({
            "vendor_name": "Acme", "invoice_number": "A-1",
            "invoice_date": date(2026, 1, 1), "due_date": date(2026, 2, 1),
            "subtotal": Decimal("100.00"), "tax": Decimal("10.00"), "total": Decimal("110.00"),
        })
        self.assertEqual(issues, [])
        self.assertEqual(invoice_status(issues), "Looks consistent")

    def test_validation_detects_mismatch_and_missing_values(self):
        issues = validate_invoice({"vendor_name": "Acme", "subtotal": "100", "tax": "10", "total": "125"})
        self.assertTrue(any(issue.startswith("ERROR:") and "invoice number" in issue.casefold() for issue in issues))
        self.assertTrue(any(issue.startswith("WARNING:") and "does not equal" in issue for issue in issues))
        self.assertEqual(invoice_status(issues), "Needs review")

    def test_chat_keeps_stateless_interaction_steps_client_side(self):
        model_step_1 = {"type": "model_output", "content": [{"type": "text", "text": "Acme has one invoice."}]}
        model_step_2 = {"type": "model_output", "content": [{"type": "text", "text": "It is due soon."}]}
        response_1 = SimpleNamespace(output_text="Acme has one invoice.", steps=[SimpleNamespace(model_dump=lambda **kwargs: model_step_1)])
        response_2 = SimpleNamespace(output_text="It is due soon.", steps=[SimpleNamespace(model_dump=lambda **kwargs: model_step_2)])
        with patch("services.genai.Client") as make_client:
            client = make_client.return_value
            client.interactions.create.side_effect = [response_1, response_2]
            first_answer, history = chat_with_invoices("How many invoices?", [{"vendor_name": "Acme"}], "key")
            self.assertEqual(first_answer, "Acme has one invoice.")
            first_request = client.interactions.create.call_args_list[0].kwargs
            self.assertFalse(first_request["store"])
            self.assertEqual(first_request["input"][0]["type"], "user_input")
            second_answer, updated = chat_with_invoices(
                "When is it due?", [{"vendor_name": "Acme"}], "key", interaction_history=history
            )
            second_request = client.interactions.create.call_args_list[1].kwargs
            self.assertEqual(second_answer, "It is due soon.")
            self.assertEqual(second_request["input"][1], model_step_1)
            self.assertEqual(second_request["input"][-1]["type"], "user_input")
            self.assertEqual(updated[-1], model_step_2)

    def test_duplicate_key_normalization(self):
        self.assertEqual(invoice_keys("  ACME  Corp ", " INV-01 "), ("acme corp", "inv-01"))


if __name__ == "__main__":
    unittest.main()
