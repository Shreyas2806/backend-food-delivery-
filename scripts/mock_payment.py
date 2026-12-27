import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx


def _load_webhook_secret() -> str:
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "").strip()
    if secret:
        return secret
    env_path = Path(".env")
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("PAYMENT_WEBHOOK_SECRET="):
                value = stripped.split("=", 1)[1].strip().strip('"').strip("'")
                if value:
                    return value
    raise SystemExit("PAYMENT_WEBHOOK_SECRET environment variable is required")


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate a signed payment.succeeded webhook for Tomato")
    parser.add_argument("--order-id", required=True, help="Target order UUID")
    parser.add_argument("--amount", required=True, help="Payment amount matching order total")
    parser.add_argument("--event-id", default=None, help="Optional custom event ID for replay testing")
    parser.add_argument("--base-url", default="http://localhost:8000", help="Tomato API base URL")
    args = parser.parse_args()

    try:
        order_uuid = str(uuid.UUID(args.order_id))
    except ValueError as exc:
        raise SystemExit(f"Invalid order UUID: {args.order_id}") from exc

    try:
        amount = float(Decimal(args.amount))
    except (InvalidOperation, ValueError) as exc:
        raise SystemExit(f"Invalid amount: {args.amount}") from exc

    secret = _load_webhook_secret()
    event_id = args.event_id or f"evt_{uuid.uuid4().hex[:12]}"
    payload = {
        "id": event_id,
        "type": "payment.succeeded",
        "data": {
            "order_id": order_uuid,
            "amount": amount,
        },
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    signed_payload = timestamp.encode("ascii") + b"." + raw_body
    signature = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()

    url = f"{args.base_url.rstrip('/')}/api/payments/webhook"
    headers = {
        "Content-Type": "application/json",
        "X-Signature": f"t={timestamp},v1={signature}",
    }

    try:
        response = httpx.post(url, content=raw_body, headers=headers, timeout=10.0)
    except httpx.RequestError as exc:
        print(f"Connection failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"HTTP {response.status_code}")
    try:
        print(json.dumps(response.json(), indent=2))
    except ValueError:
        print(response.text)


if __name__ == "__main__":
    main()
