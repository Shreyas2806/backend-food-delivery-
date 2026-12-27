import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, Numeric, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.rider import Rider


class OfferStatus(str, enum.Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DeliveryOffer(Base):
    __tablename__ = "delivery_offers"
    __table_args__ = (
        CheckConstraint("attempt_number >= 1", name="ck_delivery_offers_attempt_positive"),
        CheckConstraint("distance_km >= 0", name="ck_delivery_offers_distance_nonnegative"),
        CheckConstraint("expires_at > offered_at", name="ck_delivery_offers_expires_after_offered"),
        UniqueConstraint("order_id", "attempt_number", name="uq_delivery_offers_order_attempt"),
        Index("ix_delivery_offers_rider_status_expires", "rider_id", "status", "expires_at"),
        Index("ix_delivery_offers_order_status", "order_id", "status"),
        Index("ix_delivery_offers_status_expires", "status", "expires_at"),
        Index("ix_delivery_offers_order_attempt", "order_id", "attempt_number"),
        Index(
            "uq_pending_offer_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "uq_accepted_offer_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'ACCEPTED'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="CASCADE"), nullable=False
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("riders.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, name="offer_status", native_enum=True, validate_strings=True),
        nullable=False,
        default=OfferStatus.PENDING,
        server_default=text("'PENDING'"),
    )
    distance_km: Mapped[Decimal] = mapped_column(Numeric(8, 3), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    offered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("timezone('utc', now())")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=text("timezone('utc', now())"),
    )

    order: Mapped["Order"] = relationship("Order", back_populates="offers")
    rider: Mapped["Rider"] = relationship("Rider")
