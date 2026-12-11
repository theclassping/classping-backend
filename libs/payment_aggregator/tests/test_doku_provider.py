import base64
import datetime
import hashlib
import hmac
import json
import unittest
from decimal import Decimal

import requests
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from payment_aggregator.base import BillingRequest, BillingStatus, TransferRequest, TransferStatus
from payment_aggregator.exceptions import (
    BillingNotFound,
    InvalidCallback,
    InvalidDestinationAccount,
    ProviderAccessDenied,
    ProviderNotConfigured,
    ProviderRejected,
    ProviderUnavailable,
    TransferNotFound,
)
from payment_aggregator.providers.doku import signing
from payment_aggregator.testing import (
    DOKU_AGENT_KEY,
    DOKU_CLIENT_ID,
    DOKU_ENCRYPTION_KEY,
    DOKU_SECRET_KEY,
    FakeResponse,
    doku_notify_headers,
    kirimdoku_notify_headers,
    make_doku_provider,
)

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 15, 3, 0, tzinfo=UTC)

FEES = {"VIRTUAL_ACCOUNT_BCA": Decimal("4995"), "CREDIT_CARD": Decimal("3.108")}
FLAT_FEES = {"CREDIT_CARD": Decimal("2220")}
NOTIFY_PATH = "/api/webhooks/payment/"


def billing_request(channel="VIRTUAL_ACCOUNT_BCA", **overrides):
    values = dict(
        reference_no="PAY-20261115-000001",
        channel_code=channel,
        amount=Decimal("104995"),
        invoice_date=datetime.date(2026, 11, 15),
        expires_at=NOW + datetime.timedelta(hours=24),
        payer_name="Ibu Sari-Dewi",
        payer_phone="+62 812-3456-7890",
        payer_email="sari@example.com",
    )
    values.update(overrides)
    return BillingRequest(**values)


def transfer_request(**overrides):
    values = dict(
        reference_no="WDR-20261115-000001",
        amount=Decimal("100000"),
        bank_code="BCA",
        account_number="1234512345",
        account_name="Budi Santoso",
    )
    values.update(overrides)
    return TransferRequest(**values)


CHECKOUT_OK = {
    "message": ["SUCCESS"],
    "response": {
        "order": {"amount": "104995", "invoice_number": "PAY-20261115-000001"},
        "payment": {
            "payment_method_types": ["VIRTUAL_ACCOUNT_BCA"],
            "payment_due_date": 1440,
            "token_id": "tok123",
            "url": "https://sandbox.doku.com/checkout-link-v2/tok123",
            "expired_date": "20261116100000",
        },
    },
}

PAID_NOTIFICATION = {
    "service": {"id": "VIRTUAL_ACCOUNT"},
    "acquirer": {"id": "BCA"},
    "channel": {"id": "VIRTUAL_ACCOUNT_BCA"},
    "order": {"invoice_number": "PAY-20261115-000001", "amount": 104995},
    "virtual_account_info": {"virtual_account_number": "1900600000000046"},
    "transaction": {"status": "SUCCESS", "date": "2026-11-15T04:10:00Z", "original_request_id": "r-1"},
}

# KIRIMDOKU API v2 responses, shaped like the doc's samples.
INQUIRY_OK = {
    "status": 0,
    "message": "Inquiry succeed",
    "inquiry": {
        "idToken": "I089180149940",
        "fund": {
            "origin": {"amount": 97500, "currency": "IDR"},
            "destination": {"amount": 97500, "currency": "IDR"},
            "fees": {"total": 6500, "currency": "IDR", "components": [{"description": "Admin Fee", "amount": 6500}]},
        },
    },
    "channel": {"code": "07", "name": "Bank Deposit"},
    "beneficiaryAccount": {
        "bank": {"id": "014", "code": "CENAIDJA", "name": "Bank Central Asia BCA"},
        "number": "1234512345",
        "name": "BUDI SANTOSO",
        "city": "Jakarta",
    },
}


# The shape staging really answers: everything under "inquiry", the holder
# name inside channel.additionalParam (a JSON string).
STAGING_INQUIRY_OK = {
    "status": 0,
    "message": "Transfer Inquiry Approve",
    "inquiry": {
        "idToken": "I0223819382636820",
        "senderCountry": {"code": "ID", "name": "Indonesia"},
        "channel": {
            "code": "07",
            "name": "Bank Deposit",
            "additionalParam": json.dumps({"banks": ["2", "8", "14"], "accountName": "Taufik Ismail"}),
        },
        "fund": {
            "origin": {"amount": 100000.0, "currency": "IDR"},
            "fees": {"total": 4500.0, "currency": "IDR",
                     "components": [{"description": "Default Fee", "amount": 4500.0}]},
            "destination": {"amount": 100000.0, "currency": "IDR"},
        },
    },
}

def remit_ok(transaction_status="50", response_code="00", response_msg="Transfer Approve"):
    return {
        "status": 0,
        "message": "Remit accepted",
        "remit": {
            "paymentData": {
                "channelCode": "07",
                "inquiryId": "I089180149940",
                "currency": "IDR",
                "amount": "97500",
                "responseCode": response_code,
                "responseMsg": response_msg,
            },
            "transactionId": "DK0252106",
            "transactionStatus": transaction_status,
        },
    }


REMIT_ALREADY_PROCESSED = {
    "status": 0,
    "message": "Pass",
    "remit": {"transactionId": "DK0252106"},
    "warning": "Inquiry Process has been processed",
}


def transaction_info(status=50, reference_message="Transfer Approve"):
    return {
        "transaction": {
            "id": "DK0252106",
            "inquiryId": "I089180149940",
            "sendTrxId": "WDR-20261115-000001",
            "status": status,
            "channel": {"code": "07", "name": "Bank Deposit"},
            "sender": {
                "firstName": "Classping",
                # The doc's sample nests fund under the sender block.
                "fund": {
                    "destination": {"currency": "IDR", "amount": 97500},
                    "fees": {"total": 6500, "currency": "IDR"},
                },
            },
            "transactionlog": {
                "status": 0,
                "statusMessage": "Processed",
                "referenceStatus": "00",
                "referenceMessage": reference_message,
            },
        },
        "status": 0,
        "message": "Transaction info success",
    }


class SigningTests(unittest.TestCase):
    def test_checkout_signature_matches_documented_algorithm(self):
        body = '{"order":{"invoice_number":"INV-20210124-0001","amount":150000}}'
        expected_components = (
            "Client-Id:MCH-0001-10791114622547\n"
            "Request-Id:cc682442-6c22-493e-8121-b9ef6b3fa728\n"
            "Request-Timestamp:2020-08-11T08:45:42Z\n"
            "Request-Target:/checkout/v1/payment\n"
            "Digest:" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        )
        self.assertEqual(
            signing.checkout_components(
                "MCH-0001-10791114622547", "cc682442-6c22-493e-8121-b9ef6b3fa728",
                "2020-08-11T08:45:42Z", "/checkout/v1/payment", body,
            ),
            expected_components,
        )
        mac = hmac.new(b"secret", expected_components.encode(), hashlib.sha256).digest()
        self.assertEqual(
            signing.checkout_signature(
                "secret", "MCH-0001-10791114622547", "cc682442-6c22-493e-8121-b9ef6b3fa728",
                "2020-08-11T08:45:42Z", "/checkout/v1/payment", body,
            ),
            "HMACSHA256=" + base64.b64encode(mac).decode(),
        )

    def test_get_signature_has_no_digest(self):
        components = signing.checkout_components("c", "r", "t", "/orders/v1/status/INV-1")
        self.assertNotIn("Digest", components)

    def test_kirimdoku_signature_matches_documented_algorithm(self):
        # AES/ECB/PKCS5Padding over agentKey + requestId, base64 encoded.
        cipher = Cipher(algorithms.AES(DOKU_ENCRYPTION_KEY.encode()), modes.ECB()).decryptor()
        signature = signing.kirimdoku_signature(DOKU_AGENT_KEY, "req-1", DOKU_ENCRYPTION_KEY)
        padded = cipher.update(base64.b64decode(signature)) + cipher.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        self.assertEqual(unpadder.update(padded) + unpadder.finalize(), (DOKU_AGENT_KEY + "req-1").encode())

    def test_kirimdoku_signature_verification(self):
        signature = signing.kirimdoku_signature(DOKU_AGENT_KEY, "req-1", DOKU_ENCRYPTION_KEY)
        self.assertTrue(signing.verify_kirimdoku_signature(DOKU_AGENT_KEY, "req-1", DOKU_ENCRYPTION_KEY, signature))
        self.assertFalse(signing.verify_kirimdoku_signature(DOKU_AGENT_KEY, "req-2", DOKU_ENCRYPTION_KEY, signature))
        self.assertFalse(signing.verify_kirimdoku_signature(DOKU_AGENT_KEY, "req-1", "short", signature))
        self.assertFalse(signing.verify_kirimdoku_signature(DOKU_AGENT_KEY, "req-1", DOKU_ENCRYPTION_KEY, ""))

    def test_timestamps(self):
        self.assertEqual(signing.utc_timestamp(NOW), "2026-11-15T03:00:00Z")


class ChannelTests(unittest.TestCase):
    def test_only_channels_with_rates_are_usable(self):
        provider, _ = make_doku_provider(channel_fees=FEES, channel_flat_fees=FLAT_FEES)
        channels = {c.code: c for c in provider.get_channels()}
        self.assertEqual(channels["VIRTUAL_ACCOUNT_BCA"].fee, Decimal("4995"))
        self.assertEqual(channels["CREDIT_CARD"].flat_fee, Decimal("2220"))
        self.assertIsNone(channels["VIRTUAL_ACCOUNT_BNI"].fee)

    def test_unknown_channel_rejected(self):
        with self.assertRaises(ProviderNotConfigured):
            make_doku_provider(channel_fees={"QRIS": Decimal("0.7")})

    def test_banks_use_classping_codes(self):
        provider, _ = make_doku_provider()
        self.assertEqual(provider.get_banks()["BCA"], "BCA")
        self.assertIn("MANDIRI", provider.get_banks())
        # Not in KIRIMDOKU's bank list: not offered.
        self.assertNotIn("BISNIS_INTERNASIONAL", provider.get_banks())

    def test_withdrawal_rules_need_fee(self):
        provider, _ = make_doku_provider()
        with self.assertRaises(ProviderNotConfigured):
            provider.get_withdrawal_rules()
        provider, _ = make_doku_provider(disbursement_fee=Decimal("2500"))
        self.assertEqual(provider.get_withdrawal_rules().fee, Decimal("2500"))


class CreateBillingTests(unittest.TestCase):
    def test_creates_checkout_for_one_channel(self):
        provider, session = make_doku_provider(FakeResponse(200, CHECKOUT_OK), channel_fees=FEES, now=lambda: NOW)
        result = provider.create_billing(billing_request())

        self.assertEqual(result.payment_link, "https://sandbox.doku.com/checkout-link-v2/tok123")
        self.assertEqual(result.provider_trx_id, "PAY-20261115-000001")
        self.assertEqual(result.status, BillingStatus.PENDING)

        call = session.calls[0]
        self.assertEqual(call["url"], "https://api-sandbox.doku.com/checkout/v1/payment")
        body = session.last_json()
        self.assertEqual(body["order"]["amount"], 104995)
        self.assertEqual(body["order"]["invoice_number"], "PAY-20261115-000001")
        self.assertTrue(body["order"]["auto_redirect"])
        self.assertEqual(body["order"]["callback_url"], "https://app.example.com/payment/finish")
        self.assertEqual(body["payment"]["payment_method_types"], ["VIRTUAL_ACCOUNT_BCA"])
        self.assertEqual(body["payment"]["payment_due_date"], 1440)
        self.assertEqual(body["customer"], {"name": "Ibu Sari Dewi", "phone": "6281234567890", "email": "sari@example.com"})
        self.assertEqual(
            body["additional_info"]["override_notification_url"], "https://api.example.com/api/webhooks/payment/"
        )

        headers = call["headers"]
        expected = signing.checkout_signature(
            DOKU_SECRET_KEY, DOKU_CLIENT_ID, headers["Request-Id"], headers["Request-Timestamp"],
            "/checkout/v1/payment", call["data"].decode(),
        )
        self.assertEqual(headers["Signature"], expected)
        self.assertEqual(headers["Client-Id"], DOKU_CLIENT_ID)

    def test_e_wallet_checkout(self):
        provider, session = make_doku_provider(
            FakeResponse(200, CHECKOUT_OK), channel_fees={"EMONEY_OVO": Decimal("3.5298")}, now=lambda: NOW
        )
        provider.create_billing(billing_request(channel="EMONEY_OVO"))
        self.assertEqual(session.last_json()["payment"]["payment_method_types"], ["EMONEY_OVO"])
        channel = {c.code: c for c in provider.get_channels()}["EMONEY_OVO"]
        self.assertEqual(channel.method, "e_wallet")

    def test_due_date_rounds_up_and_has_a_minimum(self):
        provider, session = make_doku_provider(
            FakeResponse(200, CHECKOUT_OK), FakeResponse(200, CHECKOUT_OK), now=lambda: NOW
        )
        provider.create_billing(billing_request(expires_at=NOW + datetime.timedelta(seconds=61)))
        self.assertEqual(session.last_json()["payment"]["payment_due_date"], 2)
        provider.create_billing(billing_request(expires_at=NOW - datetime.timedelta(minutes=5)))
        self.assertEqual(session.last_json()["payment"]["payment_due_date"], 1)

    def test_validation_error_is_rejected(self):
        provider, _ = make_doku_provider(
            FakeResponse(400, {"error_messages": ["order.invoice_number must be filled"]}), now=lambda: NOW
        )
        with self.assertRaises(ProviderRejected) as ctx:
            provider.create_billing(billing_request())
        self.assertIn("invoice_number", ctx.exception.provider_message)

    def test_server_error_is_unavailable(self):
        provider, _ = make_doku_provider(FakeResponse(503, None, text="down"), now=lambda: NOW)
        with self.assertRaises(ProviderUnavailable):
            provider.create_billing(billing_request())

    def test_network_error_is_unavailable(self):
        provider, _ = make_doku_provider(requests.ConnectionError("boom"), now=lambda: NOW)
        with self.assertRaises(ProviderUnavailable):
            provider.create_billing(billing_request())

    def test_long_reference_rejected_before_sending(self):
        provider, session = make_doku_provider(now=lambda: NOW)
        with self.assertRaises(ProviderRejected):
            provider.create_billing(billing_request(reference_no="X" * 31))
        self.assertEqual(session.calls, [])

    def test_missing_credentials(self):
        provider, _ = make_doku_provider(secret_key="")
        with self.assertRaises(ProviderNotConfigured):
            provider.create_billing(billing_request())


class BillingStatusTests(unittest.TestCase):
    def test_paid(self):
        provider, session = make_doku_provider(FakeResponse(200, PAID_NOTIFICATION))
        result = provider.get_billing_status("PAY-20261115-000001")
        self.assertEqual(result.status, BillingStatus.PAID)
        self.assertEqual(result.paid_at, datetime.datetime(2026, 11, 15, 4, 10, tzinfo=UTC))
        self.assertEqual(result.amount, Decimal("104995"))
        self.assertEqual(result.payment_code, "1900600000000046")
        call = session.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], "https://api-sandbox.doku.com/orders/v1/status/PAY-20261115-000001")
        self.assertNotIn("data", call)

    def test_pending_failed_and_expired_stay_pending(self):
        for status in ("PENDING", "FAILED", "EXPIRED"):
            body = dict(PAID_NOTIFICATION, transaction={"status": status})
            provider, _ = make_doku_provider(FakeResponse(200, body))
            result = provider.get_billing_status("PAY-1")
            self.assertEqual(result.status, BillingStatus.PENDING, status)
            self.assertIsNone(result.paid_at)

    def test_not_found(self):
        provider, _ = make_doku_provider(FakeResponse(404, {"error": {"message": "not found"}}))
        with self.assertRaises(BillingNotFound):
            provider.get_billing_status("PAY-1")

    def test_access_denied(self):
        provider, _ = make_doku_provider(FakeResponse(401, {"error": "Invalid signature"}))
        with self.assertRaises(ProviderAccessDenied):
            provider.get_billing_status("PAY-1")


class PaymentCallbackTests(unittest.TestCase):
    def setUp(self):
        self.provider, _ = make_doku_provider()
        self.raw = json.dumps(PAID_NOTIFICATION).encode()

    def test_valid_notification(self):
        result = self.provider.parse_billing_callback(
            self.raw, doku_notify_headers(NOTIFY_PATH, self.raw), request_path=NOTIFY_PATH
        )
        self.assertEqual(result.reference_no, "PAY-20261115-000001")
        self.assertEqual(result.status, BillingStatus.PAID)
        self.assertIsNone(self.provider.callback_reply("payment", result))

    def test_signature_over_another_path_rejected(self):
        with self.assertRaises(InvalidCallback):
            self.provider.parse_billing_callback(
                self.raw, doku_notify_headers("/other/", self.raw), request_path=NOTIFY_PATH
            )

    def test_tampered_body_rejected(self):
        headers = doku_notify_headers(NOTIFY_PATH, self.raw)
        tampered = self.raw.replace(b"104995", b"999999")
        with self.assertRaises(InvalidCallback):
            self.provider.parse_billing_callback(tampered, headers, request_path=NOTIFY_PATH)

    def test_wrong_secret_or_client_rejected(self):
        with self.assertRaises(InvalidCallback):
            self.provider.parse_billing_callback(
                self.raw, doku_notify_headers(NOTIFY_PATH, self.raw, secret_key="other"), request_path=NOTIFY_PATH
            )
        with self.assertRaises(InvalidCallback):
            self.provider.parse_billing_callback(
                self.raw, doku_notify_headers(NOTIFY_PATH, self.raw, client_id="other"), request_path=NOTIFY_PATH
            )

    def test_other_providers_rejected_cheaply(self):
        with self.assertRaises(InvalidCallback):
            self.provider.parse_billing_callback(self.raw, {"X-SIGNATURE": "abc", "X-TIMESTAMP": "t"})


def auth_headers(call):
    headers = call["headers"]
    return headers.get("agentKey"), headers.get("requestId"), headers.get("signature")


class TransferTests(unittest.TestCase):
    def provider(self, *responses, **overrides):
        return make_doku_provider(*responses, disbursement_fee=Decimal("2500"), **overrides)

    def test_inquiry_then_remit(self):
        provider, session = self.provider(FakeResponse(200, INQUIRY_OK), FakeResponse(200, remit_ok()))
        result = provider.transfer_balance(transfer_request())

        inquiry_call, remit_call = session.calls
        self.assertEqual(inquiry_call["url"], "https://staging.doku.com/apikirimdoku/cashin/inquiry")
        self.assertEqual(remit_call["url"], "https://staging.doku.com/apikirimdoku/cashin/remit")
        for call in session.calls:
            agent_key, request_id, signature = auth_headers(call)
            self.assertEqual(agent_key, DOKU_AGENT_KEY)
            self.assertEqual(signature, signing.kirimdoku_signature(DOKU_AGENT_KEY, request_id, DOKU_ENCRYPTION_KEY))
        self.assertNotEqual(auth_headers(inquiry_call)[1], auth_headers(remit_call)[1])

        inquiry = json.loads(inquiry_call["data"])
        self.assertEqual(inquiry["channel"], {"code": "07"})
        self.assertEqual(inquiry["senderAmount"], 97500)  # 100000 - Classping's 2500 fee
        self.assertEqual(
            inquiry["beneficiaryAccount"],
            {
                "bank": {"code": "CENAIDJA", "countryCode": "ID", "id": "014", "name": "Bank Central Asia BCA"},
                "city": "Jakarta",
                "name": "Budi Santoso",
                "number": "1234512345",
            },
        )
        self.assertNotIn("agentKey", inquiry)

        remit = json.loads(remit_call["data"])
        self.assertEqual(remit["inquiry"], {"idToken": "I089180149940"})
        self.assertEqual(remit["senderAmount"], 97500)
        self.assertEqual(remit["sendTrxId"], "WDR-20261115-000001")
        self.assertEqual(remit["beneficiaryCity"], "Jakarta")
        self.assertEqual(remit["sender"]["firstName"], "Classping")
        self.assertEqual(remit["sender"]["birthDate"], "1990-01-01")
        self.assertEqual(remit["sender"]["personalIdType"], "KTP")
        self.assertEqual(remit["sender"]["personalId"], "3171000000000001")
        # The holder name returned by the inquiry, split in two.
        self.assertEqual(remit["beneficiary"]["firstName"], "BUDI")
        self.assertEqual(remit["beneficiary"]["lastName"], "SANTOSO")
        self.assertEqual(remit["beneficiary"]["phoneNumber"], "6281200000000")
        self.assertEqual(remit["beneficiaryAccount"]["name"], "BUDI SANTOSO")

        self.assertEqual(result.status, TransferStatus.SUCCESS)
        self.assertEqual(result.provider_transfer_id, "DK0252106")
        self.assertEqual(result.provider_status_code, "50")
        self.assertEqual(result.fee, Decimal("6500"))
        self.assertEqual(result.amount_received, Decimal("97500"))
        self.assertEqual(result.provider_message, "Transfer Approve")

    def test_accepted_remit_declined_by_bank_is_failed(self):
        provider, _ = self.provider(
            FakeResponse(200, INQUIRY_OK),
            FakeResponse(200, remit_ok("35", "25", "Transfer Decline")),
        )
        result = provider.transfer_balance(transfer_request())
        self.assertEqual(result.status, TransferStatus.FAILED)
        self.assertEqual(result.provider_message, "Transfer Decline")
        self.assertEqual(result.provider_transfer_id, "DK0252106")

    def test_unpaid_remit_is_processing(self):
        provider, _ = self.provider(FakeResponse(200, INQUIRY_OK), FakeResponse(200, remit_ok("20")))
        self.assertEqual(provider.transfer_balance(transfer_request()).status, TransferStatus.PROCESSING)

    def test_unknown_remit_status_needs_review(self):
        provider, _ = self.provider(FakeResponse(200, INQUIRY_OK), FakeResponse(200, remit_ok("77")))
        result = provider.transfer_balance(transfer_request())
        self.assertEqual(result.status, TransferStatus.PROCESSING)
        self.assertTrue(result.needs_review)

    def test_inquiry_failures_send_nothing(self):
        cases = [
            ({"status": "1", "message": "Transfer Inquiry Decline"}, InvalidDestinationAccount),
            ({"status": 11, "message": "Invalid parameters"}, ProviderRejected),
            ({"status": 9, "message": "Unathorized access"}, ProviderAccessDenied),
            ({"status": -1, "message": "Temporary unavailable"}, ProviderRejected),
            # Seen on staging: 91 for an amount below KIRIMDOKU's minimum.
            ({"status": 91, "message": "Receiving amount not exceeding minimum limit"}, ProviderRejected),
        ]
        for body, error in cases:
            with self.subTest(body=body):
                provider, session = self.provider(FakeResponse(200, body))
                with self.assertRaises(error):
                    provider.transfer_balance(transfer_request())
                self.assertEqual(len(session.calls), 1)

    def test_unanswered_inquiry_is_a_rejection(self):
        provider, _ = self.provider(requests.Timeout("slow"))
        with self.assertRaises(ProviderRejected):
            provider.transfer_balance(transfer_request())

    def test_remit_refusals(self):
        cases = [
            ({"status": 13, "message": "Invalid Amount"}, ProviderRejected),
            ({"status": 11, "message": "Invalid paramters"}, ProviderRejected),
            ({"status": 91, "message": "Access blocked"}, ProviderAccessDenied),
        ]
        for body, error in cases:
            with self.subTest(body=body):
                provider, session = self.provider(FakeResponse(200, INQUIRY_OK), FakeResponse(200, body))
                with self.assertRaises(error):
                    provider.transfer_balance(transfer_request())
                self.assertEqual(len(session.calls), 2)

    def test_lost_remit_is_sent_again_with_the_same_id_token(self):
        provider, session = self.provider(
            FakeResponse(200, INQUIRY_OK), requests.Timeout("slow"), FakeResponse(200, REMIT_ALREADY_PROCESSED)
        )
        result = provider.transfer_balance(transfer_request())
        first, second = (json.loads(call["data"]) for call in session.calls[1:])
        self.assertEqual(first, second)
        self.assertEqual(result.provider_transfer_id, "DK0252106")
        self.assertEqual(result.status, TransferStatus.PROCESSING)
        self.assertEqual(result.provider_message, "Inquiry Process has been processed")

    def test_remit_internal_error_is_sent_again(self):
        provider, _ = self.provider(
            FakeResponse(200, INQUIRY_OK), FakeResponse(200, {"status": -1, "message": "Internal error"}),
            FakeResponse(200, remit_ok()),
        )
        self.assertEqual(provider.transfer_balance(transfer_request()).status, TransferStatus.SUCCESS)

    def test_unknown_outcome_carries_the_id_token(self):
        for retry in (requests.Timeout("slow"), FakeResponse(502, text="Bad Gateway"),
                      FakeResponse(200, {"status": 11, "message": "Invalid parameters"})):
            with self.subTest(retry=retry):
                provider, _ = self.provider(FakeResponse(200, INQUIRY_OK), requests.Timeout("slow"), retry)
                with self.assertRaises(ProviderUnavailable) as caught:
                    provider.transfer_balance(transfer_request())
                self.assertEqual(caught.exception.provider_transfer_id, "I089180149940")

    def test_accepted_without_transaction_id_is_unknown(self):
        provider, _ = self.provider(
            FakeResponse(200, INQUIRY_OK), FakeResponse(200, {"status": 0, "message": "Remit accepted"}),
            FakeResponse(200, {"status": 0, "message": "Remit accepted"}),
        )
        with self.assertRaises(ProviderUnavailable):
            provider.transfer_balance(transfer_request())

    def test_unsupported_bank(self):
        provider, session = self.provider()
        with self.assertRaises(InvalidDestinationAccount):
            provider.transfer_balance(transfer_request(bank_code="BISNIS_INTERNASIONAL"))
        self.assertEqual(session.calls, [])

    def test_amount_must_cover_fee(self):
        provider, session = self.provider()
        with self.assertRaises(ProviderRejected):
            provider.transfer_balance(transfer_request(amount=Decimal("2500")))
        self.assertEqual(session.calls, [])

    def test_sender_identity_required(self):
        provider, session = self.provider(sender_birth_date="")
        with self.assertRaises(ProviderNotConfigured) as caught:
            provider.transfer_balance(transfer_request())
        self.assertIn("DOKU_SENDER_BIRTH_DATE", caught.exception.message)
        self.assertEqual(session.calls, [])

    def test_credentials_required(self):
        provider, session = self.provider(payout_encryption_key="")
        with self.assertRaises(ProviderNotConfigured) as caught:
            provider.transfer_balance(transfer_request())
        self.assertIn("DOKU_PAYOUT_ENCRYPTION_KEY", caught.exception.message)
        self.assertEqual(session.calls, [])

    def test_withdrawal_phone_used_for_beneficiary(self):
        provider, session = self.provider(FakeResponse(200, INQUIRY_OK), FakeResponse(200, remit_ok()))
        provider.transfer_balance(transfer_request(phone="+62 811-1111-111"))
        self.assertEqual(session.last_json()["beneficiary"]["phoneNumber"], "628111111111")


class TransferStatusTests(unittest.TestCase):
    def test_status_mapping(self):
        cases = {
            50: TransferStatus.SUCCESS,
            35: TransferStatus.FAILED,
            40: TransferStatus.FAILED,
            41: TransferStatus.FAILED,
            64: TransferStatus.FAILED,
            0: TransferStatus.PROCESSING,
            10: TransferStatus.PROCESSING,
            20: TransferStatus.PROCESSING,
            30: TransferStatus.PROCESSING,
        }
        for raw, expected in cases.items():
            with self.subTest(status=raw):
                provider, _ = make_doku_provider(FakeResponse(200, transaction_info(raw)))
                result = provider.get_transfer_status("DK0252106")
                self.assertEqual(result.status, expected)
                self.assertFalse(result.needs_review)

    def test_request_and_result(self):
        provider, session = make_doku_provider(FakeResponse(200, transaction_info()))
        result = provider.get_transfer_status("I089180149940")
        call = session.calls[0]
        self.assertEqual(call["url"], "https://staging.doku.com/apikirimdoku/transaction/info")
        self.assertEqual(session.last_json(), {"transactionId": "I089180149940"})
        self.assertEqual(auth_headers(call)[0], DOKU_AGENT_KEY)
        self.assertEqual(result.provider_transfer_id, "I089180149940")
        self.assertEqual(result.reference_no, "WDR-20261115-000001")
        self.assertEqual(result.fee, Decimal("6500"))
        self.assertEqual(result.amount_received, Decimal("97500"))
        self.assertEqual(result.provider_message, "Transfer Approve")

    def test_unknown_status_needs_review(self):
        provider, _ = make_doku_provider(FakeResponse(200, transaction_info(77)))
        result = provider.get_transfer_status("DK0252106")
        self.assertEqual(result.status, TransferStatus.PROCESSING)
        self.assertTrue(result.needs_review)

    def test_errors(self):
        cases = [
            ({"status": 21, "message": "transactionId not found"}, TransferNotFound),
            ({"status": 9, "message": "Unathorized access"}, ProviderAccessDenied),
            ({"status": 11, "message": "Invalid parameters"}, ProviderUnavailable),
        ]
        for body, error in cases:
            with self.subTest(body=body):
                provider, _ = make_doku_provider(FakeResponse(200, body))
                with self.assertRaises(error):
                    provider.get_transfer_status("DK0252106")

    def test_unparseable_response(self):
        provider, _ = make_doku_provider(FakeResponse(502, text="Bad Gateway"))
        with self.assertRaises(ProviderUnavailable):
            provider.get_transfer_status("DK0252106")

    def test_empty_id(self):
        provider, session = make_doku_provider()
        with self.assertRaises(TransferNotFound):
            provider.get_transfer_status("")
        self.assertEqual(session.calls, [])


class TransferCallbackTests(unittest.TestCase):
    def body(self, **fields):
        values = {
            "activityCode": "200",
            "transactionId": "DK0802623",
            "processDate": 1548322727830,
            "message": "Transaction is refunded",
        }
        values.update(fields)
        return json.dumps(values).encode()

    def test_refund_notification(self):
        provider, _ = make_doku_provider()
        result = provider.parse_transfer_callback(self.body(), kirimdoku_notify_headers())
        self.assertEqual(result.provider_transfer_id, "DK0802623")
        self.assertEqual(result.status, TransferStatus.FAILED)
        self.assertEqual(result.provider_status_code, "40")
        self.assertFalse(result.needs_review)

    def test_transaction_status_is_mapped(self):
        provider, _ = make_doku_provider()
        result = provider.parse_transfer_callback(
            self.body(activityCode="", message="Transaction is Success", transactionStatus="50",
                      sendTrxId="WDR-20261115-000001"),
            kirimdoku_notify_headers(),
        )
        self.assertEqual(result.status, TransferStatus.SUCCESS)
        self.assertEqual(result.reference_no, "WDR-20261115-000001")

    def test_unknown_activity_needs_review(self):
        provider, _ = make_doku_provider()
        result = provider.parse_transfer_callback(
            self.body(activityCode="999", message="Something else"), kirimdoku_notify_headers()
        )
        self.assertEqual(result.status, TransferStatus.PROCESSING)
        self.assertTrue(result.needs_review)

    def test_bad_signature_or_agent_key_rejected(self):
        provider, _ = make_doku_provider()
        bad = [
            kirimdoku_notify_headers(encryption_key="otherkey12345678"),
            kirimdoku_notify_headers(agent_key="A99999"),
            dict(kirimdoku_notify_headers(), signature=""),
        ]
        for headers in bad:
            with self.subTest(headers=headers):
                with self.assertRaises(InvalidCallback):
                    provider.parse_transfer_callback(self.body(), headers)

    def test_credentials_must_be_configured(self):
        provider, _ = make_doku_provider(payout_encryption_key="")
        with self.assertRaises(ProviderNotConfigured):
            provider.parse_transfer_callback(self.body(), kirimdoku_notify_headers())

    def test_other_providers_rejected(self):
        provider, _ = make_doku_provider()
        with self.assertRaises(InvalidCallback):
            provider.parse_transfer_callback(self.body(), {"X-SIGNATURE": "x", "X-TIMESTAMP": "t"})

    def test_missing_transaction_id(self):
        provider, _ = make_doku_provider()
        with self.assertRaises(InvalidCallback):
            provider.parse_transfer_callback(self.body(transactionId=""), kirimdoku_notify_headers())

    def test_callbacks_need_confirmation(self):
        provider, _ = make_doku_provider()
        self.assertTrue(provider.confirm_transfer_callbacks)

    def test_reply_echoes_transaction_id(self):
        provider, _ = make_doku_provider()
        result = provider.parse_transfer_callback(self.body(), kirimdoku_notify_headers())
        body, headers = provider.callback_reply("disbursement", result=result)
        self.assertEqual(body["transactionId"], "DK0802623")
        self.assertEqual(body["responseCode"], "00")
        self.assertEqual(headers, {})


class TransferIdTests(unittest.TestCase):
    def test_not_derivable(self):
        provider, _ = make_doku_provider()
        self.assertIsNone(provider.transfer_id_for(transfer_request()))


class BalanceAndPingTests(unittest.TestCase):
    def test_balance(self):
        provider, session = make_doku_provider(FakeResponse(200, {
            "status": 0,
            "message": "Check balance success",
            "balance": {"corporateName": "ABC Corp (TEST)", "creditLimit": 0, "creditAlertLimit": 0,
                        "creditLastBalance": 1500000},
        }))
        balance = provider.get_balance()
        self.assertEqual(balance.available, Decimal("1500000"))
        self.assertEqual(balance.pending, Decimal("0"))
        call = session.calls[0]
        self.assertEqual(call["url"], "https://staging.doku.com/apikirimdoku/checkbalance")
        body = session.last_json()
        # checkbalance takes the auth fields in the body.
        self.assertEqual(body["agentKey"], DOKU_AGENT_KEY)
        self.assertEqual(
            body["signature"], signing.kirimdoku_signature(DOKU_AGENT_KEY, body["requestId"], DOKU_ENCRYPTION_KEY)
        )
        self.assertNotIn("signature", call["headers"])

    def test_ping(self):
        provider, session = make_doku_provider(FakeResponse(200, {"status": 0, "message": "Ok"}))
        self.assertTrue(provider.ping())
        self.assertEqual(session.calls[0]["url"], "https://staging.doku.com/apikirimdoku/ping")

    def test_unauthorized(self):
        for method in ("ping", "get_balance"):
            with self.subTest(method=method):
                provider, _ = make_doku_provider(FakeResponse(200, {"status": 9, "message": "Unathorized access"}))
                with self.assertRaises(ProviderAccessDenied):
                    getattr(provider, method)()


class AccountInquiryTests(unittest.TestCase):
    def test_inquiry_only(self):
        provider, session = make_doku_provider(FakeResponse(200, INQUIRY_OK))
        result = provider.inquire_account("BCA", "1234512345")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["url"], "https://staging.doku.com/apikirimdoku/cashin/inquiry")
        body = session.last_json()
        self.assertEqual(body["senderAmount"], 100000)
        self.assertEqual(body["beneficiaryAccount"]["number"], "1234512345")
        self.assertEqual(body["beneficiaryAccount"]["name"], "-")
        self.assertTrue(body["senderNote"].startswith("INQ-"))
        self.assertEqual(result.account_name, "BUDI SANTOSO")
        self.assertEqual(result.bank_code, "BCA")

    def test_name_passed_on_and_never_echoed_back(self):
        body = {key: value for key, value in INQUIRY_OK.items() if key != "beneficiaryAccount"}
        provider, session = make_doku_provider(FakeResponse(200, body))
        result = provider.inquire_account("BCA", "1234512345", account_name="Budi Santoso")
        self.assertEqual(session.last_json()["beneficiaryAccount"]["name"], "Budi Santoso")
        self.assertEqual(result.account_name, "")
        self.assertEqual(result.account_number, "1234512345")

    def test_errors(self):
        cases = [
            ({"status": "1", "message": "Transfer Inquiry Decline"}, InvalidDestinationAccount),
            ({"status": 9, "message": "Unathorized access"}, ProviderAccessDenied),
            ({"status": 91, "message": "Receiving amount not exceeding minimum limit"}, ProviderRejected),
        ]
        for body, error in cases:
            with self.subTest(body=body):
                provider, _ = make_doku_provider(FakeResponse(200, body))
                with self.assertRaises(error):
                    provider.inquire_account("BCA", "1234512345")

    def test_no_answer_is_unavailable(self):
        provider, _ = make_doku_provider(requests.Timeout("slow"))
        with self.assertRaises(ProviderUnavailable):
            provider.inquire_account("BCA", "1234512345")

    def test_needs_credentials_not_sender(self):
        provider, session = make_doku_provider(FakeResponse(200, INQUIRY_OK), sender_birth_date="")
        provider.inquire_account("BCA", "1234512345")
        provider, session = make_doku_provider(payout_agent_key="")
        with self.assertRaises(ProviderNotConfigured):
            provider.inquire_account("BCA", "1234512345")
        self.assertEqual(session.calls, [])


class StagingInquiryShapeTests(unittest.TestCase):
    def test_account_check_reads_name_from_additional_param(self):
        provider, _ = make_doku_provider(FakeResponse(200, STAGING_INQUIRY_OK))
        result = provider.inquire_account("BCA", "0803944123")
        self.assertEqual(result.account_name, "Taufik Ismail")
        self.assertEqual(result.account_number, "0803944123")

    def test_remit_uses_the_bank_name(self):
        provider, session = make_doku_provider(
            FakeResponse(200, STAGING_INQUIRY_OK), FakeResponse(200, remit_ok()), disbursement_fee=Decimal("2500")
        )
        result = provider.transfer_balance(transfer_request(account_number="0803944123", account_name="T Ismail"))
        remit = session.last_json()
        self.assertEqual(remit["inquiry"], {"idToken": "I0223819382636820"})
        self.assertEqual(remit["beneficiaryAccount"]["name"], "Taufik Ismail")
        self.assertEqual((remit["beneficiary"]["firstName"], remit["beneficiary"]["lastName"]), ("Taufik", "Ismail"))
        self.assertEqual(result.fee, Decimal("4500"))

    def test_unreadable_additional_param_falls_back(self):
        body = json.loads(json.dumps(STAGING_INQUIRY_OK))
        body["inquiry"]["channel"]["additionalParam"] = "not json"
        provider, _ = make_doku_provider(FakeResponse(200, body))
        self.assertEqual(provider.inquire_account("BCA", "0803944123").account_name, "")
