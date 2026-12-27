"""Probe only the isolated test stack. Dependency restarts are external to this process."""
import sys
import time
from collections import Counter

import httpx
from sqlalchemy import text

from app.database import SessionLocal, engine
from app.services.invariant_service import verify_invariants


def check():
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        violations = verify_invariants(db)
        print(violations, db.execute(text("SELECT status,count(*) FROM orders GROUP BY status")).all())
        assert not any(violations.values())


def probe(host, mode):
    counts = Counter()
    with httpx.Client(base_url=host, timeout=5) as http:
        if mode == "gps":
            rider = http.post("/api/eval/actors", json=dict(riders=1, restaurants=0, customers=0,
                              near=dict(lat=15, lng=78))).json()["riders"][0]
        end = time.monotonic() + 50
        while time.monotonic() < end:
            try:
                if mode == "gps":
                    response = http.post(f"/api/riders/{rider['id']}/location",
                        headers={"Authorization": "Bearer " + rider["token"]},
                        json=dict(lat=15+len(counts)*.001, lng=78))
                else:
                    response = http.get("/ready")
                counts[response.status_code] += 1
            except httpx.HTTPError:
                counts["unreachable"] += 1
            time.sleep(.35)
        print(mode, counts, "final_readiness", http.get("/ready").status_code)
    check()


if __name__ == "__main__":
    assert (engine.url.host, engine.url.database) == ("test-db", "tomato_test")
    if sys.argv[1] == "check":
        check()
    else:
        assert sys.argv[2] == "http://tb729web:8000"
        probe(sys.argv[2], sys.argv[1])
