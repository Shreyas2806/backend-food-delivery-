from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID


class RiderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    capacity: int = Field(ge=1)
    active_orders: int = Field(ge=0)
    is_available: bool
