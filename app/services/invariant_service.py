"""Read-only database invariant checks for integration and load verification."""

from sqlalchemy import text
from sqlalchemy.orm import Session


INVARIANT_QUERIES = {
    "multiple_active_assignments": """
        SELECT count(*) FROM (
            SELECT o.id FROM orders o JOIN delivery_offers f ON f.order_id=o.id
            WHERE o.status IN ('READY','PICKED_UP') AND f.status='ACCEPTED'
            GROUP BY o.id HAVING count(*)>1
        ) duplicates
    """,
    "rider_capacity_violations": """
        SELECT count(*) FROM riders
        WHERE active_orders < 0 OR active_orders > capacity
    """,
    "rider_active_count_mismatch": """
        SELECT count(*) FROM (
          SELECT r.id,
                 r.active_orders,
                 count(o.id) FILTER (
                   WHERE o.status IN ('READY', 'PICKED_UP')
                 ) AS actual
          FROM riders r
          LEFT JOIN orders o ON o.rider_id = r.id
          GROUP BY r.id, r.active_orders
          HAVING r.active_orders <> count(o.id) FILTER (
                   WHERE o.status IN ('READY', 'PICKED_UP')
                 )
        ) mismatches
    """,
    "terminal_orders_with_assignments": """
        SELECT count(*) FROM orders
        WHERE (status='CANCELLED' AND rider_id IS NOT NULL)
           OR (status IN ('DELIVERED','CANCELLED') AND EXISTS (
               SELECT FROM delivery_offers f WHERE f.order_id=orders.id AND f.status='PENDING'))
    """,
    "duplicate_accepted_offers": """
        SELECT count(*) FROM (
          SELECT order_id
          FROM delivery_offers
          WHERE status = 'ACCEPTED'
          GROUP BY order_id
          HAVING count(*) > 1
        ) duplicates
    """,
    "expired_offers_with_assignments": """
        SELECT count(*) FROM delivery_offers f
        JOIN orders o ON o.id = f.order_id
        WHERE (f.status='EXPIRED' AND f.accepted_at IS NOT NULL)
           OR (f.status='ACCEPTED' AND (f.accepted_at IS NULL OR f.accepted_at>=f.expires_at
               OR f.rider_id IS DISTINCT FROM o.rider_id))
    """,
    "negative_or_duplicate_payment_effects": """
        SELECT count(*) FROM (
          SELECT order_id FROM payments GROUP BY order_id
          HAVING count(*) FILTER (WHERE status='SUCCEEDED') > 1 OR min(amount)<=0
        ) duplicates
    """,
    "orphaned_status_history": """
        SELECT count(*) FROM order_status_history h
        LEFT JOIN orders o ON o.id = h.order_id
        WHERE o.id IS NULL
    """,
    "orphaned_offers": """
        SELECT count(*) FROM delivery_offers f
        LEFT JOIN orders o ON o.id = f.order_id
        LEFT JOIN riders r ON r.id = f.rider_id
        WHERE o.id IS NULL OR r.id IS NULL
    """,
    "duplicate_idempotency_orders": """
        SELECT count(*) FROM (
          SELECT customer_id, idempotency_key
          FROM orders
          GROUP BY customer_id, idempotency_key
          HAVING count(*) > 1
        ) duplicates
    """,
    "invalid_status_history_sequence": """
        WITH transitions AS (
          SELECT order_id, previous_status, new_status,
                 lag(new_status) OVER (
                   PARTITION BY order_id ORDER BY changed_at, id
                 ) AS prior_recorded_status
          FROM order_status_history
        )
        SELECT count(*) FROM transitions
        WHERE previous_status IS DISTINCT FROM prior_recorded_status
           OR NOT (CASE coalesce(previous_status::text,'START')
              WHEN 'START' THEN new_status='PLACED'
              WHEN 'PLACED' THEN new_status IN ('ACCEPTED','CANCELLED')
              WHEN 'ACCEPTED' THEN new_status IN ('READY','CANCELLED')
              WHEN 'READY' THEN new_status='PICKED_UP'
              WHEN 'PICKED_UP' THEN new_status='DELIVERED' ELSE false END)
    """,
}


def verify_invariants(db: Session) -> dict[str, int]:
    """Return sanitized counts of invariant violations; never mutate data."""
    return {
        name: int(db.execute(text(query)).scalar_one())
        for name, query in INVARIANT_QUERIES.items()
    }
