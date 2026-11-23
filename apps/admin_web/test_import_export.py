"""Admin web import/export for payment-related menus."""
import csv
import io
from decimal import Decimal
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from apps.admin_web.import_export import make_xlsx
from apps.payment_gateway.models import GatewayPayment
from apps.payment_gateway.tests import GatewayFixtureMixin
from apps.payments.models import Payment
from apps.student_invoices.models import StudentInvoice
from apps.users.models import User


def csv_upload(text, name="payments.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def read_csv(response):
    return list(csv.reader(io.StringIO(response.content.decode("utf-8"))))


class AdminImportExportTestBase(GatewayFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        admin = User.objects.create_superuser(
            email="import-export-admin@example.com",
            password="StrongPassword123!",
            first_name="Import",
            last_name="Admin",
        )
        self.client.force_login(admin)


class PaymentImportTests(AdminImportExportTestBase):
    url = reverse("admin_web:payment_import")

    def validate(self, text, name="payments.csv"):
        return self.client.post(self.url, {"file": csv_upload(text, name)})

    def confirm(self):
        return self.client.post(self.url, {"confirm": "1"})

    def test_page_renders(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Import Payments")
        self.assertContains(response, "invoice_no")

    def test_valid_file_creates_submitted_manual_payments(self):
        response = self.validate("invoice_no,amount,payment_method\nINV-GW-001,50000,bank_transfer\nINV-GW-002,,cash\n")
        self.assertContains(response, "All rows are valid")
        self.assertFalse(Payment.objects.exists(), "validation must not write anything")

        response = self.confirm()
        self.assertRedirects(response, reverse("admin_web:payment_list"))
        first = Payment.objects.get(student_invoice=self.invoice)
        second = Payment.objects.get(student_invoice=self.invoice_2)
        self.assertEqual(first.amount, Decimal("50000"))
        self.assertEqual(first.payment_method, Payment.PaymentMethod.BANK_TRANSFER)
        self.assertEqual(first.status, Payment.Status.SUBMITTED)
        self.assertEqual(first.payment_channel, Payment.PaymentChannel.MANUAL)
        self.assertEqual(second.amount, self.invoice_2.total_amount)  # blank amount = invoice total
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, StudentInvoice.Status.PAYMENT_SUBMITTED)

    def test_xlsx_upload_is_supported(self):
        content = make_xlsx(["invoice_no", "amount", "payment_method"], [["INV-GW-001", "50000", "cash"]])
        response = self.client.post(self.url, {"file": SimpleUploadedFile("p.xlsx", content)})
        self.assertContains(response, "All rows are valid")
        self.confirm()
        self.assertTrue(Payment.objects.filter(student_invoice=self.invoice).exists())

    def test_invalid_rows_are_reported_and_nothing_can_be_imported(self):
        response = self.validate(
            "invoice_no,amount,payment_method\n"
            "INV-GW-001,50000,virtual_account\n"   # gateway method
            "INV-NOPE,1000,cash\n"                 # unknown invoice
            "INV-GW-002,abc,cash\n"                # bad amount
            "INV-GW-002,1000,cash\n"               # duplicate
        )
        errors = [error["error"] for error in response.context["result"]["errors"]]
        self.assertEqual(len(errors), 4)
        self.assertIn("payment_method must be bank_transfer or cash.", errors)
        self.assertIn("invoice_no does not exist.", errors)
        self.assertIn("amount must be a number.", errors)
        self.assertIn("invoice_no appears more than once in the file.", errors)
        self.assertNotContains(response, "Import validated payments")
        self.confirm()
        self.assertFalse(Payment.objects.exists())

    def test_invoice_with_payment_or_locked_by_checkout_is_rejected(self):
        Payment.objects.create(student_invoice=self.invoice, amount=1, payment_method="cash")
        checkout = self.make_payment("PAY-IMP-LOCK", "key-imp-lock")
        self.add_item(checkout, self.invoice_2)
        response = self.validate("invoice_no,amount,payment_method\nINV-GW-001,1,cash\nINV-GW-002,1,cash\n")
        errors = response.context["result"]["errors"]
        self.assertEqual([error["row"] for error in errors], [2, 3])
        self.assertIn("already has a payment", errors[0]["error"])

    def test_confirm_is_all_or_nothing_when_an_invoice_changed(self):
        self.validate("invoice_no,amount,payment_method\nINV-GW-001,1,cash\nINV-GW-002,1,cash\n")
        Payment.objects.create(student_invoice=self.invoice_2, amount=1, payment_method="cash")
        response = self.confirm()
        self.assertContains(response, "Nothing was imported")
        self.assertFalse(Payment.objects.filter(student_invoice=self.invoice).exists())

    def test_confirm_without_validated_file(self):
        response = self.confirm()
        self.assertContains(response, "no longer available")

    def test_unsupported_file_type(self):
        response = self.validate("x", name="payments.txt")
        self.assertContains(response, "Only .csv and .xlsx files are supported.")


class PaymentMenuExportTests(AdminImportExportTestBase):
    def test_payment_export_csv_follows_filters(self):
        Payment.objects.create(student_invoice=self.invoice, amount=Decimal("50000"), payment_method="cash")
        Payment.objects.create(
            student_invoice=self.invoice_2, amount=Decimal("75000"), payment_method="cash",
            status=Payment.Status.REJECTED,
        )
        response = self.client.get(reverse("admin_web:payment_export"), {"status": "submitted"})
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn('filename="payments.csv"', response["Content-Disposition"])
        rows = read_csv(response)
        self.assertEqual(rows[0][:3], ["id", "invoice_no", "student_name"])
        self.assertEqual([row[1] for row in rows[1:]], ["INV-GW-001"])

    def test_payment_export_xlsx(self):
        Payment.objects.create(student_invoice=self.invoice, amount=Decimal("50000"), payment_method="cash")
        response = self.client.get(reverse("admin_web:payment_export"), {"format": "xlsx"})
        self.assertIn('filename="payments.xlsx"', response["Content-Disposition"])
        with ZipFile(io.BytesIO(response.content)) as book:
            self.assertIn('name="Payments"', book.read("xl/workbook.xml").decode())
            self.assertIn("INV-GW-001", book.read("xl/worksheets/sheet1.xml").decode())

    def test_invoice_export(self):
        response = self.client.get(reverse("admin_web:student_invoice_export"), {"q": "INV-GW-002"})
        rows = read_csv(response)
        self.assertEqual([row[1] for row in rows[1:]], ["INV-GW-002"])
        self.assertEqual(rows[1][2], "Budi Santoso")

    def test_gateway_payment_export(self):
        self.make_payment("PAY-EXP-1", "key-exp-1", status=GatewayPayment.Status.PAID)
        rows = read_csv(self.client.get(reverse("admin_web:gateway_payment_export")))
        self.assertEqual(rows[0][1], "payment_no")
        self.assertEqual([row[1] for row in rows[1:]], ["PAY-EXP-1"])

    def test_wallet_withdrawal_and_settlement_exports(self):
        for url in (
            reverse("admin_web:wallet_export"),
            reverse("admin_web:wallet_ledger_export", args=[self.branch.pk]),
            reverse("admin_web:withdrawal_export"),
        ):
            with self.subTest(url=url):
                response = self.client.get(url, {"format": "xlsx"})
                self.assertEqual(response.status_code, 200)
                ZipFile(io.BytesIO(response.content)).testzip()
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_settlement_export_follows_result_filter(self):
        from apps.payment_gateway.models import SettlementFile, SettlementLine

        settlement_file = SettlementFile.objects.create(provider="dana", file_name="s.csv", sha256="a" * 64)
        for line_no, result in ((1, SettlementLine.Result.SETTLED), (2, SettlementLine.Result.UNMATCHED)):
            SettlementLine.objects.create(
                settlement_file=settlement_file, line_no=line_no, line_type="payment",
                provider_trx_id=f"TRX-{line_no}", amount=Decimal("1000"), result=result,
            )
        url = reverse("admin_web:settlement_export", args=[settlement_file.pk])
        rows = read_csv(self.client.get(url, {"result": "unmatched"}))
        self.assertEqual([row[4] for row in rows[1:]], ["TRX-2"])
        self.assertContains(self.client.get(reverse("admin_web:settlement_detail", args=[settlement_file.pk])), url)

    def test_list_pages_show_export_buttons(self):
        for name in ("payment_list", "student_invoice_list", "gateway_payment_list", "withdrawal_list", "wallet_list"):
            with self.subTest(name=name):
                self.assertContains(self.client.get(reverse(f"admin_web:{name}")), "Export CSV")
        self.assertContains(self.client.get(reverse("admin_web:payment_list")), reverse("admin_web:payment_import"))

    def test_platform_exports_need_superuser(self):
        self.client.force_login(self.staff_user)
        for name in ("gateway_payment_export", "withdrawal_export", "wallet_export"):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(f"admin_web:{name}")).status_code, 403)
