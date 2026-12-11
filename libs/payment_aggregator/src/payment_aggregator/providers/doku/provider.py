"""
DOKU implementation of BaseProvider: DOKU Checkout pay-in (one channel per
order) and KIRIMDOKU API v2 payouts (Inquiry -> Remit).
"""

import datetime
import hmac
import json
import logging
from decimal import Decimal

from payment_aggregator.base import BaseProvider, Channel, TransferRequest, WithdrawalRules
from payment_aggregator.exceptions import (
    InvalidCallback,
    ProviderNotConfigured,
    ProviderRejected,
    ProviderUnavailable,
)
from payment_aggregator.providers.doku import constants, mapper, signing
from payment_aggregator.providers.doku.client import DokuClient
from payment_aggregator.providers.doku.config import DokuConfig
from payment_aggregator.utils import inquiry_reference

logger = logging.getLogger(__name__)


def _lower_headers(headers):
    return {str(key).lower(): value for key, value in (headers or {}).items()}


def _json_object(raw_body):
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise InvalidCallback("Notification body is not valid JSON")
    if not isinstance(body, dict):
        raise InvalidCallback("Notification body is not a JSON object")
    return body


class DokuProvider(BaseProvider):
    """
    ``channel_fees``: contract rate per Checkout payment method in
    constants.CHANNELS (IDR for flat channels, percent for percent channels,
    VAT included). Channels without a rate are not offered.
    ``channel_flat_fees``: IDR added to a percent channel's rate (cards).
    ``disbursement_fee``: Classping's fee per withdrawal, VAT included; None
    keeps withdrawals disabled. The bank account receives amount - fee;
    KIRIMDOKU charges its own fee to the deposit on top of the amount sent.
    """

    name = constants.PROVIDER_NAME
    # KIRIMDOKU's signature covers agentKey + requestId only (not the body),
    # so a notification only prompts a Transaction Info check.
    confirm_transfer_callbacks = True

    def __init__(self, config=None, channel_fees=None, channel_flat_fees=None, disbursement_fee=None, session=None, now=None):
        self.config = config or DokuConfig.from_env()
        unknown = (set(channel_fees or {}) | set(channel_flat_fees or {})) - set(constants.CHANNELS)
        if unknown:
            raise ProviderNotConfigured("Unknown DOKU channel(s): " + ", ".join(sorted(unknown)))
        self.channel_fees = dict(channel_fees or {})
        self.channel_flat_fees = dict(channel_flat_fees or {})
        self.disbursement_fee = disbursement_fee
        self._now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.client = DokuClient(self.config, session=session)

    # --- fee configuration ----------------------------------------------

    def get_channels(self):
        return [
            Channel(
                code=code,
                name=data["name"],
                method=data["method"],
                fee_type=data["fee_type"],
                fee=self.channel_fees.get(code),  # None -> channel not offered
                flat_fee=self.channel_flat_fees.get(code),
                min_amount=data.get("min_amount"),
                max_amount=data.get("max_amount"),
                is_active=data.get("is_active", True),
            )
            for code, data in constants.CHANNELS.items()
        ]

    def get_withdrawal_rules(self):
        if self.disbursement_fee is None:
            raise ProviderNotConfigured("DOKU disbursement_fee is not set")
        return WithdrawalRules(fee=self.disbursement_fee)

    def get_banks(self):
        return {code: name for code, (_bank_id, name) in constants.BANKS.items()}

    # --- pay-in ----------------------------------------------------------

    def create_billing(self, request):
        self.config.require_checkout_credentials()
        self.config.require_order_settings()
        payload = mapper.checkout_payload(request, self.config, self._now())
        status, body = self.client.checkout_request("POST", constants.PATH_CHECKOUT, payload)
        return mapper.checkout_result(status, body, request.reference_no)

    def get_billing_status(self, provider_trx_id):
        path = constants.PATH_ORDER_STATUS.format(invoice_number=provider_trx_id)
        status, body = self.client.checkout_request("GET", path)
        return mapper.status_result(status, body)

    def parse_billing_callback(self, raw_body, headers, request_path=""):
        if isinstance(raw_body, str):
            raw_body = raw_body.encode("utf-8")
        headers = _lower_headers(headers)
        # Cheap rejection of other providers' callbacks before any crypto.
        signature = headers.get("signature") or ""
        if not signature.startswith(signing.HMAC_PREFIX) or not headers.get("client-id"):
            raise InvalidCallback("Not a DOKU notification (no Client-Id / HMACSHA256 Signature)")
        self.config.require_checkout_credentials()
        if headers.get("client-id") != self.config.client_id:
            raise InvalidCallback("DOKU notification for another Client-Id")
        # DOKU signs the path of the notification URL it called.
        if not signing.verify_checkout_signature(self.config.secret_key, headers, (request_path,), raw_body):
            raise InvalidCallback("Invalid DOKU notification signature")
        return mapper.transaction_result(_json_object(raw_body))

    # --- payout: KIRIMDOKU API v2 ---------------------------------------

    def transfer_balance(self, request):
        self.config.require_payout_credentials()
        self.config.require_transfer_settings()
        rules = self.get_withdrawal_rules()
        bank = mapper.doku_bank(request.bank_code)
        amount_sent = mapper.whole_rupiah(request.amount) - mapper.whole_rupiah(rules.fee)
        if amount_sent <= 0:
            raise ProviderRejected("Amount does not cover the transfer fee")

        # 1. Inquiry (mandatory; gives the idToken). Nothing is sent yet, so
        #    an unanswered inquiry is a plain rejection.
        try:
            inquiry = self.client.kirimdoku_post(
                constants.PATH_INQUIRY, mapper.inquiry_payload(request, self.config, bank, amount_sent)
            )
        except ProviderUnavailable as error:
            raise ProviderRejected(
                "KIRIMDOKU inquiry did not answer; nothing was sent", provider_message=error.message, raw=error.raw
            ) from error
        mapper.raise_for_inquiry(inquiry)

        # 2. Remit. From here an unanswered request is outcome-unknown.
        payload = mapper.remit_payload(request, self.config, bank, amount_sent, inquiry)
        try:
            body = self.client.kirimdoku_post(constants.PATH_REMIT, payload)
            mapper.raise_for_remit(body)
        except ProviderUnavailable:
            body = self._remit_again(payload, inquiry)
        return mapper.remit_result(body, inquiry, request, amount_sent)

    def inquire_account(self, bank_code, account_number, account_name=""):
        """KIRIMDOKU inquiry alone (no remit follows; the idToken is unused)."""
        self.config.require_payout_credentials()
        bank = mapper.doku_bank(bank_code)
        request = TransferRequest(
            reference_no=inquiry_reference(),
            amount=Decimal(constants.ACCOUNT_INQUIRY_AMOUNT),
            bank_code=bank_code,
            account_number=account_number,
            account_name=account_name or constants.INQUIRY_PLACEHOLDER_NAME,
        )
        inquiry = self.client.kirimdoku_post(
            constants.PATH_INQUIRY,
            mapper.inquiry_payload(request, self.config, bank, constants.ACCOUNT_INQUIRY_AMOUNT),
        )
        mapper.raise_for_inquiry(inquiry)
        return mapper.account_inquiry_result(inquiry, request)

    def _remit_again(self, payload, inquiry):
        """Remit runs once per idToken: the same idToken again either makes
        the transfer or returns the transactionId of the one already made.
        Any other answer leaves the outcome unknown (never a rejection: the
        first remit may have gone through), with the idToken attached so the
        transfer can still be checked with Transaction Info."""
        token = mapper.inquiry_token(inquiry)
        try:
            body = self.client.kirimdoku_post(constants.PATH_REMIT, payload)
        except ProviderUnavailable as error:
            raise ProviderUnavailable(
                "KIRIMDOKU remit outcome unknown (inquiry {})".format(token),
                provider_message=error.provider_message or error.message,
                raw=error.raw,
                provider_transfer_id=token,
            ) from error
        if str(body.get("status")) != "0" or not (body.get("remit") or {}).get("transactionId"):
            raise ProviderUnavailable(
                "KIRIMDOKU remit retry answered {} (inquiry {}); outcome unknown".format(body.get("status"), token),
                provider_message=str(body.get("message") or ""),
                raw=body,
                provider_transfer_id=token,
            )
        return body

    def transfer_id_for(self, request):
        """Transaction Info needs KIRIMDOKU's transactionId or the inquiry
        idToken; neither can be derived from our withdrawal."""
        return None

    def get_transfer_status(self, provider_transfer_id):
        body = self.client.kirimdoku_post(constants.PATH_TRANSACTION_INFO, mapper.info_payload(provider_transfer_id))
        return mapper.transaction_info_result(body, provider_transfer_id)

    def parse_transfer_callback(self, raw_body, headers, request_path=""):
        """KIRIMDOKU Refund notification: agentKey / requestId / signature
        headers, signed like our requests. The application still confirms it
        with get_transfer_status (confirm_transfer_callbacks)."""
        if isinstance(raw_body, str):
            raw_body = raw_body.encode("utf-8")
        headers = _lower_headers(headers)
        agent_key = headers.get("agentkey") or ""
        request_id = headers.get("requestid") or ""
        if not agent_key or not request_id:
            raise InvalidCallback("Not a KIRIMDOKU notification (no agentKey / requestId)")
        self.config.require_payout_credentials()
        if not hmac.compare_digest(agent_key, self.config.payout_agent_key):
            raise InvalidCallback("Invalid KIRIMDOKU agentKey")
        if not signing.verify_kirimdoku_signature(
            agent_key, request_id, self.config.payout_encryption_key, headers.get("signature") or ""
        ):
            raise InvalidCallback("Invalid KIRIMDOKU notification signature")
        body = _json_object(raw_body)
        if not body.get("transactionId"):
            raise InvalidCallback("KIRIMDOKU notification without transactionId")
        return mapper.notify_transfer_result(body)

    def get_balance(self):
        body = self.client.kirimdoku_post(constants.PATH_CHECK_BALANCE, auth_in_body=True)
        return mapper.balance_result(body)

    def ping(self):
        """True when KIRIMDOKU accepts our agentKey and signature."""
        body = self.client.kirimdoku_post(constants.PATH_PING, auth_in_body=True)
        mapper.raise_for_status(body, "ping")
        return True

    # --- notification acknowledgement -------------------------------------

    def callback_reply(self, event, result=None):
        if event != "disbursement":
            return None  # Checkout: any 2xx
        transaction_id = ""
        if result is not None and isinstance(getattr(result, "raw", None), dict):
            transaction_id = str(result.raw.get("transactionId") or "")
        return dict(constants.NOTIFY_ACK, transactionId=transaction_id), {}
