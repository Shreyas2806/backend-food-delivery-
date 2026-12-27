"""Phase 6 delivery offers, dispatch outbox, and order assigned_at

Revision ID: 20261225_0004
Revises: 20261225_0003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261225_0004"
down_revision = "20261225_0003"
branch_labels = None
depends_on = None

offer_status = postgresql.ENUM(
    "PENDING", "ACCEPTED", "REJECTED", "EXPIRED", "CANCELLED",
    name="offer_status",
    create_type=False,
)
outbox_status = postgresql.ENUM(
    "PENDING", "PROCESSING", "PUBLISHED", "FAILED",
    name="outbox_status",
    create_type=False,
)


def upgrade() -> None:
    offer_status.create(op.get_bind(), checkfirst=True)
    outbox_status.create(op.get_bind(), checkfirst=True)

    op.add_column("orders", sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "delivery_offers",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rider_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", offer_status, server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("distance_km", sa.Numeric(precision=8, scale=3), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("offered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("timezone('utc', now())"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("timezone('utc', now())"), nullable=False),
        sa.CheckConstraint("attempt_number >= 1", name="ck_delivery_offers_attempt_positive"),
        sa.CheckConstraint("distance_km >= 0", name="ck_delivery_offers_distance_nonnegative"),
        sa.CheckConstraint("expires_at > offered_at", name="ck_delivery_offers_expires_after_offered"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rider_id"], ["riders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "attempt_number", name="uq_delivery_offers_order_attempt"),
    )
    op.create_index("ix_delivery_offers_rider_status_expires", "delivery_offers", ["rider_id", "status", "expires_at"], unique=False)
    op.create_index("ix_delivery_offers_order_status", "delivery_offers", ["order_id", "status"], unique=False)
    op.create_index("ix_delivery_offers_status_expires", "delivery_offers", ["status", "expires_at"], unique=False)
    op.create_index("ix_delivery_offers_order_attempt", "delivery_offers", ["order_id", "attempt_number"], unique=False)
    op.create_index(
        "uq_pending_offer_per_order",
        "delivery_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "uq_accepted_offer_per_order",
        "delivery_offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACCEPTED'"),
    )

    op.create_table(
        "dispatch_outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("deduplication_key", sa.String(length=255), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", outbox_status, server_default=sa.text("'PENDING'"), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.text("timezone('utc', now())"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("timezone('utc', now())"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("deduplication_key"),
    )
    op.create_index(op.f("ix_dispatch_outbox_aggregate_id"), "dispatch_outbox", ["aggregate_id"], unique=False)
    op.create_index("ix_dispatch_outbox_status_next_attempt", "dispatch_outbox", ["status", "next_attempt_at"], unique=False)
    op.create_index("ix_dispatch_outbox_status_lease", "dispatch_outbox", ["status", "lease_expires_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_dispatch_outbox_status_lease", table_name="dispatch_outbox")
    op.drop_index("ix_dispatch_outbox_status_next_attempt", table_name="dispatch_outbox")
    op.drop_index(op.f("ix_dispatch_outbox_aggregate_id"), table_name="dispatch_outbox")
    op.drop_table("dispatch_outbox")
    op.drop_index("uq_accepted_offer_per_order", table_name="delivery_offers")
    op.drop_index("uq_pending_offer_per_order", table_name="delivery_offers")
    op.drop_index("ix_delivery_offers_order_attempt", table_name="delivery_offers")
    op.drop_index("ix_delivery_offers_status_expires", table_name="delivery_offers")
    op.drop_index("ix_delivery_offers_order_status", table_name="delivery_offers")
    op.drop_index("ix_delivery_offers_rider_status_expires", table_name="delivery_offers")
    op.drop_table("delivery_offers")
    op.drop_column("orders", "assigned_at")
    outbox_status.drop(op.get_bind(), checkfirst=True)
    offer_status.drop(op.get_bind(), checkfirst=True)
