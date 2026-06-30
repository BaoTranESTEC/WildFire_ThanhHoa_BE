from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

ValidStatus = Literal["uncontrolled", "containing", "controlled"]
ValidPriority = Literal["low", "medium", "high", "critical"]


class IncidentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    status: ValidStatus = "uncontrolled"
    priority: ValidPriority = "medium"
    burn_area_acres: float = Field(default=0.0, ge=0)
    description: Optional[str] = None
    source_hotspot_id: Optional[int] = None
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    incident_code: Optional[str] = None


class IncidentUpdate(BaseModel):
    status: Optional[ValidStatus] = None
    priority: Optional[ValidPriority] = None
    burn_area_acres: Optional[float] = Field(default=None, ge=0)
    description: Optional[str] = None


class IncidentResponse(BaseModel):
    id: int
    incident_code: str
    title: str
    status: str
    priority: str
    burn_area_acres: float
    description: Optional[str] = None
    source_hotspot_id: Optional[int] = None
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
