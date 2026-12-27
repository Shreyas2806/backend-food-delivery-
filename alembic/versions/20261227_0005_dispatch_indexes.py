"""Index waiting orders and dispatch retry history without changing order data."""
from alembic import op
import sqlalchemy as sa

revision = "20261227_0005"
down_revision = "20261225_0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_orders_waiting_dispatch", "orders", ["ready_at", "created_at", "id"],
                    postgresql_where=sa.text("status = 'READY' AND rider_id IS NULL AND payment_status = 'SUCCEEDED'"))
    op.create_index("ix_dispatch_outbox_order_created", "dispatch_outbox", ["aggregate_id", "created_at"])


def downgrade():
    op.drop_index("ix_dispatch_outbox_order_created", table_name="dispatch_outbox")
    op.drop_index("ix_orders_waiting_dispatch", table_name="orders")
