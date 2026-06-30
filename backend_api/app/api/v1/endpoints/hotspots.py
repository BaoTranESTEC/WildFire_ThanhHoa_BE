from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.database import get_db_session
from app.db.models import User
from app.middleware.auth import get_current_user
from app.schemas.hotspot_schema import HotspotResponse

router = APIRouter(prefix="/hotspots", tags=["hotspots"])

_COLS = """
    id, device_id, confidence_score, detected_at,
    ST_X(geom) AS longitude, ST_Y(geom) AS latitude,
    snapshot_url, satellite, source, frp
"""


@router.get("/", response_model=List[HotspotResponse])
def list_hotspots(
    source: Optional[str] = Query(None, description="FIRMS_VIIRS_SNPP_NRT | FIRMS_VIIRS_NOAA20_NRT | FIRMS_MODIS_NRT | iot"),
    confidence_min: Optional[float] = Query(None, ge=0, le=100),
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    wheres: list[str] = []
    params: dict = {}

    if source == "iot":
        wheres.append("source IS NULL")
    elif source:
        wheres.append("source = :source")
        params["source"] = source

    if confidence_min is not None:
        wheres.append("confidence_score >= :confidence_min")
        params["confidence_min"] = confidence_min

    where_clause = f"WHERE {' AND '.join(wheres)}" if wheres else ""
    params["limit"] = limit

    rows = db.execute(
        text(f"SELECT {_COLS} FROM hotspots {where_clause} ORDER BY detected_at DESC LIMIT :limit"),
        params,
    ).mappings().all()

    return [dict(r) for r in rows]


@router.get("/stats")
def hotspot_stats(
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    row = db.execute(text("""
        SELECT
            COUNT(*)                                                    AS total_hotspots,
            COUNT(DISTINCT device_id)                                   AS active_sensors,
            COALESCE(ROUND(AVG(confidence_score)::numeric, 1), 0)      AS avg_confidence,
            COUNT(*) FILTER (WHERE confidence_score > 90)              AS extreme_count,
            COUNT(*) FILTER (WHERE confidence_score > 70
                               AND confidence_score <= 90)             AS high_count,
            COUNT(*) FILTER (WHERE confidence_score <= 70)             AS low_count
        FROM hotspots
    """)).mappings().first()
    return dict(row)


@router.get("/geojson")
def list_hotspots_geojson(
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    rows = db.execute(
        text("""
            SELECT id, device_id, confidence_score, detected_at,
                   ST_X(geom) AS longitude, ST_Y(geom) AS latitude,
                   satellite, source, frp
            FROM hotspots
            WHERE geom IS NOT NULL
            ORDER BY detected_at DESC
            LIMIT :limit
        """),
        {"limit": limit},
    ).mappings().all()

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["longitude"], r["latitude"]]},
            "properties": {
                "id": r["id"],
                "device_id": r["device_id"],
                "confidence_score": r["confidence_score"],
                "satellite": r["satellite"],
                "source": r["source"],
                "frp": r["frp"],
                "detected_at": r["detected_at"].isoformat() if r["detected_at"] else None,
            },
        }
        for r in rows
    ]
    return {"type": "FeatureCollection", "features": features}
