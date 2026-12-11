"""
Low-level HTTP client for DOKU: Checkout (Non-SNAP) and the KIRIMDOKU API
v2 (agentKey + AES signature).

Business errors come back with a JSON body; those bodies are returned to the
mapper. Only transport failures and unparseable bodies raise here.
"""

import logging
import uuid

import requests

from payment_aggregator.exceptions import ProviderAccessDenied, ProviderUnavailable
from payment_aggregator.providers.doku import signing
from payment_aggregator.utils import safe_response_preview

logger = logging.getLogger(__name__)


def new_request_id():
    """requestId: unique per request, at most 36 characters (a UUID)."""
    return str(uuid.uuid4())


class DokuClient:
    def __init__(self, config, session=None):
        self.config = config
        self.session = session or requests.Session()

    # --- transport ---------------------------------------------------------

    def _send(self, method, path, headers, body=None, base_url=None):
        url = (base_url or self.config.base_url) + path
        kwargs = {"timeout": self.config.timeout, "headers": headers}
        if body is not None:
            kwargs["data"] = body.encode("utf-8")
        try:
            response = self.session.request(method, url, **kwargs)
        except requests.RequestException as exc:
            logger.warning("DOKU %s %s failed: %s", method, path, exc)
            raise ProviderUnavailable("DOKU request failed") from exc
        try:
            data = response.json()
        except ValueError:
            data = None
        logger.info(
            "DOKU %s %s response: HTTP %s body=%r",
            method, path, response.status_code, safe_response_preview(response),
        )
        return response.status_code, data

    # --- Checkout (Non-SNAP) -------------------------------------------------

    def checkout_headers(self, target, body=None, now=None):
        self.config.require_checkout_credentials()
        request_id = str(uuid.uuid4())
        timestamp = signing.utc_timestamp(now)
        headers = {
            "Client-Id": self.config.client_id,
            "Request-Id": request_id,
            "Request-Timestamp": timestamp,
            "Signature": signing.checkout_signature(
                self.config.secret_key, self.config.client_id, request_id, timestamp, target, body
            ),
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        return headers

    def checkout_request(self, method, path, payload=None):
        """(HTTP status, JSON body or None). 5xx raise ProviderUnavailable."""
        body = signing.minify(payload) if payload is not None else None
        status, data = self._send(method, path, self.checkout_headers(path, body), body)
        if status >= 500:
            raise ProviderUnavailable("DOKU error (HTTP {})".format(status), raw=data)
        if status in (401, 403):
            raise ProviderAccessDenied("DOKU denied the request (HTTP {})".format(status), raw=data)
        return status, data

    # --- KIRIMDOKU API v2 --------------------------------------------------

    def kirimdoku_auth(self, request_id=None):
        """{"agentKey", "requestId", "signature"} for one request."""
        self.config.require_payout_credentials()
        request_id = request_id or new_request_id()
        return {
            "agentKey": self.config.payout_agent_key,
            "requestId": request_id,
            "signature": signing.kirimdoku_signature(
                self.config.payout_agent_key, request_id, self.config.payout_encryption_key
            ),
        }

    def kirimdoku_post(self, path, payload=None, auth_in_body=False):
        """JSON body carrying "status". ping / checkbalance take the auth
        fields in the body, the other endpoints as headers. HTTP 5xx, a
        non-JSON body or one without "status" raise ProviderUnavailable."""
        auth = self.kirimdoku_auth()
        headers = {"Content-Type": "application/json"}
        payload = dict(payload or {})
        if auth_in_body:
            payload.update(auth)
        else:
            headers.update(auth)
        status, data = self._send(
            "POST", path, headers, signing.minify(payload), base_url=self.config.payout_base_url
        )
        if not isinstance(data, dict) or "status" not in data:
            raise ProviderUnavailable("Unexpected KIRIMDOKU response (HTTP {})".format(status), raw=data)
        if status >= 500 and str(data.get("status")) != "0":
            raise ProviderUnavailable("KIRIMDOKU error (HTTP {})".format(status), raw=data)
        return data
