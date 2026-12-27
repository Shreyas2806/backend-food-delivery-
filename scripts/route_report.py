"""Read-only reconstruction for a fresh, isolated 300-order benchmark."""
from collections import Counter
from sqlalchemy import select, text

from app.database import SessionLocal
from app.models import Order, Restaurant, DeliveryOffer, OfferStatus
from app.services.bonus_features import geographical_zone
from app.services.dispatch_ranking import shared_route
from app.services.geo_service import haversine_km


def measure():
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        orders = list(db.scalars(select(Order.id).order_by(Order.created_at).limit(300)))
        rows = db.execute(select(DeliveryOffer, Order, Restaurant)
                          .join_from(DeliveryOffer, Order, DeliveryOffer.order_id == Order.id)
                          .join(Restaurant, Order.restaurant_id == Restaurant.id)
                          .where(Order.id.in_(orders)).order_by(DeliveryOffer.offered_at)).all()
        active, counts = {}, Counter()
        distance = saving = extra = 0
        for offer, order, kitchen in rows:
            if offer.status == OfferStatus.ACCEPTED:
                distance += haversine_km(kitchen.latitude, kitchen.longitude, order.delivery_latitude,
                                        order.delivery_longitude)
            partner = active.get(offer.rider_id)
            if partner:
                prev, job, shop = partner
                end = job.picked_up_at if prev.status == OfferStatus.ACCEPTED else prev.rejected_at or prev.expires_at
                if end and end > offer.offered_at:
                    counts["overlaps"] += 1
                    plan = shared_route(job, order, shop, kitchen,
                                        (offer.offered_at-order.ready_at).total_seconds()/60)
                    if plan and plan[0] > 0:
                        counts["compatible"] += 1
                        if prev.status == offer.status == OfferStatus.ACCEPTED:
                            counts["accepted_pairs"] += 1
                            saving += plan[1]
                            extra += plan[2]
            active[offer.rider_id] = offer, order, kitchen
        print(dict(counts), "separate_km", distance, "potential_saving_km", saving, "extra_min", extra)


if __name__ == "__main__":
    measure()
