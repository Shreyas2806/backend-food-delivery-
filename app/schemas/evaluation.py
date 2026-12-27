from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID


class NearLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class EvaluationActorsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    riders: int = Field(ge=0, le=1000)
    restaurants: int = Field(ge=0, le=1000)
    customers: int = Field(ge=0, le=3000)
    near: NearLocation
    rider_capacity: int = Field(default=2, ge=1, le=100)


class RiderActor(BaseModel):
    id: UUID
    token: str
    capacity: int


class RestaurantActor(BaseModel):
    id: UUID
    token: str


class CustomerActor(BaseModel):
    id: UUID
    token: str


class EvaluationActorsResponse(BaseModel):
    riders: list[RiderActor]
    restaurants: list[RestaurantActor]
    customers: list[CustomerActor]
