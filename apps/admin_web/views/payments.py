from decimal import Decimal, InvalidOperation

from ..views_common import *
from ..import_export import export_response, format_datetime, read_rows
from django.conf import settings
from django.views.decorators.http import require_http_methods
from apps.payments.exceptions import InvoiceLocked
from apps.payments.services import (
    ensure_invoice_open_for_manual_payment,
    is_gateway_payment,
    lock_invoice_for_manual_payment,
)
from apps.uploads.services.media import MediaService

GATEWAY_READONLY_MESSAGE = "Payment gateway records cannot be edited, deleted or reviewed."


def _gateway_payment_redirect(request, payment):
    """Redirect with an error when ``payment`` came from the payment gateway."""
    if is_gateway_payment(payment):
        messages.error(request, GATEWAY_READONLY_MESSAGE)
        return redirect("admin_web:payment_detail", pk=payment.pk)
    return None

def _filtered_payments(request):
    """Payments matching the list filters; shared by the list page and export."""
    payments = Payment.objects.select_related(
        "student_invoice__class_student__student",
        "student_invoice__class_student__class_obj__branch__school",
        "verified_by__user",
        "gateway_payment",
    )
    status_filter = request.GET.get("status", "")
    school_id = request.GET.get("school", "")
    branch_id = request.GET.get("branch", "")
    class_id = request.GET.get("class_obj", "")
    search = request.GET.get("q", "").strip()
    if status_filter in Payment.Status.values:
        payments = payments.filter(status=status_filter)
    if school_id:
        payments = payments.filter(student_invoice__class_student__class_obj__branch__school_id=school_id)
    if branch_id:
        payments = payments.filter(student_invoice__class_student__class_obj__branch_id=branch_id)
    if class_id:
        payments = payments.filter(student_invoice__class_student__class_obj_id=class_id)
    if search:
        payments = payments.filter(
            Q(student_invoice__invoice_no__icontains=search)
            | Q(student_invoice__class_student__student__first_name__icontains=search)
            | Q(student_invoice__class_student__student__last_name__icontains=search)
        )
    return payments, status_filter, search, school_id, branch_id, class_id


@login_required(login_url="admin_web:login")
def payment_list(request):
    payments, status_filter, search, school_id, branch_id, class_id = _filtered_payments(request)
    page_obj = paginate_admin(payments, request)
    return render(
        request,
        "admin_web/payments/list.html",
        {
            "page_obj": page_obj,
            "status_filter": status_filter,
            "search": search,
            "statuses": Payment.Status.choices,
            "school_id": school_id, "branch_id": branch_id, "class_id": class_id,
            "schools": School.objects.order_by("name"),
            "branches": Branch.objects.select_related("school").order_by("school__name", "name"),
            "classes": Class.objects.select_related("branch__school").order_by("branch__school__name", "branch__name", "name"),
        },
    )


@login_required(login_url="admin_web:login")
def payment_form(request, pk=None):
    payment = get_object_or_404(Payment, pk=pk) if pk else None
    if payment and (blocked := _gateway_payment_redirect(request, payment)):
        return blocked
    if payment and payment.status != Payment.Status.SUBMITTED:
        messages.error(request, "Only submitted, unverified payments can be edited.")
        return redirect("admin_web:payment_detail", pk=payment.pk)
    form = PaymentForm(request.POST or None, instance=payment)
    proof_formset = PaymentProofFormSet(
        request.POST or None,
        request.FILES or None,
        # form.instance, not payment: proofs on a new payment need its invoice
        # (and so its class folder) once the payment form is validated.
        instance=form.instance,
        prefix="proofs",
    )
    if request.method == "POST" and form.is_valid() and proof_formset.is_valid():
        try:
            with transaction.atomic():
                # Re-check under the invoice row lock (the form check can race
                # a gateway checkout).
                lock_invoice_for_manual_payment(form.cleaned_data["student_invoice"])
                payment = form.save()
                proof_formset.instance = payment
                proof_formset.save()
                invoice = payment.student_invoice
                if invoice.status == StudentInvoice.Status.UNPAID:
                    invoice.status = StudentInvoice.Status.PAYMENT_SUBMITTED
                    invoice.save(update_fields=["status", "updated_at"])
        except InvoiceLocked as error:
            form.add_error("student_invoice", error.message)
        else:
            messages.success(request, "Payment saved.")
            return redirect("admin_web:payment_detail", pk=payment.pk)
    return render(
        request,
        "admin_web/payments/form.html",
        {"form": form, "proof_formset": proof_formset, "payment": payment},
    )


@login_required(login_url="admin_web:login")
def payment_delete(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("student_invoice"), pk=pk)
    if request.method != "POST":
        return redirect("admin_web:payment_detail", pk=pk)
    if blocked := _gateway_payment_redirect(request, payment):
        return blocked
    if payment.status != Payment.Status.SUBMITTED:
        messages.error(request, "Reviewed payments are retained for audit and cannot be deleted.")
        return redirect("admin_web:payment_detail", pk=pk)
    with transaction.atomic():
        invoice = StudentInvoice.objects.select_for_update().get(pk=payment.student_invoice_id)
        payment.delete()
        if invoice.status == StudentInvoice.Status.PAYMENT_SUBMITTED:
            invoice.status = StudentInvoice.Status.UNPAID
            invoice.save(update_fields=["status", "updated_at"])
    messages.success(request, "Unverified payment and its proofs were deleted.")
    return redirect("admin_web:payment_list")


@login_required(login_url="admin_web:login")
def payment_detail(request, pk):
    payment = get_object_or_404(
        Payment.objects.select_related(
            "student_invoice__class_student__student",
            "student_invoice__class_student__class_obj__branch",
            "student_invoice__fee_type",
            "verified_by__user",
            "gateway_payment",
        ).prefetch_related("proofs"),
        pk=pk,
    )
    if getattr(settings, "STORAGE_TYPE", "local") != "local":
        for proof in payment.proofs.all():
            metadata = proof.image_data or {}
            file_key = metadata.get("object_key") or metadata.get("id")
            proof.image_url = (
                MediaService.generate_download_url(file_key, expires_in=3600)
                if file_key else None
            )
    return render(
        request,
        "admin_web/payments/detail.html",
        {
            "payment": payment,
            "can_review": hasattr(request.user, "staff"),
            "is_gateway_payment": is_gateway_payment(payment),
        },
    )


@login_required(login_url="admin_web:login")
def payment_review(request, pk, action):
    payment = get_object_or_404(Payment.objects.select_related("student_invoice"), pk=pk)
    if blocked := _gateway_payment_redirect(request, payment):
        return blocked
    staff = getattr(request.user, "staff", None)
    if not staff:
        messages.error(request, "A staff profile is required to review payments.")
        return redirect("admin_web:payment_detail", pk=pk)
    if request.method != "POST" or payment.status != Payment.Status.SUBMITTED:
        messages.error(request, "Only submitted payments can be reviewed.")
        return redirect("admin_web:payment_detail", pk=pk)

    if action == "reject":
        form = PaymentRejectionForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Enter a reason before rejecting this payment.")
            return redirect("admin_web:payment_detail", pk=pk)
    elif action != "approve":
        return HttpResponseForbidden()

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=pk)
        invoice = StudentInvoice.objects.select_for_update().get(
            pk=payment.student_invoice_id
        )
        if payment.status != Payment.Status.SUBMITTED:
            messages.error(request, "This payment has already been reviewed.")
            return redirect("admin_web:payment_detail", pk=pk)
        payment.verified_by = staff
        payment.verified_at = timezone.now()
        if action == "approve":
            payment.status = Payment.Status.COMPLETED
            payment.paid_at = payment.verified_at
            invoice.status = StudentInvoice.Status.PAID
            invoice.amount_paid = payment.amount
            messages.success(request, "Payment approved and invoice marked paid.")
        else:
            payment.status = Payment.Status.REJECTED
            payment.rejection_reason = form.cleaned_data["rejection_reason"]
            invoice.status = StudentInvoice.Status.UNPAID
            messages.success(request, "Payment rejected.")
        payment.save(
            update_fields=[
                "status", "verified_by", "verified_at", "paid_at",
                "rejection_reason", "updated_at",
            ]
        )
        invoice.save(update_fields=["status", "amount_paid", "updated_at"])
    return redirect("admin_web:payment_detail", pk=pk)


def _filtered_invoices(request):
    """Invoices matching the list filters; shared by the list page and export."""
    invoices = StudentInvoice.objects.select_related(
        "class_student__student", "class_student__class_obj__branch__school",
        "class_student__class_obj__academic_year", "fee_type",
    ).order_by("-invoice_date", "-pk")
    search = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    school_id = request.GET.get("school", "")
    branch_id = request.GET.get("branch", "")
    class_id = request.GET.get("class_obj", "")
    if search:
        invoices = invoices.filter(
            Q(invoice_no__icontains=search)
            | Q(class_student__student__first_name__icontains=search)
            | Q(class_student__student__last_name__icontains=search)
            | Q(fee_type__name__icontains=search)
        )
    if status in StudentInvoice.Status.values:
        invoices = invoices.filter(status=status)
    if school_id:
        invoices = invoices.filter(class_student__class_obj__branch__school_id=school_id)
    if branch_id:
        invoices = invoices.filter(class_student__class_obj__branch_id=branch_id)
    if class_id:
        invoices = invoices.filter(class_student__class_obj_id=class_id)
    return invoices, search, status, school_id, branch_id, class_id


@login_required(login_url="admin_web:login")
def student_invoice_list(request):
    invoices, search, status, school_id, branch_id, class_id = _filtered_invoices(request)
    page_obj = paginate_admin(invoices, request)
    return render(request, "admin_web/student_invoices/list.html", {
        "page_obj": page_obj, "search": search, "status": status,
        "school_id": school_id, "branch_id": branch_id, "class_id": class_id,
        "schools": School.objects.order_by("name"),
        "branches": Branch.objects.select_related("school").order_by("school__name", "name"),
        "classes": Class.objects.select_related("branch__school").order_by("branch__school__name", "branch__name", "name"),
        "statuses": StudentInvoice.Status.choices,
    })


@login_required(login_url="admin_web:login")
def student_invoice_detail(request, pk):
    invoice = get_object_or_404(
        StudentInvoice.objects.select_related(
            "class_student__student", "class_student__class_obj__branch__school",
            "class_student__class_obj__academic_year", "fee_type",
        ).prefetch_related("payment__proofs"), pk=pk,
    )
    return render(request, "admin_web/student_invoices/detail.html", {"invoice": invoice})


# ---------------------------------------------------------------------------
# Import / export
# ---------------------------------------------------------------------------

PAYMENT_IMPORT_COLUMNS = ["invoice_no", "amount", "payment_method"]
PAYMENT_IMPORT_SESSION_KEY = "payment_import_valid"

PAYMENT_EXPORT_HEADERS = [
    "id", "invoice_no", "student_name", "school_name", "branch_name", "class_name",
    "amount", "payment_method", "payment_channel", "status", "gateway_payment_no",
    "submitted_at", "paid_at", "verified_at", "verified_by", "rejection_reason",
]

INVOICE_EXPORT_HEADERS = [
    "id", "invoice_no", "student_name", "school_name", "branch_name", "class_name",
    "academic_year", "fee_type", "invoice_date", "due_date", "subtotal", "total_discount",
    "tax_amount", "total_amount", "amount_paid", "currency", "status",
]


def _student_name(student):
    return " ".join(part for part in (student.first_name, student.middle_name, student.last_name) if part)


def _validate_payment_rows(rows):
    """Check rows for manual payments; returns (valid, errors).

    Same rules as the Add Payment form: an unpaid invoice with no payment
    record, not locked by an online checkout, and a manual method."""
    errors, valid, seen = [], [], set()
    methods = set(Payment.MANUAL_PAYMENT_METHODS)
    invoice_nos = {str(row.get("invoice_no", "")).strip() for row in rows}
    invoices = {
        invoice.invoice_no: invoice
        for invoice in StudentInvoice.objects.filter(invoice_no__in=invoice_nos)
    }
    has_payment = set(
        Payment.objects.filter(student_invoice__invoice_no__in=invoice_nos).values_list("student_invoice_id", flat=True)
    )
    for number, row in enumerate(rows, start=2):
        try:
            invoice_no = str(row.get("invoice_no", "")).strip()
            if not invoice_no:
                raise ValueError("invoice_no is required.")
            if invoice_no in seen:
                raise ValueError("invoice_no appears more than once in the file.")
            seen.add(invoice_no)
            invoice = invoices.get(invoice_no)
            if invoice is None:
                raise ValueError("invoice_no does not exist.")
            if invoice.pk in has_payment:
                raise ValueError("This invoice already has a payment record.")
            if invoice.status != StudentInvoice.Status.UNPAID:
                raise ValueError(f"Invoice is {invoice.get_status_display().lower()}, not unpaid.")
            try:
                ensure_invoice_open_for_manual_payment(invoice)
            except InvoiceLocked as error:
                raise ValueError(error.message)
            method = str(row.get("payment_method", "")).strip().lower()
            if method not in methods:
                raise ValueError("payment_method must be bank_transfer or cash.")
            raw_amount = str(row.get("amount", "")).strip().replace(",", "")
            try:
                amount = Decimal(raw_amount) if raw_amount else invoice.total_amount
            except InvalidOperation:
                raise ValueError("amount must be a number.")
            if not amount.is_finite() or amount <= 0:
                raise ValueError("amount must be greater than zero.")
            valid.append({"invoice_no": invoice_no, "invoice_id": invoice.pk, "amount": str(amount), "payment_method": method})
        except ValueError as exc:
            errors.append({"row": number, "error": str(exc)})
    return valid, errors


def _create_imported_payments(valid):
    """Create the payments all or nothing; re-checks each invoice under its row lock."""
    with transaction.atomic():
        for row in valid:
            try:
                lock_invoice_for_manual_payment(row["invoice_id"])
            except InvoiceLocked as error:
                raise ValueError("{}: {}".format(row["invoice_no"], error.message))
            invoice = StudentInvoice.objects.get(pk=row["invoice_id"])
            if invoice.status != StudentInvoice.Status.UNPAID or Payment.objects.filter(student_invoice=invoice).exists():
                raise ValueError("{}: the invoice changed since validation.".format(row["invoice_no"]))
            Payment.objects.create(
                student_invoice=invoice,
                amount=Decimal(row["amount"]),
                payment_method=row["payment_method"],
                status=Payment.Status.SUBMITTED,
                payment_channel=Payment.PaymentChannel.MANUAL,
            )
            invoice.status = StudentInvoice.Status.PAYMENT_SUBMITTED
            invoice.save(update_fields=["status", "updated_at"])


@login_required(login_url="admin_web:login")
@require_http_methods(["GET", "POST"])
def payment_import(request):
    """Upload manual payments (validate, then confirm). Imported payments are
    submitted and still go through the normal approve/reject review."""
    result = None
    if request.method == "POST":
        try:
            if request.POST.get("confirm") == "1":
                valid = request.session.pop(PAYMENT_IMPORT_SESSION_KEY, [])
                if not valid:
                    raise ValueError("The validated import is no longer available. Upload the file again.")
                try:
                    _create_imported_payments(valid)
                except ValueError as exc:
                    raise ValueError("Nothing was imported. {}".format(exc))
                messages.success(request, "Imported {} payments. They are waiting for review.".format(len(valid)))
                return redirect("admin_web:payment_list")
            rows = read_rows(request.FILES["file"])
            valid, errors = _validate_payment_rows(rows)
            if errors:
                request.session.pop(PAYMENT_IMPORT_SESSION_KEY, None)
            else:
                request.session[PAYMENT_IMPORT_SESSION_KEY] = valid
            result = {"total": len(rows), "valid": valid, "errors": errors}
        except (KeyError, ValueError, TypeError) as exc:
            result = {"total": 0, "valid": [], "errors": [{"row": "-", "error": str(exc)}]}
    return render(request, "admin_web/import.html", {
        "title": "Import Payments",
        "description": "Upload manual (bank transfer or cash) payments for unpaid invoices. Imported payments "
                       "are submitted and still need approval. A blank amount uses the invoice total.",
        "columns": PAYMENT_IMPORT_COLUMNS,
        "template_csv": "invoice_no,amount,payment_method%0AINV-0001,150000,bank_transfer",
        "confirm_label": "Import validated payments",
        "back_url": reverse("admin_web:payment_list"),
        "result": result,
    })


@login_required(login_url="admin_web:login")
def payment_export(request):
    payments = _filtered_payments(request)[0].order_by("-submitted_at", "-pk")
    data = []
    for payment in payments:
        invoice = payment.student_invoice
        class_obj = invoice.class_student.class_obj
        data.append([
            payment.pk, invoice.invoice_no, _student_name(invoice.class_student.student),
            class_obj.branch.school.name, class_obj.branch.name, class_obj.name,
            payment.amount, payment.payment_method, payment.payment_channel, payment.status,
            payment.gateway_payment.payment_no if payment.gateway_payment else "",
            format_datetime(payment.submitted_at), format_datetime(payment.paid_at),
            format_datetime(payment.verified_at),
            payment.verified_by.user.email if payment.verified_by else "",
            payment.rejection_reason or "",
        ])
    return export_response(request, "payments", PAYMENT_EXPORT_HEADERS, data)


@login_required(login_url="admin_web:login")
def student_invoice_export(request):
    invoices = _filtered_invoices(request)[0]
    data = []
    for invoice in invoices:
        class_obj = invoice.class_student.class_obj
        data.append([
            invoice.pk, invoice.invoice_no, _student_name(invoice.class_student.student),
            class_obj.branch.school.name, class_obj.branch.name, class_obj.name,
            class_obj.academic_year.name if class_obj.academic_year else "", invoice.fee_type.name,
            invoice.invoice_date, invoice.due_date, invoice.subtotal, invoice.total_discount,
            invoice.tax_amount, invoice.total_amount, invoice.amount_paid, invoice.currency, invoice.status,
        ])
    return export_response(request, "student_invoices", INVOICE_EXPORT_HEADERS, data, "Student Invoices")

