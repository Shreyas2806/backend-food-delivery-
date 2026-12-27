import hashlib
import hmac
import json
import time
import uuid

from fastapi.testclient import TestClient

from app.core.config import settings


def _sign(raw_body: bytes, timestamp: str, secret: str | None = None) -> str:
    sec = secret or settings.payment_webhook_secret
    signed = timestamp.encode("ascii") + b"." + raw_body
    sig = hmac.new(sec.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={sig}"


def test_signature_header_and_timestamp_validation(client: TestClient):
    payload = {
        "id": f"evt_{uuid.uuid4().hex[:8]}",
        "type": "payment.succeeded",
        "data": {"order_id": str(uuid.uuid4()), "amount": 500},
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    now = int(time.time())

    # 2. Missing X-Signature
    assert client.post("/api/payments/webhook", content=raw_body, headers={"Content-Type": "application/json"}).status_code == 401

    # 3. Incorrect signature
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={now},v1={'0'*64}"},
    ).status_code == 401

    # 4. Incorrect webhook secret
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(raw_body, str(now), "wrong_secret")},
    ).status_code == 401

    # 5. Missing timestamp
    sig_only = hmac.new(settings.payment_webhook_secret.encode("utf-8"), b"." + raw_body, hashlib.sha256).hexdigest()
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"v1={sig_only}"},
    ).status_code == 401

    # 6. Missing v1 signature
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={now}"},
    ).status_code == 401

    # 7. Malformed header
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": "invalid-header"},
    ).status_code == 401

    # 8. Invalid timestamp (non-numeric & milliseconds)
    for bad_ts in ("abc", str(now * 1000)):
        assert client.post(
            "/api/payments/webhook",
            content=raw_body,
            headers={"Content-Type": "application/json", "X-Signature": _sign(raw_body, bad_ts)},
        ).status_code == 401

    # 9. Expired timestamp
    expired_ts = str(now - settings.payment_webhook_tolerance_seconds - 10)
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(raw_body, expired_ts)},
    ).status_code == 401

    # 10. Future timestamp outside tolerance
    future_ts = str(now + settings.payment_webhook_tolerance_seconds + 10)
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(raw_body, future_ts)},
    ).status_code == 401

    # 11. Timestamp within tolerance accepted (reaches order lookup -> 404, not 401)
    within_ts = str(now - 10)
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": _sign(raw_body, within_ts)},
    ).status_code == 404

    # 12 & 13. Modified body & whitespace modification invalidate original signature
    valid_sig = _sign(raw_body, str(now))
    modified_body = json.dumps({**payload, "data": {**payload["data"], "amount": 100}}, separators=(",", ":")).encode("utf-8")
    whitespace_body = json.dumps(payload, indent=2).encode("utf-8")
    assert client.post(
        "/api/payments/webhook",
        content=modified_body,
        headers={"Content-Type": "application/json", "X-Signature": valid_sig},
    ).status_code == 401
    assert client.post(
        "/api/payments/webhook",
        content=whitespace_body,
        headers={"Content-Type": "application/json", "X-Signature": valid_sig},
    ).status_code == 401

    # 14. Invalid hexadecimal signature
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={now},v1={'z'*64}"},
    ).status_code == 401

    # 15. Duplicate ambiguous signature fields
    sig_hex = valid_sig.split("v1=")[1]
    assert client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={now},t={now},v1={sig_hex}"},
    ).status_code == 401
