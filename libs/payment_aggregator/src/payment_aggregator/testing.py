"""
Test helpers for applications using payment_aggregator: run a real provider
against canned HTTP responses, and sign / verify with throwaway RSA keys.
"""

import json
from functools import lru_cache

from cryptography.hazmat.primitives.asymmetric import rsa


@lru_cache(maxsize=None)
def key_pair(name):
    """Cached RSA key pairs: 'merchant' (our side) and one per provider (theirs)."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=None):
        self.status_code = status_code
        self._body = body
        self._text = text
        self.headers = {"Content-Type": "application/json" if body is not None else "text/plain"}

    @property
    def text(self):
        if self._text is not None:
            return self._text
        if self._body is not None:
            return json.dumps(self._body)
        return ""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Records requests and returns queued responses (or raises queued errors)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, timeout=None, **kwargs):
        self.calls.append({"method": method, "url": url, "timeout": timeout, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def last_json(self):
        return json.loads(self.calls[-1]["data"].decode("utf-8"))


# --- DANA -------------------------------------------------------------------

DANA_PARTNER_ID = "dana-partner-test"


def make_dana_config(**overrides):
    from payment_aggregator.providers.dana.config import DanaConfig

    values = dict(
        base_url="https://api.sandbox.dana.id",
        merchant_id="216620000000000000000",
        client_id=DANA_PARTNER_ID,
        channel_id="95221",
        private_key="unused",
        public_key="unused",
        notify_url="https://api.example.com/api/webhooks/payment/",
        return_url="https://app.example.com/payment/finish",
        mcc="8211",
        payout_phone="6281234567890",
    )
    values.update(overrides)
    return DanaConfig(**values)


def make_dana_provider(*responses, channel_fees=None, disbursement_fee=None, **config_overrides):
    """A real DanaProvider talking to a FakeSession; signs with key_pair("merchant")
    and trusts notifications signed with key_pair("dana")."""
    from payment_aggregator.providers.dana.provider import DanaProvider

    session = FakeSession(*responses)
    provider = DanaProvider(
        config=make_dana_config(**config_overrides),
        channel_fees=channel_fees,
        disbursement_fee=disbursement_fee,
        session=session,
    )
    provider._private_key = key_pair("merchant")[0]
    provider._public_key = key_pair("dana")[1]
    return provider, session


def dana_notify_headers(path, raw_body, x_timestamp="2026-11-12T10:30:00+07:00"):
    """Headers DANA would send: signature with key_pair("dana") over ``path``."""
    from payment_aggregator.providers.dana import signing

    minified = signing.body_forms(raw_body)[-1]
    return {
        "X-TIMESTAMP": x_timestamp,
        "X-SIGNATURE": signing.sign("POST", path, minified, x_timestamp, key_pair("dana")[0]),
        "X-PARTNER-ID": "dana",
        "X-EXTERNAL-ID": "ext-1",
        "CHANNEL-ID": "95221",
    }


# --- DOKU -------------------------------------------------------------------

DOKU_CLIENT_ID = "BRN-0000-0000000000001"
DOKU_SECRET_KEY = "SK-doku-test-secret"
DOKU_AGENT_KEY = "A00001"
DOKU_ENCRYPTION_KEY = "testkey012345678"  # 16 characters (AES-128)


def make_doku_config(**overrides):
    from payment_aggregator.providers.doku.config import DokuConfig

    values = dict(
        base_url="https://api-sandbox.doku.com",
        client_id=DOKU_CLIENT_ID,
        secret_key=DOKU_SECRET_KEY,
        notify_url="https://api.example.com/api/webhooks/payment/",
        return_url="https://app.example.com/payment/finish",
        payout_base_url="https://staging.doku.com/apikirimdoku",
        payout_agent_key=DOKU_AGENT_KEY,
        payout_encryption_key=DOKU_ENCRYPTION_KEY,
        sender_first_name="Classping",
        sender_last_name="Indonesia",
        sender_phone="6281200000000",
        sender_birth_date="1990-01-01",
        sender_id_number="3171000000000001",
    )
    values.update(overrides)
    return DokuConfig(**values)


def make_doku_provider(*responses, channel_fees=None, channel_flat_fees=None, disbursement_fee=None, now=None, **config_overrides):
    """A real DokuProvider talking to a FakeSession."""
    from payment_aggregator.providers.doku.provider import DokuProvider

    session = FakeSession(*responses)
    provider = DokuProvider(
        config=make_doku_config(**config_overrides),
        channel_fees=channel_fees,
        channel_flat_fees=channel_flat_fees,
        disbursement_fee=disbursement_fee,
        session=session,
        now=now,
    )
    return provider, session


def doku_notify_headers(path, raw_body, client_id=DOKU_CLIENT_ID, secret_key=DOKU_SECRET_KEY,
                        request_id="notif-1", timestamp="2026-11-15T03:00:00Z"):
    """Headers DOKU would send with a Checkout notification to ``path``."""
    from payment_aggregator.providers.doku import signing

    return {
        "Client-Id": client_id,
        "Request-Id": request_id,
        "Request-Timestamp": timestamp,
        "Signature": signing.checkout_signature(secret_key, client_id, request_id, timestamp, path, raw_body),
    }


def kirimdoku_notify_headers(request_id="notif-1", agent_key=DOKU_AGENT_KEY, encryption_key=DOKU_ENCRYPTION_KEY):
    """Headers KIRIMDOKU sends with a refund notification."""
    from payment_aggregator.providers.doku import signing

    return {
        "Content-Type": "application/json",
        "requestId": request_id,
        "agentKey": agent_key,
        "signature": signing.kirimdoku_signature(agent_key, request_id, encryption_key),
    }
