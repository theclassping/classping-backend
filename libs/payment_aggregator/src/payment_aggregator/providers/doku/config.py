"""
DOKU credentials. Build DokuConfig(...) directly, or read them from the
environment with DokuConfig.from_env() (never hardcode them):

DOKU_ENV                 sandbox | production (default: sandbox)
DOKU_BASE_URL            optional override of the base URL
DOKU_CLIENT_ID           Client-Id (Back Office > Integration > API Keys)
DOKU_SECRET_KEY          Secret Key: signs Checkout requests and verifies
                         payment notifications (HMAC-SHA256)
DOKU_NOTIFY_URL          our payment notification URL, sent with every order
                         (additional_info.override_notification_url)
DOKU_RETURN_URL          page the payer returns to after paying (callback_url)

KIRIMDOKU API v2 (payout):
DOKU_PAYOUT_BASE_URL     optional override; default per DOKU_ENV:
                         staging.doku.com/apikirimdoku | kirimdoku.com/v2/api
DOKU_PAYOUT_AGENT_KEY    agentKey given by KIRIMDOKU (sent with every request
                         and with its refund notifications)
DOKU_PAYOUT_ENCRYPTION_KEY  16-character key of the AES signature
DOKU_SENDER_FIRST_NAME / DOKU_SENDER_LAST_NAME (last defaults to first)
DOKU_SENDER_PHONE        sender phone, also the beneficiary phone when the
                         withdrawal has none
DOKU_SENDER_BIRTH_DATE   YYYY-MM-DD
DOKU_SENDER_ID_NUMBER / DOKU_SENDER_ID_TYPE (default KTP)
                         sender identity required by remit
DOKU_SENDER_ADDRESS      optional
DOKU_PAYOUT_BENEFICIARY_CITY  beneficiaryCity / beneficiaryAccount.city
                         (required by KIRIMDOKU; default Jakarta)
"""

import os
from dataclasses import dataclass

from payment_aggregator.exceptions import ProviderNotConfigured
from payment_aggregator.providers.doku import constants


def _env(name, default=""):
    return (os.environ.get(name) or default).strip()


@dataclass(frozen=True)
class DokuConfig:
    base_url: str
    client_id: str
    secret_key: str
    notify_url: str = ""
    return_url: str = ""
    payout_base_url: str = constants.PAYOUT_BASE_URL_STAGING
    payout_agent_key: str = ""
    payout_encryption_key: str = ""
    sender_first_name: str = ""
    sender_last_name: str = ""
    sender_phone: str = ""
    sender_birth_date: str = ""
    sender_id_number: str = ""
    sender_id_type: str = constants.DEFAULT_SENDER_ID_TYPE
    sender_address: str = ""
    beneficiary_city: str = constants.DEFAULT_BENEFICIARY_CITY
    timeout: int = constants.REQUEST_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls, default_notify_url="", default_return_url=""):
        env = _env("DOKU_ENV", "sandbox").lower()
        production = env == "production"
        default_url = constants.BASE_URL_PRODUCTION if production else constants.BASE_URL_SANDBOX
        default_payout_url = (
            constants.PAYOUT_BASE_URL_PRODUCTION if production else constants.PAYOUT_BASE_URL_STAGING
        )
        client_id = _env("DOKU_CLIENT_ID")
        secret_key = _env("DOKU_SECRET_KEY")
        return cls(
            base_url=_env("DOKU_BASE_URL", default_url).rstrip("/"),
            client_id=client_id,
            secret_key=secret_key,
            notify_url=_env("DOKU_NOTIFY_URL", default_notify_url),
            return_url=_env("DOKU_RETURN_URL", default_return_url),
            payout_base_url=_env("DOKU_PAYOUT_BASE_URL", default_payout_url).rstrip("/"),
            payout_agent_key=_env("DOKU_PAYOUT_AGENT_KEY"),
            payout_encryption_key=_env("DOKU_PAYOUT_ENCRYPTION_KEY"),
            sender_first_name=_env("DOKU_SENDER_FIRST_NAME"),
            sender_last_name=_env("DOKU_SENDER_LAST_NAME"),
            sender_phone=_env("DOKU_SENDER_PHONE"),
            sender_birth_date=_env("DOKU_SENDER_BIRTH_DATE"),
            sender_id_number=_env("DOKU_SENDER_ID_NUMBER"),
            sender_id_type=_env("DOKU_SENDER_ID_TYPE", constants.DEFAULT_SENDER_ID_TYPE).upper(),
            sender_address=_env("DOKU_SENDER_ADDRESS"),
            beneficiary_city=_env("DOKU_PAYOUT_BENEFICIARY_CITY", constants.DEFAULT_BENEFICIARY_CITY),
        )

    def _require(self, **settings):
        missing = [name for name, value in settings.items() if not value]
        if missing:
            raise ProviderNotConfigured("Missing DOKU settings: " + ", ".join(missing))

    def require_checkout_credentials(self):
        self._require(DOKU_CLIENT_ID=self.client_id, DOKU_SECRET_KEY=self.secret_key)

    def require_order_settings(self):
        self._require(DOKU_NOTIFY_URL=self.notify_url)

    def require_payout_credentials(self):
        self._require(
            DOKU_PAYOUT_AGENT_KEY=self.payout_agent_key,
            DOKU_PAYOUT_ENCRYPTION_KEY=self.payout_encryption_key,
        )

    def require_transfer_settings(self):
        self._require(
            DOKU_SENDER_FIRST_NAME=self.sender_first_name,
            DOKU_SENDER_PHONE=self.sender_phone,
            DOKU_SENDER_BIRTH_DATE=self.sender_birth_date,
            DOKU_SENDER_ID_NUMBER=self.sender_id_number,
            DOKU_PAYOUT_BENEFICIARY_CITY=self.beneficiary_city,
        )
