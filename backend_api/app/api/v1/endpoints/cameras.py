"""
Camera stations management + fire detection ingestion endpoint.
Provides CRUD for camera_stations and an ingest endpoint for
external camera AI services (like HoanVo's run_model.py) to POST results.

Stream endpoints:
  GET /cameras/stations/{id}/snapshot  — single JPEG frame from RTSP (requires OpenCV)
  GET /cameras/stations/{id}/mjpeg     — MJPEG stream from RTSP (requires OpenCV)
  POST /cameras/stations/{id}/ptz      — PTZ control proxy (Hikvision CGI format)
  GET /cameras/detections/{id}/snapshot — serve detection snapshot file
"""
import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import List, Optional
from urllib.parse import urlparse, urlunparse

from fastapi import APIRouter, Depends, HTTPException, Query as QParam
from fastapi.responses import Response, StreamingResponse, FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decode_token, http_bearer
from app.db.database import get_db_session
from app.db.models import CameraStation, FireDetection, Incident, User
from app.middleware.auth import require_role
from app.services.camera_geo import (
    calculate_fire_coordinates,
    find_administrative_unit,
    haversine_distance,
)
from app.services.webhook_service import fire_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/cameras", tags=["cameras"])


# ---------------------------------------------------------------------------
# Auth helper: accept JWT from Authorization header OR ?token= query param
# (needed for <img src> / MJPEG endpoints where browser can't set headers)
# ---------------------------------------------------------------------------

def _auth_stream(
    token: Optional[str] = QParam(None),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(http_bearer),
    db: Session = Depends(get_db_session),
) -> User:
    raw = token or (credentials.credentials if credentials else None)
    if not raw:
        raise HTTPException(401, "Missing authentication token")
    payload = decode_token(raw)
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(401, "Invalid token")
    user = db.query(User).filter(User.id == int(user_id), User.is_active.is_(True)).first()
    if not user:
        raise HTTPException(401, "User not found or inactive")
    return user


def _rtsp_with_auth(station: CameraStation) -> str:
    """Inject cam_username/cam_password into RTSP URL if available."""
    if not station.rtsp_url:
        return ""
    if not station.cam_username:
        return station.rtsp_url
    parsed = urlparse(station.rtsp_url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    netloc = f"{station.cam_username}:{station.cam_password or ''}@{host}{port}"
    return urlunparse(parsed._replace(netloc=netloc))


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class StationCreate(BaseModel):
    station_code: str
    name: str
    province: Optional[str] = None
    latitude: float
    longitude: float
    rtsp_url: Optional[str] = None
    ptz_url: Optional[str] = None
    cam_username: Optional[str] = None
    cam_password: Optional[str] = None
    image_width: int = 1920
    image_height: int = 1080
    absolute_zoom: int = 1000
    field_of_view: Optional[float] = None
    tilt_angle: Optional[float] = None
    cam_height_agl: Optional[float] = None
    ground_elevation: Optional[float] = None
    is_active: bool = True


class StationOut(BaseModel):
    id: int
    station_code: str
    name: str
    province: Optional[str]
    latitude: float
    longitude: float
    rtsp_url: Optional[str]
    ptz_url: Optional[str]
    image_width: int
    image_height: int
    absolute_zoom: int
    field_of_view: Optional[float]
    tilt_angle: Optional[float]
    cam_height_agl: Optional[float]
    ground_elevation: Optional[float]
    is_active: bool
    created_at: datetime
    model_config = {"from_attributes": True}


class FireDetectionIngest(BaseModel):
    """Payload sent by camera AI service when fire is detected."""
    station_code: str
    confidence: float
    bbox_x1: Optional[float] = None
    bbox_y1: Optional[float] = None
    bbox_x2: Optional[float] = None
    bbox_y2: Optional[float] = None
    azimuth: Optional[float] = None        # tenths of degree (e.g. 1800 = 180°)
    fire_longitude: Optional[float] = None
    fire_latitude: Optional[float] = None
    fire_elevation_m: Optional[float] = None
    slope_deg: Optional[float] = None
    aspect_deg: Optional[float] = None
    distance_m: Optional[float] = None
    commune: Optional[str] = None
    commune_code: Optional[str] = None
    district: Optional[str] = None
    district_code: Optional[str] = None
    province: Optional[str] = None
    province_code: Optional[str] = None
    snapshot_path: Optional[str] = None
    detected_at: Optional[datetime] = None
    # If coords not yet computed, pass camera info and we'll compute here
    compute_coords: bool = False


class FireDetectionOut(BaseModel):
    id: int
    station_code: str
    detected_at: datetime
    confidence: float
    azimuth: Optional[float]
    fire_longitude: Optional[float]
    fire_latitude: Optional[float]
    fire_elevation_m: Optional[float]
    slope_deg: Optional[float]
    aspect_deg: Optional[float]
    distance_m: Optional[float]
    commune: Optional[str]
    district: Optional[str]
    province: Optional[str]
    snapshot_path: Optional[str]
    status: str
    created_at: datetime
    model_config = {"from_attributes": True}


class DetectionStatusUpdate(BaseModel):
    status: str  # confirmed | rejected


# ---------------------------------------------------------------------------
# Camera station CRUD
# ---------------------------------------------------------------------------

@router.get("/stations", response_model=List[StationOut])
def list_stations(db: Session = Depends(get_db_session),
                  _user=Depends(require_role("ranger"))):
    return db.query(CameraStation).order_by(CameraStation.station_code).all()


@router.post("/stations", response_model=StationOut, status_code=201)
def create_station(body: StationCreate, db: Session = Depends(get_db_session),
                   _user=Depends(require_role("admin"))):
    if db.query(CameraStation).filter(CameraStation.station_code == body.station_code).first():
        raise HTTPException(400, "Station code already exists")
    station = CameraStation(**body.model_dump())
    db.add(station)
    db.commit()
    db.refresh(station)
    return station


@router.put("/stations/{station_id}", response_model=StationOut)
def update_station(station_id: int, body: StationCreate,
                   db: Session = Depends(get_db_session),
                   _user=Depends(require_role("admin"))):
    station = db.query(CameraStation).filter(CameraStation.id == station_id).first()
    if not station:
        raise HTTPException(404, "Station not found")
    for k, v in body.model_dump().items():
        setattr(station, k, v)
    db.commit()
    db.refresh(station)
    return station


@router.delete("/stations/{station_id}", status_code=204)
def delete_station(station_id: int, db: Session = Depends(get_db_session),
                   _user=Depends(require_role("admin"))):
    station = db.query(CameraStation).filter(CameraStation.id == station_id).first()
    if not station:
        raise HTTPException(404, "Station not found")
    db.delete(station)
    db.commit()


# ---------------------------------------------------------------------------
# Fire detection ingestion (called by camera AI service)
# ---------------------------------------------------------------------------

@router.post("/ingest", response_model=FireDetectionOut, status_code=201)
def ingest_fire_detection(body: FireDetectionIngest, db: Session = Depends(get_db_session)):
    """
    Receive a fire detection result from camera AI (HoanVo's run_model.py or equivalent).
    No JWT required — the camera AI service runs on the same trusted network.
    If compute_coords=True, computes fire coordinates from bounding box using DEM.
    Automatically creates an Incident if confidence >= 0.8.
    """
    station = db.query(CameraStation).filter(
        CameraStation.station_code == body.station_code
    ).first()

    fire_lon = body.fire_longitude
    fire_lat = body.fire_latitude
    fire_elev = body.fire_elevation_m
    slope = body.slope_deg
    aspect = body.aspect_deg
    dist_m = body.distance_m
    commune = body.commune
    commune_code = body.commune_code
    district = body.district
    district_code = body.district_code
    province = body.province
    province_code = body.province_code

    # Optionally compute coordinates from bounding box when not pre-computed
    if body.compute_coords and station and all(v is not None for v in [
        body.bbox_x1, body.bbox_x2, body.bbox_y1, body.bbox_y2,
        body.azimuth, station.field_of_view, station.tilt_angle,
        station.cam_height_agl,
    ]):
        fire_lon, fire_lat, fire_elev, slope, aspect = calculate_fire_coordinates(
            azimuth_tenths=body.azimuth,
            x1=body.bbox_x1, x2=body.bbox_x2,
            y1=body.bbox_y1, y2=body.bbox_y2,
            camera_lon=station.longitude,
            camera_lat=station.latitude,
            image_width=station.image_width,
            image_height=station.image_height,
            field_of_view=station.field_of_view,
            tilt_angle=station.tilt_angle,
            cam_height_agl=station.cam_height_agl,
            ground_elevation=station.ground_elevation or 0.0,
            dem_path=settings.dem_path or None,
        )
        if fire_lon and fire_lat:
            dist_m = haversine_distance(station.latitude, station.longitude, fire_lat, fire_lon)
            if settings.shapefile_path:
                commune, commune_code, district, district_code, province, province_code = \
                    find_administrative_unit(fire_lon, fire_lat, settings.shapefile_path)

    detection = FireDetection(
        station_id=station.id if station else None,
        station_code=body.station_code,
        detected_at=body.detected_at or datetime.now(timezone.utc),
        confidence=body.confidence,
        bbox_x1=body.bbox_x1, bbox_y1=body.bbox_y1,
        bbox_x2=body.bbox_x2, bbox_y2=body.bbox_y2,
        azimuth=body.azimuth,
        fire_longitude=fire_lon, fire_latitude=fire_lat,
        fire_elevation_m=fire_elev,
        slope_deg=slope, aspect_deg=aspect,
        distance_m=dist_m,
        commune=commune, commune_code=commune_code,
        district=district, district_code=district_code,
        province=province, province_code=province_code,
        snapshot_path=body.snapshot_path,
        status="pending",
    )
    db.add(detection)
    db.flush()

    # Auto-create incident for high-confidence detections
    created_incident = None
    if body.confidence >= 0.8 and fire_lon and fire_lat:
        loc_parts = [x for x in [commune, district, province] if x]
        loc_str = ", ".join(loc_parts) if loc_parts else body.station_code
        incident = Incident(
            incident_code=f"CAM-{detection.id:05d}",
            title=f"Phát hiện cháy rừng tại {loc_str}",
            status="uncontrolled",
            priority="critical" if body.confidence >= 0.9 else "high",
            description=(
                f"Phát hiện tự động từ camera {body.station_code}. "
                f"Độ tin cậy: {body.confidence * 100:.1f}%. "
                f"Tọa độ: {fire_lat:.5f}°N {fire_lon:.5f}°E. "
                f"Khoảng cách: {dist_m:.0f} m." if dist_m else ""
            ),
        )
        db.add(incident)
        db.flush()
        detection.created_incident_id = incident.id
        created_incident = incident

    db.commit()
    db.refresh(detection)

    # Fire webhook async (fire-and-forget)
    event_data = {
        "detection_id": detection.id,
        "station_code": body.station_code,
        "confidence": body.confidence,
        "fire_lon": fire_lon,
        "fire_lat": fire_lat,
        "incident_id": created_incident.id if created_incident else None,
    }
    asyncio.create_task(fire_event("hotspot_new", event_data))

    # Send email alert if configured
    if settings.smtp_sender_email and body.confidence >= 0.8:
        asyncio.create_task(_send_alert_email_bg(detection, body.snapshot_path))

    return detection


async def _send_alert_email_bg(detection: FireDetection, snapshot_path: Optional[str]):
    from app.services.email_alert import send_fire_alert_email
    receivers = [e.strip() for e in settings.alert_email_recipients.split(",") if e.strip()]
    if not receivers:
        return
    send_fire_alert_email(
        smtp_host=settings.smtp_host,
        smtp_port=settings.smtp_port,
        sender_email=settings.smtp_sender_email,
        sender_password=settings.smtp_sender_password,
        receiver_emails=receivers,
        detection_id=detection.id,
        station_code=detection.station_code,
        detected_at_str=detection.detected_at.strftime("%H:%M:%S %d/%m/%Y"),
        fire_lon=detection.fire_longitude,
        fire_lat=detection.fire_latitude,
        azimuth_deg=(detection.azimuth / 10.0) if detection.azimuth else None,
        distance_m=detection.distance_m,
        elevation_m=detection.fire_elevation_m,
        slope_deg=detection.slope_deg or 0.0,
        aspect_deg=detection.aspect_deg or 0.0,
        commune=detection.commune,
        district=detection.district,
        province=detection.province,
        confidence=detection.confidence,
        snapshot_path=snapshot_path,
    )


# ---------------------------------------------------------------------------
# Fire detection listing & status update
# ---------------------------------------------------------------------------

@router.get("/detections", response_model=List[FireDetectionOut])
def list_detections(
    station_code: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    db: Session = Depends(get_db_session),
    _user=Depends(require_role("ranger")),
):
    q = db.query(FireDetection)
    if station_code:
        q = q.filter(FireDetection.station_code == station_code)
    if status:
        q = q.filter(FireDetection.status == status)
    return q.order_by(FireDetection.detected_at.desc()).limit(limit).all()


@router.patch("/detections/{detection_id}", response_model=FireDetectionOut)
def update_detection_status(
    detection_id: int,
    body: DetectionStatusUpdate,
    db: Session = Depends(get_db_session),
    _user=Depends(require_role("dispatcher")),
):
    if body.status not in ("confirmed", "rejected"):
        raise HTTPException(400, "status must be 'confirmed' or 'rejected'")
    det = db.query(FireDetection).filter(FireDetection.id == detection_id).first()
    if not det:
        raise HTTPException(404, "Detection not found")
    det.status = body.status
    db.commit()
    db.refresh(det)
    return det


# ---------------------------------------------------------------------------
# Live stream endpoints
# ---------------------------------------------------------------------------

@router.get("/stations/{station_id}/snapshot",
            summary="Single JPEG frame from RTSP stream (requires OpenCV)")
def get_station_snapshot(
    station_id: int,
    db: Session = Depends(get_db_session),
    _user: User = Depends(_auth_stream),
):
    station = db.query(CameraStation).filter(CameraStation.id == station_id).first()
    if not station:
        raise HTTPException(404, "Station not found")
    if not station.rtsp_url:
        raise HTTPException(400, "Station has no RTSP URL configured")
    try:
        import cv2  # type: ignore
    except ImportError:
        raise HTTPException(503, "OpenCV not installed on this server")

    rtsp = _rtsp_with_auth(station)
    cap = cv2.VideoCapture(rtsp)
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        raise HTTPException(503, "Could not capture frame — check RTSP URL and network")
    _, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return Response(
        content=jpeg.tobytes(),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@router.get("/stations/{station_id}/mjpeg",
            summary="MJPEG stream from RTSP (requires OpenCV). Use <img src=...?token=JWT>")
async def stream_station_mjpeg(
    station_id: int,
    db: Session = Depends(get_db_session),
    _user: User = Depends(_auth_stream),
):
    station = db.query(CameraStation).filter(CameraStation.id == station_id).first()
    if not station:
        raise HTTPException(404, "Station not found")
    if not station.rtsp_url:
        raise HTTPException(400, "Station has no RTSP URL configured")

    rtsp = _rtsp_with_auth(station)

    async def _frames():
        try:
            import cv2  # type: ignore
        except ImportError:
            return
        cap = cv2.VideoCapture(rtsp)
        try:
            while True:
                ret, frame = cap.read()
                if not ret:
                    # Brief reconnect delay before retrying
                    await asyncio.sleep(2.0)
                    cap.release()
                    cap = cv2.VideoCapture(rtsp)
                    continue
                _, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                data = jpeg.tobytes()
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(data)).encode() + b"\r\n\r\n"
                    + data + b"\r\n"
                )
                await asyncio.sleep(0.04)  # ~25 fps
        finally:
            cap.release()

    return StreamingResponse(
        _frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache, no-store"},
    )


_PTZ_COMMANDS = {
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "zoom_in": "ZoomTele", "zoom_out": "ZoomWide", "home": "Home",
}


class PtzRequest(BaseModel):
    command: str   # up | down | left | right | zoom_in | zoom_out | home
    speed: int = 4


@router.post("/stations/{station_id}/ptz",
             summary="PTZ control proxy — Hikvision CGI format, forwarded to ptz_url")
async def control_ptz(
    station_id: int,
    body: PtzRequest,
    db: Session = Depends(get_db_session),
    _user: User = Depends(require_role("ranger")),
):
    if body.command not in _PTZ_COMMANDS:
        raise HTTPException(400, f"Unknown command '{body.command}'. Valid: {list(_PTZ_COMMANDS)}")
    station = db.query(CameraStation).filter(CameraStation.id == station_id).first()
    if not station:
        raise HTTPException(404, "Station not found")
    if not station.ptz_url:
        raise HTTPException(400, "Station has no PTZ URL configured")
    try:
        import httpx  # type: ignore
    except ImportError:
        raise HTTPException(503, "httpx not installed — run: pip install httpx")
    auth = (station.cam_username, station.cam_password or "") if station.cam_username else None
    params = {
        "action": "start", "channel": "1",
        "code": _PTZ_COMMANDS[body.command],
        "arg1": "0", "arg2": str(body.speed), "arg3": "0",
    }
    try:
        async with httpx.AsyncClient(auth=auth, timeout=5.0, verify=False) as client:
            r = await client.get(station.ptz_url, params=params)
        return {"ok": r.status_code < 400, "http_status": r.status_code}
    except httpx.RequestError as exc:
        raise HTTPException(503, f"PTZ request failed: {exc}")


@router.get("/detections/{detection_id}/snapshot",
            summary="Serve snapshot image saved by camera AI for a fire detection")
def get_detection_snapshot(
    detection_id: int,
    db: Session = Depends(get_db_session),
    _user: User = Depends(_auth_stream),
):
    det = db.query(FireDetection).filter(FireDetection.id == detection_id).first()
    if not det:
        raise HTTPException(404, "Detection not found")
    if not det.snapshot_path:
        raise HTTPException(404, "No snapshot recorded for this detection")
    if not os.path.isfile(det.snapshot_path):
        raise HTTPException(404, f"Snapshot file not found on server: {det.snapshot_path}")
    return FileResponse(
        det.snapshot_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )
