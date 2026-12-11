"""
Provider-neutral contract for payment aggregators.

Application code only sees the dataclasses and
statuses defined here, never provider-specific codes or payloads.
"""

import abc
import datetime
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from payment_aggregator.exceptions import OperationNotSupported


class PaymentMethod:
    VIRTUAL_ACCOUNT = "virtual_account"
    CREDIT_CARD = "credit_card"
    E_COMMERCE = "e_commerce"
    E_WALLET = "e_wallet"


class FeeType:
    FLAT = "flat"
    PERCENT = "percent"


class BillingStatus:
    # Provider view of a billing. Expiry is an application rule (the provider
    # keeps reporting an unpaid billing as PENDING), not a provider status.
    PENDING = "pending"
    PAID = "paid"


class SettlementStatus:
    NOT_SETTLED = "not_settled"
    SETTLED = "settled"


class SettlementLineType:
    """Kind of a settlement file line, provider-neutral."""

    PAYMENT = "payment"  # a paid billing the provider settles to us
    REFUND = "refund"
    CANCEL = "cancel"
    # Provider credit, e.g. DANA ACQUIRING_ORDER / ADJUSTMENT when it could
    # not refund the payer; needs a person to look at it.
    ADJUSTMENT = "adjustment"
    OTHER = "other"  # line types Classping does not use (capture, voucher...)


class TransferStatus:
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"


class RefundStatus:
    PROCESSING = "processing"  # accepted, result comes later (check again)
    SUCCESS = "success"
    FAILED = "failed"


# --- Fee configuration ----------------------------------------------------


@dataclass(frozen=True)
class Channel:
    code: str
    name: str
    method: str
    fee_type: str
    fee: Optional[Decimal]  # None = rate not agreed yet -> channel disabled
    min_amount: Optional[Decimal] = None
    # PERCENT channels only: flat IDR charged on top of the percentage, also
    # deducted by the provider (DOKU cards: 2.8% + Rp2.000).
    flat_fee: Optional[Decimal] = None
    max_amount: Optional[Decimal] = None
    is_active: bool = True


@dataclass(frozen=True)
class WithdrawalRules:
    # Deducted from the withdrawn amount (no min/max amount).
    fee: Decimal


# --- Calculation results --------------------------------------------------


@dataclass(frozen=True)
class FeeBreakdown:
    channel_code: str
    channel_name: str
    payment_method: str
    invoice_total: Decimal
    transaction_fee: Decimal
    amount: Decimal  # what the payer pays = invoice_total + transaction_fee


@dataclass(frozen=True)
class WithdrawalBreakdown:
    amount: Decimal  # debited from the branch balance and sent to the provider
    fee: Decimal  # deducted by the provider
    transfer_amount: Decimal  # received by the bank account = amount - fee


# --- Provider requests / results ------------------------------------------


@dataclass(frozen=True)
class BillingRequest:
    reference_no: str
    channel_code: str
    amount: Decimal
    invoice_date: datetime.date
    # Application payment window end (aware datetime); the provider decides how
    # to express it (DANA: validUpTo).
    expires_at: datetime.datetime
    payer_name: str
    payer_phone: str
    # Providers may ignore or replace it.
    payer_email: str = ""
    identifier: str = ""
    payer_address: str = ""
    note: str = ""


@dataclass(frozen=True)
class BillingResult:
    reference_no: str
    provider_trx_id: str
    status: str = BillingStatus.PENDING
    settlement_status: str = SettlementStatus.NOT_SETTLED
    channel_code: str = ""
    amount: Optional[Decimal] = None
    payment_code: str = ""
    payment_link: str = ""
    billing_url: str = ""
    paid_at: Optional[datetime.datetime] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CancelResult:
    """A pending billing the provider has cancelled (it can no longer be paid)."""

    reference_no: str
    provider_trx_id: str = ""
    cancelled_at: Optional[datetime.datetime] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RefundRequest:
    # The paid billing: our reference (BillingRequest.reference_no) and the
    # provider's id when known.
    reference_no: str
    # Our own unique reference for this refund. Reusing it for a retry is
    # how a refund whose response was lost is sent again without refunding twice.
    refund_no: str
    amount: Decimal
    provider_trx_id: str = ""
    reason: str = ""


@dataclass(frozen=True)
class RefundResult:
    refund_no: str
    provider_refund_id: str
    status: str
    amount: Optional[Decimal] = None
    refunded_at: Optional[datetime.datetime] = None
    provider_message: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TransferRequest:
    reference_no: str
    amount: Decimal
    bank_code: str
    account_number: str
    account_name: str
    email: str = ""
    phone: str = ""


@dataclass(frozen=True)
class TransferResult:
    reference_no: str
    provider_transfer_id: str
    status: str
    provider_status_code: str = ""
    provider_message: str = ""
    needs_review: bool = False
    amount_requested: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    amount_received: Optional[Decimal] = None
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountInquiryResult:
    """A payout account the provider confirmed exists. ``account_name`` is
    the holder name the bank returned, or "" when the provider gives none."""

    bank_code: str  # Classping bank code
    account_number: str
    account_name: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SettlementLine:
    """One line of a provider settlement file. Amounts are in rupiah."""

    line_no: int  # 1-based, header excluded
    type: str  # SettlementLineType
    provider_type: str  # the provider's own value (e.g. ACQUIRING_ORDER)
    provider_trx_id: str  # the billing's provider id (PAYMENT / ADJUSTMENT)
    original_trx_id: str  # REFUND / CANCEL: provider id of the paid billing
    reference_no: str  # our reference (payment_no) when the file has it
    amount: Decimal
    fee: Decimal  # charged by the provider (commission + its tax)
    settle_amount: Optional[Decimal]  # net paid out, when the file has it
    settled_at: Optional[datetime.datetime]
    transaction_at: Optional[datetime.datetime]
    pay_method: str = ""
    batch_no: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderBalance:
    available: Decimal
    pending: Decimal
    raw: Dict[str, Any] = field(default_factory=dict)


# --- Provider interface ---------------------------------------------------


class BaseProvider(abc.ABC):
    """Every aggregator provider implements this interface."""

    name = ""

    # Fee configuration (rates come from the application, limits from the provider)
    @abc.abstractmethod
    def get_channels(self) -> Sequence[Channel]:
        ...

    @abc.abstractmethod
    def get_withdrawal_rules(self) -> WithdrawalRules:
        ...

    @abc.abstractmethod
    def get_banks(self) -> Mapping[str, str]:
        """Supported payout bank codes -> display names."""
        ...

    # Pay-in
    def consult_pay(self, amount):
        """List provider payment options for an amount, when supported."""
        raise OperationNotSupported("{} has no Consult Pay API".format(self.name or "This provider"))

    @abc.abstractmethod
    def create_billing(self, request: BillingRequest) -> BillingResult:
        ...

    @abc.abstractmethod
    def get_billing_status(self, provider_trx_id: str) -> BillingResult:
        ...

    @abc.abstractmethod
    def parse_billing_callback(self, raw_body: bytes, headers: Mapping[str, str], request_path: str = "") -> BillingResult:
        """Verify and parse a payment notification. ``request_path`` is the URL
        path it was received on (providers that sign it need it)."""
        ...

    # Settlement. False: get_billing_status reports settlement (polled).
    # True: only the provider's settlement file does (parse_settlement_file).
    settlement_via_file = False

    def parse_settlement_file(self, content: str) -> Sequence["SettlementLine"]:
        """Parse a settlement file; raises InvalidSettlementFile."""
        raise OperationNotSupported("{} has no settlement file".format(self.name or "This provider"))

    # Cancel / refund (optional: a provider without them keeps these defaults,
    # which raise OperationNotSupported; check supports_* first).
    supports_cancel_billing = False
    supports_refund = False

    def cancel_billing(self, reference_no: str, provider_trx_id: str = "", reason: str = "") -> CancelResult:
        """Cancel an unpaid billing so it can no longer be paid.

        Raises BillingNotCancellable when the provider refuses (already paid,
        expired), BillingNotFound, or ProviderUnavailable when the outcome is
        unknown (safe to call again)."""
        raise OperationNotSupported("{} has no cancel billing API".format(self.name or "This provider"))

    def refund_billing(self, request: RefundRequest) -> RefundResult:
        """Refund (part of) a paid billing to the payer. Calling again with the
        same refund_no after ProviderUnavailable never refunds twice."""
        raise OperationNotSupported("{} has no refund API".format(self.name or "This provider"))

    # Payout
    def inquire_account(self, bank_code: str, account_number: str, account_name: str = "") -> AccountInquiryResult:
        """Check a payout account with the provider, moving no money.

        Raises InvalidDestinationAccount when the bank rejects the account,
        InsufficientProviderBalance when the provider checks it against our
        payout balance, ProviderUnavailable when there is no answer."""
        raise OperationNotSupported("{} has no account inquiry".format(self.name or "This provider"))

    @abc.abstractmethod
    def transfer_balance(self, request: TransferRequest) -> TransferResult:
        ...

    @abc.abstractmethod
    def get_transfer_status(self, provider_transfer_id: str) -> TransferResult:
        ...

    @abc.abstractmethod
    def parse_transfer_callback(self, raw_body: bytes, headers: Mapping[str, str], request_path: str = "") -> TransferResult:
        ...

    # True when transfer notifications carry no verifiable signature (only a
    # shared token): the application must not apply one as is, only use it
    # as a prompt to ask get_transfer_status.
    confirm_transfer_callbacks = False

    def transfer_id_for(self, request: TransferRequest) -> Optional[str]:
        """provider_transfer_id derivable from the request alone (providers
        whose status check is keyed by our own data), or None. Lets a
        transfer whose response was lost still be checked."""
        return None

    @abc.abstractmethod
    def get_balance(self) -> ProviderBalance:
        ...

    # Notification acknowledgement
    def callback_reply(self, event: str, result: Any = None) -> Optional[Tuple[Dict[str, Any], Dict[str, str]]]:
        """(body, headers) the provider requires in reply to a processed
        notification (``event``: "payment" or "disbursement"), or None when
        any 2xx reply is fine. ``result`` is the parsed BillingResult /
        TransferResult, for providers that echo an id from the notification."""
        return None

    def callback_error_reply(self, event: str) -> Optional[Tuple[Dict[str, Any], Dict[str, str]]]:
        """(body, headers) the provider requires when a notification could
        not be processed (it will retry), or None when any 5xx reply is fine."""
        return None
