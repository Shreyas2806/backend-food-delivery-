import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.database import SessionLocal
from app.models.menu_item import MenuItem
from app.models.order import PaymentStatus
from app.models.payment import Payment
from app.models.restaurant import Restaurant
from app.models.user import User, UserRole


def _sign_and_send(client: TestClient, payload: dict):
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(
        settings.payment_webhook_secret.encode("utf-8"),
        ts.encode("ascii") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/api/payments/webhook",
        content=raw_body,
        headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
    )


def _create_test_order(client: TestClient, price: Decimal = Decimal("250.00"), qty: int = 2) -> tuple[str, str]:
    db = SessionLocal()
    try:
        uid = uuid.uuid4().hex[:8]
        cust = User(name="PC", email=f"pay-c-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.CUSTOMER)
        owner = User(name="PO", email=f"pay-o-{uid}@example.com", password_hash=hash_password("StrongPassword123"), role=UserRole.RESTAURANT)
        db.add_all([cust, owner])
        db.flush()
        rest = Restaurant(user_id=owner.id, name=f"PayRest {uid}", latitude=12.9716, longitude=77.5946, is_active=True)
        db.add(rest)
        db.flush()
        item = MenuItem(restaurant_id=rest.id, name="Biryani", price=price, is_available=True)
        db.add(item)
        db.commit()
        cust_token = create_access_token(cust.id, UserRole.CUSTOMER.value)
        rest_id, item_id = rest.id, item.id
    finally:
        db.close()

    resp = client.post(
        "/api/orders",
        headers={"Authorization": f"Bearer {cust_token}", "Idempotency-Key": f"pay-{uuid.uuid4().hex}"},
        json={
            "restaurant_id": str(rest_id),
            "items": [{"menu_item_id": str(item_id), "quantity": qty}],
            "delivery_location": {"lat": 12.9716, "lng": 77.5946},
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"], cust_token


def test_payment_validation_and_amount_checks(client: TestClient):
    order_id, _ = _create_test_order(client, Decimal("250.00"), 2)  # total = 500.00

    # 17. Nonexistent order
    assert _sign_and_send(client, {"id": f"evt_{uuid.uuid4().hex[:8]}", "type": "payment.succeeded", "data": {"order_id": str(uuid.uuid4()), "amount": 500}}).status_code == 404

    # 18-21. Negative, zero, underpayment, overpayment
    assert _sign_and_send(client, {"id": "evt_neg", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": -10}}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_zero", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 0}}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_under", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 100}}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_over", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 700}}).status_code == 400

    # 22-26, 28-30. Invalid UUID, unsupported event, empty event id, missing data, bad precision
    assert _sign_and_send(client, {"id": "evt_bad_uuid", "type": "payment.succeeded", "data": {"order_id": "not-a-uuid", "amount": 500}}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_unsup", "type": "payment.failed", "data": {"order_id": order_id, "amount": 500}}).status_code == 400
    assert _sign_and_send(client, {"id": "", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 500}}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_nodata", "type": "payment.succeeded"}).status_code == 400
    assert _sign_and_send(client, {"id": "evt_prec", "type": "payment.succeeded", "data": {"order_id": order_id, "amount": 500.123}}).status_code == 400

    # 27. Malformed JSON
    bad_json = b"{not-valid-json"
    ts = str(int(time.time()))
    sig = hmac.new(settings.payment_webhook_secret.encode("utf-8"), ts.encode("ascii") + b"." + bad_json, hashlib.sha256).hexdigest()
    assert client.post(
        "/api/payments/webhook",
        content=bad_json,
        headers={"Content-Type": "application/json", "X-Signature": f"t={ts},v1={sig}"},
    ).status_code == 400


def test_payment_idempotency_and_replay_protection(client: TestClient):
    order1_id, _ = _create_test_order(client, Decimal("275.00"), 2)  # 550.00
    order2_id, _ = _create_test_order(client, Decimal("275.00"), 2)  # 550.00

    evt_id = f"evt_{uuid.uuid4().hex[:10]}"
    payload = {"id": evt_id, "type": "payment.succeeded", "data": {"order_id": order1_id, "amount": 550}}

    # 16. Valid payment succeeds
    ok = _sign_and_send(client, payload)
    assert ok.status_code == 200
    assert ok.json()["payment_status"] == "SUCCEEDED"
    assert ok.json()["amount"] == 550.0

    # 31, 35, 38, 39. Duplicate event ID rejected (409) and preserves paid_at/amount
    db = SessionLocal()
    try:
        p_before = db.query(Payment).filter_by(event_id=evt_id).one()
        paid_at_before = p_before.paid_at
    finally:
        db.close()

    replay = _sign_and_send(client, payload)
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "PAYMENT_EVENT_REPLAYED"

    # 32. Same event ID with modified amount rejected
    mod_amt = _sign_and_send(client, {"id": evt_id, "type": "payment.succeeded", "data": {"order_id": order1_id, "amount": 551}})
    assert mod_amt.status_code == 409
    assert mod_amt.json()["error"]["code"] == "PAYMENT_EVENT_CONFLICT"

    # 33. Same event ID for different order rejected
    diff_order = _sign_and_send(client, {"id": evt_id, "type": "payment.succeeded", "data": {"order_id": order2_id, "amount": 550}})
    assert diff_order.status_code == 409
    assert diff_order.json()["error"]["code"] == "PAYMENT_EVENT_CONFLICT"

    # 34, 40. Different event ID for same already-paid order rejected
    other_evt = _sign_and_send(client, {"id": f"evt_{uuid.uuid4().hex[:10]}", "type": "payment.succeeded", "data": {"order_id": order1_id, "amount": 550}})
    assert other_evt.status_code == 409
    assert other_evt.json()["error"]["code"] == "PAYMENT_ALREADY_PROCESSED"

    db = SessionLocal()
    try:
        payments = db.query(Payment).filter_by(order_id=uuid.UUID(order1_id), status=PaymentStatus.SUCCEEDED).all()
        assert len(payments) == 1
        assert payments[0].paid_at == paid_at_before
        assert payments[0].amount == Decimal("550.00")
    finally:
        db.close()
