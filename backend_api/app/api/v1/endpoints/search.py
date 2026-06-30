from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.database import get_db_session
from app.db.models import User
from app.middleware.auth import get_current_user

router = APIRouter(prefix="/search", tags=["search"])

_HOTSPOT_COLS = """
    id, device_id, confidence_score, detected_at,
    ST_X(geom) AS longitude, ST_Y(geom) AS latitude,
    snapshot_url
"""

_INCIDENT_COLS = """
    id, incident_code, title, status, priority,
    burn_area_acres, description, created_at
"""


@router.get("/")
def search(
    q: Optional[str] = Query(None),
    type: Optional[str] = Query(None, description="hotspot | incident"),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    min_confidence: Optional[float] = Query(None, ge=0, le=100),
    priority: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    hotspots: list = []
    incidents: list = []

    if type != "incident":
        wheres: list[str] = []
        params: dict = {}
        if q:
            wheres.append("device_id ILIKE :q")
            params["q"] = f"%{q}%"
        if date_from:
            wheres.append("detected_at >= :date_from")
            params["date_from"] = date_from
        if date_to:
            wheres.append("detected_at <= :date_to")
            params["date_to"] = date_to
        if min_confidence is not None:
            wheres.append("confidence_score >= :min_confidence")
            params["min_confidence"] = min_confidence
        where_clause = f"WHERE {' AND '.join(wheres)}" if wheres else ""
        params["limit"] = limit
        rows = db.execute(
            text(f"SELECT {_HOTSPOT_COLS} FROM hotspots {where_clause} ORDER BY detected_at DESC LIMIT :limit"),
            params,
        ).mappings().all()
        hotspots = [dict(r) for r in rows]

    if type != "hotspot":
        wheres = []
        params = {}
        if q:
            wheres.append("(title ILIKE :q OR incident_code ILIKE :q OR description ILIKE :q)")
            params["q"] = f"%{q}%"
        if date_from:
            wheres.append("created_at >= :date_from")
            params["date_from"] = date_from
        if date_to:
            wheres.append("created_at <= :date_to")
            params["date_to"] = date_to
        if priority:
            wheres.append("priority = :priority")
            params["priority"] = priority
        if status:
            wheres.append("status = :status")
            params["status"] = status
        where_clause = f"WHERE {' AND '.join(wheres)}" if wheres else ""
        params["limit"] = limit
        rows = db.execute(
            text(f"SELECT {_INCIDENT_COLS} FROM incidents {where_clause} ORDER BY created_at DESC LIMIT :limit"),
            params,
        ).mappings().all()
        incidents = [dict(r) for r in rows]

    return {
        "hotspots": hotspots,
        "incidents": incidents,
        "total": len(hotspots) + len(incidents),
    }
