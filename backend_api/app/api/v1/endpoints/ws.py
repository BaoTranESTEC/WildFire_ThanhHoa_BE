from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.v1.ws_manager import manager
from app.core.security import decode_token
from app.db.database import SessionLocal
from app.db.models import User

router = APIRouter(tags=["websocket"])


def _authenticate_ws(token: Optional[str]) -> Optional[int]:
    """Validate JWT from query param. Returns user_id or None if invalid."""
    if not token:
        return None
    try:
        payload = decode_token(token)
        user_id = payload.get("sub")
        if not user_id:
            return None
        db = SessionLocal()
        try:
            user = db.query(User).filter(
                User.id == int(user_id),
                User.is_active.is_(True),
            ).first()
            return user.id if user else None
        finally:
            db.close()
    except Exception:
        return None


async def _handle_ws(websocket: WebSocket, token: Optional[str]) -> None:
    user_id = _authenticate_ws(token)
    await manager.connect(websocket, user_id=user_id)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket, user_id=user_id)
    except Exception:
        manager.disconnect(websocket, user_id=user_id)


@router.websocket("/ws/alerts")
async def ws_alerts(websocket: WebSocket, token: Optional[str] = None) -> None:
    """
    Real-time alert channel. Connect with ?token=<JWT>.

    Push messages:
      { "type": "hotspot_new",        "data": { id, device_id, confidence_score, detected_at, snapshot_url } }
      { "type": "fire_detection_new", "data": { id, station_code, confidence, detected_at, fire_lat, fire_lng } }
      { "type": "incident_new",       "data": { id, incident_code, title, status, priority } }
      { "type": "ping",               "ts": <iso-string> }
    """
    await _handle_ws(websocket, token)


@router.websocket("/ws/notifications")
async def ws_notifications(websocket: WebSocket, token: Optional[str] = None) -> None:
    """Alias of /ws/alerts kept for backward compatibility."""
    await _handle_ws(websocket, token)
