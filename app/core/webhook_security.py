import hashlib
import hmac
import string
import time

from app.core.exceptions import (
    InvalidSignatureError,
    InvalidSignatureFormatError,
    InvalidTimestampError,
    MissingSignatureError,
    WebhookExpiredError,
)

MAX_WEBHOOK_BODY_BYTES = 65_536
_HEX_CHARS = set(string.hexdigits)


def parse_signature_header(header_value: str | None) -> tuple[str, int, str]:
    if header_value is None or not header_value.strip():
        raise MissingSignatureError()

    parts = [part.strip() for part in header_value.split(",")]
    if not parts or any("=" not in part for part in parts):
        raise InvalidSignatureFormatError()

    parsed: dict[str, str] = {}
    for part in parts:
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key not in {"t", "v1"} or not value:
            raise InvalidSignatureFormatError()
        if key in parsed:
            raise InvalidSignatureFormatError("Duplicate signature header fields are not allowed")
        parsed[key] = value

    if "t" not in parsed or "v1" not in parsed:
        raise InvalidSignatureFormatError()

    timestamp_str = parsed["t"]
    if not timestamp_str.isascii() or not timestamp_str.isdigit():
        raise InvalidTimestampError()

    timestamp_int = int(timestamp_str)
    # Reject millisecond timestamps or unreasonable values
    if timestamp_int <= 0 or timestamp_int > 9_999_999_999:
        raise InvalidTimestampError()

    signature_hex = parsed["v1"]
    if len(signature_hex) != 64 or not all(ch in _HEX_CHARS for ch in signature_hex):
        raise InvalidSignatureError()

    return timestamp_str, timestamp_int, signature_hex.lower()


def verify_webhook_signature(
    raw_body: bytes,
    timestamp: str,
    received_signature: str,
    secret: str,
) -> bool:
    signed_payload = timestamp.encode("ascii") + b"." + raw_body
    expected_signature = hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_signature, received_signature.lower())


def validate_webhook_timestamp(
    event_timestamp: int,
    tolerance_seconds: int,
    now_timestamp: int | None = None,
) -> None:
    current = int(time.time()) if now_timestamp is None else now_timestamp
    if abs(current - event_timestamp) > tolerance_seconds:
        raise WebhookExpiredError()


def compute_payload_hash(raw_body: bytes) -> str:
    return hashlib.sha256(raw_body).hexdigest()
