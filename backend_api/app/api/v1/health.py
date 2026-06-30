import socket

import redis as _redis
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.database import get_db_session

router = APIRouter(tags=["health"])


def _check_redis() -> str:
    try:
        r = _redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=2)
        r.ping()
        return "ok"
    except Exception:
        return "error"


def _check_mqtt() -> str:
    try:
        with socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=2):
            return "ok"
    except Exception:
        return "error"


@router.get("/health")
def health_check_v1(db: Session = Depends(get_db_session)):
    db_status = "connected"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_status = "disconnected"

    redis_status = _check_redis()
    mqtt_status = _check_mqtt()

    overall = "ok" if db_status == "connected" and redis_status == "ok" and mqtt_status == "ok" else "degraded"

    return {
        "status": overall,
        "database": db_status,
        "redis": redis_status,
        "mqtt": mqtt_status,
    }
