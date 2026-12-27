import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Boolean, UniqueConstraint, CheckConstraint, ForeignKey, Integer, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Rider(Base):
    __tablename__ = "riders"
    __table_args__ = (
        UniqueConstraint("user_id"),
        CheckConstraint("capacity >= 1", name="ck_riders_capacity_positive"),
        CheckConstraint("active_orders >= 0", name="ck_riders_active_orders_nonnegative"),
        CheckConstraint("active_orders <= capacity", name="ck_riders_active_orders_capacity"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=2, server_default=text("2"))
    active_orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    is_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), server_default=text("timezone('utc', now())"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), server_default=text("timezone('utc', now())"))

    user = relationship("User", back_populates="rider")
