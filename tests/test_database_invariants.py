from app.database import SessionLocal
from app.services.invariant_service import verify_invariants


def test_database_invariants_on_clean_test_state(test_database):
    with SessionLocal() as db:
        violations = verify_invariants(db)
    assert all(count == 0 for count in violations.values()), violations
