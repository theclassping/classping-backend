"""
DOKU signatures.

Checkout and its notifications (Non-SNAP, HMAC-SHA256 with the Secret Key):

    Client-Id:{id}\\nRequest-Id:{id}\\nRequest-Timestamp:{ts}\\nRequest-Target:{path}
    [\\nDigest:{base64(sha256(body))}]          (POST only)
    Signature = "HMACSHA256=" + base64(hmac_sha256(secret, components))

  Request-Target is the DOKU path we call, or, for a notification, the path
  of OUR notification URL. Request-Timestamp is UTC ("...Z").

KIRIMDOKU API v2 (payout), requests and refund notifications:

    signature = base64(AES_ECB_PKCS5(encryptionKey, agentKey + requestId))

  encryptionKey is the 16-character key KIRIMDOKU gives the agent (AES-128);
  Java's plain "AES" cipher is AES/ECB/PKCS5Padding. The body is not signed.
"""

import base64
import datetime
import hashlib
import hmac
import json

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

HMAC_PREFIX = "HMACSHA256="


def _to_bytes(value):
    return value if isinstance(value, bytes) else value.encode("utf-8")


def minify(payload):
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


# --- Checkout (Non-SNAP) ----------------------------------------------------


def utc_timestamp(now=None):
    """Request-Timestamp: ISO 8601 UTC, e.g. 2026-11-15T03:00:00Z."""
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(datetime.timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(body):
    return base64.b64encode(hashlib.sha256(_to_bytes(body)).digest()).decode("ascii")


def checkout_components(client_id, request_id, timestamp, target, body=None):
    parts = [
        "Client-Id:" + client_id,
        "Request-Id:" + request_id,
        "Request-Timestamp:" + timestamp,
        "Request-Target:" + target,
    ]
    if body is not None:
        parts.append("Digest:" + digest(body))
    return "\n".join(parts)


def checkout_signature(secret_key, client_id, request_id, timestamp, target, body=None):
    """``body`` None for GET (no Digest component)."""
    components = checkout_components(client_id, request_id, timestamp, target, body)
    mac = hmac.new(_to_bytes(secret_key), components.encode("utf-8"), hashlib.sha256).digest()
    return HMAC_PREFIX + base64.b64encode(mac).decode("ascii")


def verify_checkout_signature(secret_key, headers, targets, raw_body):
    """True when headers["signature"] signs the raw body for one of
    ``targets`` (the notification URL paths). ``headers`` keys are lowercase."""
    signature = headers.get("signature") or ""
    client_id = headers.get("client-id") or ""
    request_id = headers.get("request-id") or ""
    timestamp = headers.get("request-timestamp") or ""
    if not (signature and client_id and request_id and timestamp):
        return False
    return any(
        hmac.compare_digest(
            checkout_signature(secret_key, client_id, request_id, timestamp, target, raw_body), signature
        )
        for target in dict.fromkeys(t for t in targets if t)
    )


# --- KIRIMDOKU API v2 -------------------------------------------------------


def kirimdoku_signature(agent_key, request_id, encryption_key):
    key = _to_bytes(encryption_key)
    if len(key) not in (16, 24, 32):
        raise ValueError("KIRIMDOKU encryption key must be 16, 24 or 32 bytes")
    padder = sym_padding.PKCS7(algorithms.AES.block_size).padder()
    data = padder.update(_to_bytes(agent_key + request_id)) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")


def verify_kirimdoku_signature(agent_key, request_id, encryption_key, signature):
    if not (agent_key and request_id and signature):
        return False
    try:
        expected = kirimdoku_signature(agent_key, request_id, encryption_key)
    except ValueError:
        return False
    return hmac.compare_digest(expected, signature)
