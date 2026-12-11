"""
DOKU channels and protocol constants: DOKU Checkout (pay-in, Non-SNAP) and
KIRIMDOKU (payout, API v2).

Checkout source: https://developers.doku.com (index: /llms.txt), read 2026-11-15.
Contract rates are not here: the application passes them to
DokuProvider(channel_fees=..., channel_flat_fees=...).
"""

from payment_aggregator.base import FeeType, PaymentMethod
from payment_aggregator.banks import BANKS as SHARED_BANKS

PROVIDER_NAME = "doku"

BASE_URL_SANDBOX = "https://api-sandbox.doku.com"
BASE_URL_PRODUCTION = "https://api.doku.com"

# --- Pay-in: DOKU Checkout (Non-SNAP, HMAC-SHA256) -----------------------

PATH_CHECKOUT = "/checkout/v1/payment"
PATH_ORDER_STATUS = "/orders/v1/status/{invoice_number}"

# Checkout payment_method_types. One value per order: DOKU then skips its
# method picker and opens that channel directly, so the channel (and the fee
# the parent pays on top) is known before the order is created.
# QRIS is intentionally not listed (BI forbids charging QRIS MDR to the payer).
CHANNELS = {
    "VIRTUAL_ACCOUNT_BCA": {
        "name": "BCA Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BNI": {
        "name": "BNI Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BRI": {
        "name": "BRI Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BANK_MANDIRI": {
        "name": "Mandiri Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BANK_PERMATA": {
        "name": "Permata Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BANK_CIMB": {
        "name": "CIMB Niaga Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BANK_DANAMON": {
        "name": "Danamon Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    "VIRTUAL_ACCOUNT_BANK_SYARIAH_MANDIRI": {
        "name": "BSI Virtual Account",
        "method": PaymentMethod.VIRTUAL_ACCOUNT,
        "fee_type": FeeType.FLAT,
    },
    # E-wallets (percent). The payer finishes on DOKU's page (OVO asks for
    # the phone number there); FAILED / TIMEOUT stay pending on our side.
    "EMONEY_DANA": {
        "name": "DANA",
        "method": PaymentMethod.E_WALLET,
        "fee_type": FeeType.PERCENT,
    },
    "EMONEY_DOKU": {
        "name": "DOKU Wallet",
        "method": PaymentMethod.E_WALLET,
        "fee_type": FeeType.PERCENT,
    },
    "EMONEY_OVO": {
        "name": "OVO",
        "method": PaymentMethod.E_WALLET,
        "fee_type": FeeType.PERCENT,
    },
    "EMONEY_SHOPEE_PAY": {
        "name": "ShopeePay",
        "method": PaymentMethod.E_WALLET,
        "fee_type": FeeType.PERCENT,
    },
    "EMONEY_LINKAJA": {
        "name": "LinkAja",
        "method": PaymentMethod.E_WALLET,
        "fee_type": FeeType.PERCENT,
    },
    # Percent + flat (channel_flat_fees): Visa/Mastercard/JCB 2.8% + Rp2.000.
    "CREDIT_CARD": {
        "name": "Kartu Kredit/Debit",
        "method": PaymentMethod.CREDIT_CARD,
        "fee_type": FeeType.PERCENT,
    },
}

# order.invoice_number: max 64, but 30 when the Credit Card channel is active.
INVOICE_NUMBER_MAX = 30
CUSTOMER_NAME_MAX = 255
CUSTOMER_PHONE_MAX = 16
# payment.payment_due_date, in minutes (max 6 digits).
PAYMENT_DUE_MINUTES_MIN = 1
PAYMENT_DUE_MINUTES_MAX = 999999

# transaction.status (notification and Check Status). Only SUCCESS is final
# and paid. With Checkout, FAILED must be ignored (the payer may retry);
# EXPIRED stays pending here because expiry is an application rule.
TRANSACTION_SUCCESS = "SUCCESS"

# --- Payout: KIRIMDOKU API v2 (agentKey + AES signature) -------------------
# Source: KIRIMDOKU API Documentation v2.0 (staging.doku.com/kirimdoku/v2/
# apiDoc, behind the agent login), read 2026-12-10.

PAYOUT_BASE_URL_STAGING = "https://staging.doku.com/apikirimdoku"
PAYOUT_BASE_URL_PRODUCTION = "https://kirimdoku.com/v2/api"

# ping and checkbalance carry agentKey / requestId / signature in the BODY;
# the other endpoints carry them as HEADERS.
PATH_PING = "/ping"
PATH_CHECK_BALANCE = "/checkbalance"
PATH_INQUIRY = "/cashin/inquiry"
PATH_REMIT = "/cashin/remit"
PATH_TRANSACTION_INFO = "/transaction/info"

CURRENCY = "IDR"
COUNTRY_CODE = "ID"
CHANNEL_BANK_TRANSFER = "07"
DEFAULT_SENDER_ID_TYPE = "KTP"
DEFAULT_BENEFICIARY_CITY = "Jakarta"
# senderAmount of a standalone inquiry (nothing is remitted). Staging
# refused Rp10.000 as below its minimum and accepted Rp100.000.
ACCOUNT_INQUIRY_AMOUNT = 100000
# beneficiaryAccount.name is mandatory; used when the caller has no name yet.
INQUIRY_PLACEHOLDER_NAME = "-"

# Response "status" (every endpoint).
API_OK = 0
API_ERROR = -1  # internal error / temporarily unavailable: outcome unknown
API_UNAUTHORIZED = 9  # bad agentKey / signature
# 91 is "access blocked" in the doc's table, but staging also answers 91 to
# business limits ("Receiving amount not exceeding minimum limit"): it only
# means access denied when the message says so.
API_BLOCKED = 91
API_NOT_FOUND = 21

# Transaction status: remit.transactionStatus, transaction.status (info).
TRX_UNKNOWN = "0"
TRX_CREATED = "10"
TRX_UNPAID = "20"  # bank / wallet not paid yet
TRX_LOCKED = "30"
TRX_FAILED = "35"
TRX_REFUNDED = "40"
TRX_FULLY_REFUNDED = "41"
TRX_SUCCESS = "50"
TRX_BANK_TIMEOUT = "64"
TRX_PROCESSING = (TRX_UNKNOWN, TRX_CREATED, TRX_UNPAID, TRX_LOCKED)
# Final failures: the money is back in Classping's KIRIMDOKU deposit.
TRX_FAILURES = (TRX_FAILED, TRX_REFUNDED, TRX_FULLY_REFUNDED, TRX_BANK_TIMEOUT)

# Refund notification (KIRIMDOKU -> us): activityCode of a refund.
NOTIFY_ACTIVITY_REFUND = "200"

# Reply KIRIMDOKU expects to a processed notification (plus transactionId);
# it retries up to 3 times until it gets it.
NOTIFY_ACK = {"responseCode": "00", "responseMessage": "Successfully processed", "status": True}

ACCOUNT_NAME_MAX = 64
NOTE_MAX = 255
REQUEST_ID_MAX = 36

# Payout banks: Classping bank code -> (BI bank id, SWIFT code, KIRIMDOKU
# bank name), from the doc's "List Supported Bank". Remit needs all three.
# A shared bank missing here (Krom / Bisnis Internasional, 459) is not in
# KIRIMDOKU's list and is not offered.
PAYOUT_BANKS = {
    "BCA": ("014", "CENAIDJA", "Bank Central Asia BCA"),
    "BNI": ("009", "BNINIDJA", "Bank BNI"),
    "BRI": ("002", "BRINIDJA", "Bank BRI"),
    "MANDIRI": ("008", "BMRIIDJA", "Bank Mandiri"),
    "CIMB": ("022", "BNIAIDJA", "CIMB Niaga"),
    "SEABANK": ("535", "KSEBIDJ1", "BANK SEABANK INDONESIA"),
    "UOB": ("023", "BBIJIDJA", "Bank UOB Buana"),
    "OCBC": ("028", "NISPIDJA", "OCBC NISP"),
    "DBS": ("046", "DBSBIDJA", "Bank DBS Indonesia"),
    "MAYBANK": ("016", "IBBKIDJA", "BII Maybank"),
    "MASPION": ("157", "MASPIDJA", "Bank Maspion Indonesia"),
    "STANCAR": ("050", "SCBLIDJX", "Bank Standard Chartered"),
    "PERMATA": ("013", "BBBAIDJA", "Bank Permata"),
    "MAYAPADA": ("097", "MAYAIDJA", "Bank Mayapada International"),
    "MEGA_SYR": ("506", "BUTGIDJ1", "Bank Syariah Mega"),
    "ARTHA": ("037", "ARTGIDJA", "Bank Arta Graha"),
    "BCASYARIAH": ("536", "SYCAIDJ1", "Bank BCA Syariah"),
    "DANAMON": ("011", "BDINIDJA", "Bank Danamon"),
    "BSI": ("451", "BSMDIDJA", "BANK SYARIAH INDONESIA"),
    "MEGA": ("426", "MEGAIDJA", "Bank Mega"),
    "SINARMAS": ("153", "SBJKIDJA", "Bank Sinarmas"),
    "JAGO": ("542", "ATOSIDJ1", "BANK JAGO"),
    "BNC": ("490", "YUDBIDJ1", "BANK NEO COMMERCE"),
    "SAHABAT_SAMPOERNA": ("523", "BDIPIDJ1", "BANK SAHABAT SAMPOERNA"),
    "BCA_DIGITAL": ("501", "BBLUIDJA", "BANK BCA DIGITAL"),
    "INA_PERDANA": ("513", "INPBIDJ1", "Bank Ina Perdania"),
    "ALLO": ("567", "HRDAIDJ1", "Bank Harda International"),
    "HANA": ("484", "HNBNIDJA", "Bank Hana"),
    "NOBU": ("503", "LFIBIDJ1", "Bank National Nobu"),
    "BTPN": ("213", "TAPEIDJ1", "Bank BTPN"),
}

# Display names offered to the branch (shared, provider-neutral names).
BANKS = {code: SHARED_BANKS[code] for code in PAYOUT_BANKS if code in SHARED_BANKS}

# --- Protocol -------------------------------------------------------------

REQUEST_TIMEOUT_SECONDS = 15

# Checkout expired_date "yyyyMMddHHmmss" is WIB.
PROVIDER_UTC_OFFSET_HOURS = 7
