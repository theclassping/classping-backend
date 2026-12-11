"""
Provider-neutral errors raised by PaymentAggregator.

Each error carries a stable ``code`` that API layers can map to the error
codes in the proposal (e.g. PROVIDER_UNAVAILABLE, CHANNEL_NOT_AVAILABLE).
"""


class PaymentAggregatorError(Exception):
    code = "PAYMENT_AGGREGATOR_ERROR"

    def __init__(self, message="", *, provider_message="", raw=None):
        super().__init__(message or self.code)
        self.message = message or self.code
        self.provider_message = provider_message
        self.raw = raw


class InvalidSettlementFile(PaymentAggregatorError):
    """The settlement file is not in the provider's format (message says where)."""

    code = "INVALID_SETTLEMENT_FILE"


class ProviderNotConfigured(PaymentAggregatorError):
    code = "PROVIDER_NOT_CONFIGURED"


class OperationNotSupported(PaymentAggregatorError):
    """The provider has no API for this operation (e.g. refund)."""

    code = "OPERATION_NOT_SUPPORTED"


class ProviderUnavailable(PaymentAggregatorError):
    """Network error, timeout, 5xx, or an unparseable response.

    The outcome of the request is UNKNOWN: callers must not assume it failed
    (e.g. never reverse a withdrawal on this error).

    ``provider_transfer_id``: when the provider already gave an id that can
    check the outcome later (e.g. KIRIMDOKU's inquiry idToken), else "".
    """

    code = "PROVIDER_UNAVAILABLE"

    def __init__(self, message="", *, provider_transfer_id="", **kwargs):
        super().__init__(message, **kwargs)
        self.provider_transfer_id = provider_transfer_id


class ProviderAccessDenied(PaymentAggregatorError):
    """HTTP 403: IP not whitelisted or our request signature was rejected."""

    code = "PROVIDER_ACCESS_DENIED"


class ProviderRejected(PaymentAggregatorError):
    """The provider processed the request and returned a business error."""

    code = "PROVIDER_REJECTED"


class BillingNotFound(ProviderRejected):
    code = "BILLING_NOT_FOUND"


class BillingNotCancellable(ProviderRejected):
    """The provider refused to cancel: already paid, expired, or another
    status that does not allow it."""

    code = "BILLING_NOT_CANCELLABLE"


class RefundRejected(ProviderRejected):
    """The provider refused the refund (status, amount, balance...)."""

    code = "REFUND_REJECTED"


class TransferNotFound(ProviderRejected):
    code = "TRANSFER_NOT_FOUND"


class DuplicateBilling(ProviderRejected):
    """The billing reference was already used; ``provider_trx_id`` is the existing one."""

    code = "DUPLICATE_BILLING"

    def __init__(self, message="", *, provider_trx_id="", **kwargs):
        super().__init__(message, **kwargs)
        self.provider_trx_id = provider_trx_id


class DuplicateTransfer(ProviderRejected):
    code = "DUPLICATE_TRANSFER"


class InsufficientProviderBalance(ProviderRejected):
    code = "PROVIDER_BALANCE_INSUFFICIENT"


class InvalidDestinationAccount(ProviderRejected):
    code = "PAYOUT_ACCOUNT_INVALID"


class InvalidPayerPhone(PaymentAggregatorError):
    """The payer phone does not meet the provider's format (checked before sending)."""

    code = "PAYER_PHONE_INVALID"


class InvalidCallback(PaymentAggregatorError):
    """Callback signature / token / body could not be verified."""

    code = "INVALID_CALLBACK"


# --- Fee / limit validation (raised by fees.py) ---------------------------


class ChannelNotAvailable(PaymentAggregatorError):
    code = "CHANNEL_NOT_AVAILABLE"


class InvalidAmount(PaymentAggregatorError):
    code = "INVALID_AMOUNT"


class AmountBelowMinimum(PaymentAggregatorError):
    code = "AMOUNT_BELOW_MINIMUM"
