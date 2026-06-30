from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class HotspotResponse(BaseModel):
    id: int
    device_id: str
    confidence_score: float
    detected_at: datetime
    longitude: Optional[float] = None
    latitude: Optional[float] = None
    snapshot_url: Optional[str] = None
    satellite: Optional[str] = None
    source: Optional[str] = None
    frp: Optional[float] = None

    model_config = {"from_attributes": True}
