from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database import get_db
from app.schemas.evaluation import EvaluationActorsRequest, EvaluationActorsResponse
from app.services.evaluation_service import create_evaluation_actors

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post("/actors", response_model=EvaluationActorsResponse)
def eval_actors(payload: EvaluationActorsRequest, db: Session = Depends(get_db)):
    if not settings.enable_eval_endpoints:
        raise HTTPException(status_code=404, detail="Evaluation endpoint is disabled")
    result = create_evaluation_actors(
        db=db,
        riders=payload.riders,
        restaurants=payload.restaurants,
        customers=payload.customers,
        near_lat=payload.near.lat,
        near_lng=payload.near.lng,
        rider_capacity=payload.rider_capacity,
    )
    return result
