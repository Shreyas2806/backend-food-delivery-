import argparse
import getpass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.security import hash_password, normalize_email
from app.database import SessionLocal
from app.models.user import User, UserRole


def bootstrap_admin(name: str, email: str, password: str) -> None:
    db = SessionLocal()
    try:
        normalized = normalize_email(email)
        existing = db.scalar(select(User).where(User.email == normalized))
        if existing:
            raise SystemExit("An account with this email already exists")
        db.add(
            User(
                name=name,
                email=normalized,
                password_hash=hash_password(password),
                role=UserRole.ADMIN,
                is_active=True,
            )
        )
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise SystemExit("Admin creation conflict") from exc
        print("Admin account created")
    finally:
        db.close()


def replay_dispatch(order_id: UUID) -> None:
    """Recreate an event from trusted order state, never from a dead-letter body."""
    from app.models import DeliveryOffer, DispatchOutbox, OfferStatus, OutboxStatus
    from app.services.dispatch_locks import lock_order
    from app.services.dispatch_service import eligible
    from app.services.outbox_service import enqueue_dispatch_outbox_event

    with SessionLocal() as db:
        if not eligible(lock_order(db, order_id)):
            raise SystemExit("Only paid, unassigned READY orders can be replayed")
        if db.scalar(select(DeliveryOffer.id).where(
            DeliveryOffer.order_id == order_id,
            DeliveryOffer.status.in_([OfferStatus.PENDING, OfferStatus.ACCEPTED]),
        )):
            raise SystemExit("A pending or accepted offer already exists")
        if db.scalar(select(DispatchOutbox.id).where(
            DispatchOutbox.aggregate_id == order_id,
            DispatchOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.PROCESSING]),
        )):
            raise SystemExit("Dispatch already queued")
        enqueue_dispatch_outbox_event(db, order_id=order_id, event_type="ORDER_REPLAY")
        db.commit()
    print(f"Dispatch queued for {order_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Tomato backend administration")
    subparsers = parser.add_subparsers(dest="command", required=True)
    admin = subparsers.add_parser("bootstrap-admin")
    admin.add_argument("--name", required=True)
    admin.add_argument("--email", required=True)
    replay = subparsers.add_parser("replay-dispatch")
    replay.add_argument("order_id", type=UUID)
    args = parser.parse_args()
    if args.command == "replay-dispatch":
        replay_dispatch(args.order_id)
    if args.command == "bootstrap-admin":
        password = getpass.getpass("Admin password: ")
        bootstrap_admin(args.name, args.email, password)


if __name__ == "__main__":
    main()
