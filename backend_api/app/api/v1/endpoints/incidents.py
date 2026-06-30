from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.database import get_db_session
from app.db.models import User
from app.middleware.auth import get_current_user, require_role
from app.schemas.incident_schema import IncidentCreate, IncidentResponse, IncidentUpdate
from app.services.audit_service import log_action

router = APIRouter(prefix="/incidents", tags=["incidents"])

_COLS = """
    id, incident_code, title, status, priority,
    burn_area_acres, description, source_hotspot_id,
    ST_X(geom) AS longitude, ST_Y(geom) AS latitude,
    created_at, updated_at
"""


@router.get("/", response_model=List[IncidentResponse])
def list_incidents(
    status: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    wheres: list[str] = []
    params: dict = {}
    if status:
        wheres.append("status = :status")
        params["status"] = status
    if priority:
        wheres.append("priority = :priority")
        params["priority"] = priority
    if q:
        wheres.append("(title ILIKE :q OR incident_code ILIKE :q OR description ILIKE :q)")
        params["q"] = f"%{q}%"
    where_clause = f"WHERE {' AND '.join(wheres)}" if wheres else ""
    params["limit"] = limit
    rows = db.execute(
        text(f"SELECT {_COLS} FROM incidents {where_clause} ORDER BY updated_at DESC LIMIT :limit"),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]


@router.get("/{incident_id}", response_model=IncidentResponse)
def get_incident(
    incident_id: int,
    db: Session = Depends(get_db_session),
    _: User = Depends(get_current_user),
):
    row = db.execute(
        text(f"SELECT {_COLS} FROM incidents WHERE id = :id"),
        {"id": incident_id},
    ).mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Sự cố không tồn tại")
    return dict(row)


@router.post("/", response_model=IncidentResponse, status_code=201)
def create_incident(
    payload: IncidentCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(require_role("admin", "ranger")),
):
    code = payload.incident_code or f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    try:
        row = db.execute(
            text(f"""
                INSERT INTO incidents (
                    incident_code, title, status, priority, burn_area_acres,
                    description, source_hotspot_id, geom
                )
                VALUES (
                    :code, :title, :status, :priority, :burn_area,
                    :description, :hotspot_id,
                    CASE WHEN :lng IS NULL OR :lat IS NULL THEN NULL
                         ELSE ST_SetSRID(ST_MakePoint(:lng, :lat), 4326) END
                )
                RETURNING {_COLS}
            """),
            {
                "code": code,
                "title": payload.title,
                "status": payload.status,
                "priority": payload.priority,
                "burn_area": payload.burn_area_acres,
                "description": payload.description,
                "hotspot_id": payload.source_hotspot_id,
                "lng": payload.longitude,
                "lat": payload.latitude,
            },
        ).mappings().first()
        db.commit()
    except Exception as exc:
        db.rollback()
        if "unique" in str(exc).lower():
            raise HTTPException(status_code=409, detail="Mã sự cố đã tồn tại")
        raise HTTPException(status_code=500, detail=str(exc))

    log_action(db, action="create_incident", user_id=current_user.id,
               resource=f"incident:{row['id']}",
               changes={"incident_code": code, "title": payload.title})
    return dict(row)


@router.patch("/{incident_id}", response_model=IncidentResponse)
def update_incident(
    incident_id: int,
    payload: IncidentUpdate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(require_role("admin", "ranger")),
):
    fields: dict = {}
    if payload.status is not None:
        fields["status"] = payload.status
    if payload.priority is not None:
        fields["priority"] = payload.priority
    if payload.burn_area_acres is not None:
        fields["burn_area_acres"] = payload.burn_area_acres
    if payload.description is not None:
        fields["description"] = payload.description
    if not fields:
        raise HTTPException(status_code=400, detail="Không có trường nào cần cập nhật")

    set_clause = ", ".join(f"{k} = :{k}" for k in fields)
    fields["id"] = incident_id
    try:
        row = db.execute(
            text(f"""
                UPDATE incidents SET {set_clause}, updated_at = NOW()
                WHERE id = :id
                RETURNING {_COLS}
            """),
            fields,
        ).mappings().first()
        if not row:
            db.rollback()
            raise HTTPException(status_code=404, detail="Sự cố không tồn tại")
        db.commit()
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(exc))

    log_action(db, action="update_incident", user_id=current_user.id,
               resource=f"incident:{incident_id}",
               changes={k: v for k, v in fields.items() if k != "id"})
    return dict(row)


@router.delete("/{incident_id}", status_code=204)
def delete_incident(
    incident_id: int,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(require_role("admin")),
):
    row = db.execute(
        text("DELETE FROM incidents WHERE id = :id RETURNING id"),
        {"id": incident_id},
    ).first()
    if not row:
        db.rollback()
        raise HTTPException(status_code=404, detail="Sự cố không tồn tại")
    db.commit()
    log_action(db, action="delete_incident", user_id=current_user.id,
               resource=f"incident:{incident_id}")
