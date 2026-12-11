"""
Translate between provider-neutral dataclasses and DOKU payloads.

This is the only place that knows DOKU field names, response codes and
status values.
"""

import datetime
import json
import math
import re
from decimal import Decimal, InvalidOperation

from payment_aggregator.base import (
    AccountInquiryResult,
    BillingResult,
    BillingStatus,
    ProviderBalance,
    SettlementStatus,
    TransferResult,
    TransferStatus,
)
from payment_aggregator.exceptions import (
    BillingNotFound,
    InvalidAmount,
    InvalidDestinationAccount,
    ProviderAccessDenied,
    ProviderRejected,
    ProviderUnavailable,
    TransferNotFound,
)
from payment_aggregator.providers.doku import constants as c

# --- helpers --------------------------------------------------------------


def whole_rupiah(amount):
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        raise InvalidAmount("Amount is not a number")
    if value != value.to_integral_value():
        raise InvalidAmount("Amount must be whole rupiah")
    return int(value)


def decimal_or_none(value):
    if isinstance(value, dict):
        value = value.get("value")
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def parse_utc(value):
    """DOKU ISO 8601 timestamps ("2021-01-27T03:24:23Z") -> aware datetime."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _digits(value):
    return re.sub(r"\D", "", value or "")


def split_name(full_name):
    """("Budi", "Santoso") from "Budi Santoso"; a single word is used twice
    (DOKU requires both parts)."""
    parts = (full_name or "").split()
    if not parts:
        return "", ""
    first = parts[0][: c.ACCOUNT_NAME_MAX]
    last = " ".join(parts[1:])[: c.ACCOUNT_NAME_MAX] or first
    return first, last


# --- pay-in: Checkout -----------------------------------------------------


def payment_due_minutes(expires_at, now):
    if expires_at.tzinfo is None:
        raise ValueError("expires_at must be timezone-aware")
    minutes = math.ceil((expires_at - now).total_seconds() / 60)
    return max(c.PAYMENT_DUE_MINUTES_MIN, min(minutes, c.PAYMENT_DUE_MINUTES_MAX))


def checkout_payload(request, config, now):
    if request.channel_code not in c.CHANNELS:
        raise ProviderRejected("Unknown DOKU channel {}".format(request.channel_code))
    if len(request.reference_no) > c.INVOICE_NUMBER_MAX:
        raise ProviderRejected("DOKU invoice_number is limited to {} characters".format(c.INVOICE_NUMBER_MAX))
    order = {
        "amount": whole_rupiah(request.amount),
        "invoice_number": request.reference_no,
        "currency": c.CURRENCY,
        # True: the result page sends the payer back to callback_url.
        "auto_redirect": bool(config.return_url),
    }
    if config.return_url:
        order["callback_url"] = config.return_url
        order["callback_url_result"] = config.return_url
    customer = {}
    # Checkout allows letters only in customer.name.
    name = re.sub(r"[^A-Za-z ]+", " ", request.payer_name or "")
    name = " ".join(name.split())[: c.CUSTOMER_NAME_MAX]
    if name:
        customer["name"] = name
    phone = _digits(request.payer_phone)[: c.CUSTOMER_PHONE_MAX]
    if phone:
        customer["phone"] = phone
    if request.payer_email:
        customer["email"] = request.payer_email
    payload = {
        "order": order,
        "payment": {
            "payment_due_date": payment_due_minutes(request.expires_at, now),
            "payment_method_types": [request.channel_code],
        },
        "additional_info": {"override_notification_url": config.notify_url},
    }
    if customer:
        payload["customer"] = customer
    return payload


def _error_messages(body):
    if not isinstance(body, dict):
        return ""
    messages = body.get("error_messages") or body.get("message") or []
    if isinstance(messages, str):
        return messages
    return "; ".join(str(m) for m in messages)


def checkout_result(status, body, reference_no):
    payment = ((body or {}).get("response") or {}).get("payment") or {}
    if status != 200 or not payment.get("url"):
        raise ProviderRejected(
            "DOKU rejected the order (HTTP {})".format(status), provider_message=_error_messages(body), raw=body
        )
    return BillingResult(
        reference_no=reference_no,
        # The Check Status API is keyed by invoice_number.
        provider_trx_id=reference_no,
        status=BillingStatus.PENDING,
        payment_link=str(payment["url"]),
        raw=body,
    )


def transaction_result(body):
    """Check Status response or HTTP notification -> BillingResult."""
    transaction = body.get("transaction") or {}
    order = body.get("order") or {}
    paid = str(transaction.get("status") or "").upper() == c.TRANSACTION_SUCCESS
    va = body.get("virtual_account_info") or {}
    reference_no = str(order.get("invoice_number") or "")
    return BillingResult(
        reference_no=reference_no,
        provider_trx_id=reference_no,
        status=BillingStatus.PAID if paid else BillingStatus.PENDING,
        # Settlement is reported in DOKU's settlement report, not here.
        settlement_status=SettlementStatus.NOT_SETTLED,
        channel_code=str((body.get("channel") or {}).get("id") or ""),
        amount=decimal_or_none(order.get("amount")),
        payment_code=str(va.get("virtual_account_number") or ""),
        paid_at=parse_utc(transaction.get("date")) if paid else None,
        raw=body,
    )


def status_result(status, body):
    if status == 404:
        raise BillingNotFound("DOKU order not found", provider_message=_error_messages(body), raw=body)
    if status != 200 or not isinstance(body, dict):
        raise ProviderUnavailable("DOKU status check failed (HTTP {})".format(status), raw=body)
    return transaction_result(body)


# --- payout: KIRIMDOKU API v2 ---------------------------------------------


def doku_bank(bank_code):
    """(BI bank id, SWIFT code, KIRIMDOKU bank name)."""
    bank = c.PAYOUT_BANKS.get(bank_code)
    if bank is None:
        raise InvalidDestinationAccount("Bank {} is not supported by KIRIMDOKU".format(bank_code))
    return bank


def _api_status(body):
    return str(body.get("status"))


def _api_message(body):
    return str(body.get("message") or "")


def _is_access_denied(body):
    status = _api_status(body)
    if status == str(c.API_UNAUTHORIZED):
        return True
    message = _api_message(body).lower()
    return status == str(c.API_BLOCKED) and ("block" in message or "denied" in message or "unauthori" in message)


def _find(data, key):
    """The first value of ``key`` in nested dicts (KIRIMDOKU nests some
    blocks differently between samples, e.g. transaction.fund)."""
    if isinstance(data, dict):
        if key in data:
            return data[key]
        for value in data.values():
            found = _find(value, key)
            if found is not None:
                return found
    return None


def _fund_fee(data):
    fees = (_find(data, "fund") or {}).get("fees") or {}
    return decimal_or_none(fees.get("total"))


def _fund_destination_amount(data):
    destination = (_find(data, "fund") or {}).get("destination") or {}
    return decimal_or_none(destination.get("amount"))


_TRX_STATUS = dict(
    [(code, TransferStatus.PROCESSING) for code in c.TRX_PROCESSING]
    + [(code, TransferStatus.FAILED) for code in c.TRX_FAILURES]
    + [(c.TRX_SUCCESS, TransferStatus.SUCCESS)]
)


def _transfer_status(raw_status):
    """(TransferStatus, needs_review). An unknown value stays processing and
    is flagged."""
    if raw_status in _TRX_STATUS:
        return _TRX_STATUS[raw_status], False
    return TransferStatus.PROCESSING, True


def _beneficiary_account(request, config, bank, name):
    bank_id, swift, bank_name = bank
    return {
        "bank": {"code": swift, "countryCode": c.COUNTRY_CODE, "id": bank_id, "name": bank_name},
        "city": config.beneficiary_city,
        "name": name[: c.ACCOUNT_NAME_MAX],
        "number": request.account_number,
    }


def _route(amount):
    return {
        "beneficiaryCountry": {"code": c.COUNTRY_CODE},
        "beneficiaryCurrency": {"code": c.CURRENCY},
        "channel": {"code": c.CHANNEL_BANK_TRANSFER},
        "senderAmount": whole_rupiah(amount),
        "senderCountry": {"code": c.COUNTRY_CODE},
        "senderCurrency": {"code": c.CURRENCY},
    }


def inquiry_payload(request, config, bank, amount):
    payload = _route(amount)
    payload["senderNote"] = request.reference_no[: c.NOTE_MAX]
    payload["beneficiaryAccount"] = _beneficiary_account(request, config, bank, request.account_name)
    return payload


def raise_for_inquiry(body):
    """Inquiry comes before any money moves: every failure means nothing
    was sent."""
    if _api_status(body) == str(c.API_OK) and (body.get("inquiry") or {}).get("idToken"):
        return
    status, message = _api_status(body), _api_message(body)
    if _is_access_denied(body):
        raise ProviderAccessDenied("KIRIMDOKU denied the inquiry ({})".format(status), provider_message=message, raw=body)
    if "decline" in message.lower() or status == str(c.API_NOT_FOUND):
        raise InvalidDestinationAccount(
            "KIRIMDOKU: beneficiary account invalid ({})".format(status), provider_message=message, raw=body
        )
    raise ProviderRejected(
        "KIRIMDOKU inquiry failed ({}); nothing was sent".format(status), provider_message=message, raw=body
    )


def inquiry_token(inquiry):
    return str(inquiry["inquiry"]["idToken"])


def _additional_param(channel):
    """channel.additionalParam: a JSON string (or object); {} if unreadable."""
    value = (channel or {}).get("additionalParam")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def inquiry_holder_name(body):
    """The holder name the bank returned to the inquiry, or "".

    Staging answers {"inquiry": {..., "channel": {"additionalParam":
    "{\"accountName\": \"...\"}"}}}; the doc's sample has a top-level
    beneficiaryAccount.name. Both are read."""
    inquiry = body.get("inquiry") or {}
    for block in (inquiry, body):
        name = _additional_param(block.get("channel")).get("accountName")
        if name:
            return str(name).strip()
        name = (block.get("beneficiaryAccount") or {}).get("name")
        if name:
            return str(name).strip()
    return ""


def inquiry_account_name(inquiry, request):
    """The holder name the bank returned, else the one entered."""
    return inquiry_holder_name(inquiry) or request.account_name


def account_inquiry_result(body, request):
    """Only the name KIRIMDOKU returns is reported, never the one we sent."""
    account = body.get("beneficiaryAccount") or (body.get("inquiry") or {}).get("beneficiaryAccount") or {}
    return AccountInquiryResult(
        bank_code=request.bank_code,
        account_number=str(account.get("number") or request.account_number),
        account_name=inquiry_holder_name(body),
        raw=body,
    )


def remit_payload(request, config, bank, amount, inquiry):
    account_name = inquiry_account_name(inquiry, request)
    first, last = split_name(account_name)
    sender = {
        "country": {"code": c.COUNTRY_CODE},
        "firstName": config.sender_first_name,
        "lastName": config.sender_last_name or config.sender_first_name,
        "phoneNumber": _digits(config.sender_phone),
        "birthDate": config.sender_birth_date,
        "personalIdType": config.sender_id_type,
        "personalId": config.sender_id_number,
        "personalIdCountry": {"code": c.COUNTRY_CODE},
    }
    if config.sender_address:
        sender["address"] = config.sender_address
    payload = _route(amount)
    payload.update(
        {
            "inquiry": {"idToken": inquiry_token(inquiry)},
            "beneficiaryCity": config.beneficiary_city,
            "senderNote": request.reference_no[: c.NOTE_MAX],
            # Our reference, echoed by Transaction Info.
            "sendTrxId": request.reference_no,
            "sender": sender,
            "beneficiary": {
                "country": {"code": c.COUNTRY_CODE},
                "firstName": first,
                "lastName": last,
                "phoneNumber": _digits(request.phone) or _digits(config.sender_phone),
            },
            "beneficiaryAccount": _beneficiary_account(request, config, bank, account_name),
        }
    )
    return payload


def raise_for_remit(body):
    """A non-zero status means KIRIMDOKU refused the request (nothing sent),
    except -1 (internal error): its outcome is unknown."""
    status = _api_status(body)
    if status == str(c.API_OK):
        return
    message = _api_message(body)
    if status == str(c.API_ERROR):
        raise ProviderUnavailable("KIRIMDOKU remit outcome unknown ({})".format(status), provider_message=message, raw=body)
    if _is_access_denied(body):
        raise ProviderAccessDenied("KIRIMDOKU denied the remit ({})".format(status), provider_message=message, raw=body)
    raise ProviderRejected("KIRIMDOKU rejected the remit ({})".format(status), provider_message=message, raw=body)


def remit_result(body, inquiry, request, amount_sent):
    """Remit "accepted" (status 0) is not success: the bank's answer is in
    remit.transactionStatus (50 paid, 35 declined...). A repeated idToken
    answers with the transactionId only ("Inquiry Process has been
    processed"): that stays processing until Transaction Info settles it."""
    remit = body.get("remit") or {}
    transaction_id = str(remit.get("transactionId") or "")
    if not transaction_id:
        raise ProviderUnavailable("KIRIMDOKU accepted the remit without a transactionId", raw=body)
    payment = remit.get("paymentData") or {}
    raw_status = str(remit.get("transactionStatus") or "")
    if raw_status:
        status, needs_review = _transfer_status(raw_status)
    else:
        status, needs_review = TransferStatus.PROCESSING, False
    fee = _fund_fee(inquiry)
    return TransferResult(
        reference_no=request.reference_no,
        provider_transfer_id=transaction_id,
        status=status,
        provider_status_code=raw_status,
        provider_message=str(payment.get("responseMsg") or body.get("warning") or _api_message(body)),
        needs_review=needs_review,
        amount_requested=Decimal(str(request.amount)),
        # A zero / missing fee is not reported (staging quotes 0).
        fee=fee if fee else None,
        amount_received=_fund_destination_amount(inquiry) or Decimal(amount_sent),
        raw={"inquiry": inquiry, "remit": body},
    )


def info_payload(provider_transfer_id):
    """Transaction Info takes the transactionId (DK...) or the inquiry
    idToken (I...)."""
    if not provider_transfer_id:
        raise TransferNotFound("No KIRIMDOKU transaction id")
    return {"transactionId": str(provider_transfer_id)}


def transaction_info_result(body, provider_transfer_id):
    status = _api_status(body)
    message = _api_message(body)
    if status == str(c.API_NOT_FOUND):
        raise TransferNotFound("KIRIMDOKU transaction not found", provider_message=message, raw=body)
    if _is_access_denied(body):
        raise ProviderAccessDenied("KIRIMDOKU denied the status check ({})".format(status), provider_message=message, raw=body)
    transaction = body.get("transaction")
    if status != str(c.API_OK) or not isinstance(transaction, dict):
        raise ProviderUnavailable("KIRIMDOKU status check failed ({})".format(status), provider_message=message, raw=body)
    raw_status = str(transaction.get("status") if transaction.get("status") is not None else "")
    transfer_status, needs_review = _transfer_status(raw_status)
    log = _find(transaction, "transactionlog") or {}
    fee = _fund_fee(transaction)
    return TransferResult(
        reference_no=str(transaction.get("sendTrxId") or ""),
        provider_transfer_id=provider_transfer_id,
        status=transfer_status,
        provider_status_code=raw_status,
        provider_message=str(log.get("referenceMessage") or log.get("statusMessage") or message),
        needs_review=needs_review,
        fee=fee if fee else None,
        amount_received=_fund_destination_amount(transaction),
        raw=body,
    )


def notify_transfer_result(body):
    """Refund notification (activityCode 200) -> FAILED: the money is back
    in the KIRIMDOKU deposit. A transactionStatus, if KIRIMDOKU sends one,
    is mapped like Transaction Info."""
    transaction_id = str(body.get("transactionId") or "")
    raw_status = str(body.get("transactionStatus") or "")
    if not raw_status and (
        str(body.get("activityCode") or "") == c.NOTIFY_ACTIVITY_REFUND
        or "refund" in str(body.get("message") or "").lower()
    ):
        raw_status = c.TRX_REFUNDED
    status, needs_review = _transfer_status(raw_status)
    return TransferResult(
        reference_no=str(body.get("sendTrxId") or ""),
        provider_transfer_id=transaction_id,
        status=status,
        provider_status_code=raw_status,
        provider_message=str(body.get("message") or ""),
        needs_review=needs_review,
        raw=body,
    )


def raise_for_status(body, what):
    """ping / checkbalance: anything but status 0 is an error."""
    status = _api_status(body)
    if status == str(c.API_OK):
        return
    message = _api_message(body)
    if _is_access_denied(body):
        raise ProviderAccessDenied("KIRIMDOKU denied the {} ({})".format(what, status), provider_message=message, raw=body)
    raise ProviderUnavailable("KIRIMDOKU {} failed ({})".format(what, status), provider_message=message, raw=body)


def balance_result(body):
    raise_for_status(body, "balance check")
    balance = body.get("balance") or {}
    available = decimal_or_none(balance.get("creditLastBalance"))
    return ProviderBalance(
        available=available if available is not None else Decimal("0"),
        pending=Decimal("0"),
        raw=body,
    )
