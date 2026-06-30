import asyncio
import json
from datetime import datetime, timezone
from typing import Dict, Optional, Set

from fastapi import WebSocket


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: Set[WebSocket] = set()
        # user_id → set of websockets (one user may open multiple tabs)
        self._user_map: Dict[int, Set[WebSocket]] = {}

    async def connect(self, ws: WebSocket, user_id: Optional[int] = None) -> None:
        await ws.accept()
        self._clients.add(ws)
        if user_id is not None:
            self._user_map.setdefault(user_id, set()).add(ws)

    def disconnect(self, ws: WebSocket, user_id: Optional[int] = None) -> None:
        self._clients.discard(ws)
        if user_id is not None and user_id in self._user_map:
            self._user_map[user_id].discard(ws)
            if not self._user_map[user_id]:
                del self._user_map[user_id]

    @property
    def count(self) -> int:
        return len(self._clients)

    async def broadcast(self, message: dict) -> None:
        if not self._clients:
            return
        data = json.dumps(message, default=str)
        dead: Set[WebSocket] = set()
        for ws in list(self._clients):
            try:
                await ws.send_text(data)
            except Exception:
                dead.add(ws)
        for ws in dead:
            self._clients.discard(ws)

    async def send_ping(self) -> None:
        """Broadcast a ping to keep connections alive."""
        await self.broadcast({"type": "ping", "ts": datetime.now(timezone.utc).isoformat()})


manager = ConnectionManager()


async def run_ping_loop(interval: int = 30) -> None:
    """Background task: ping all clients every `interval` seconds."""
    while True:
        await asyncio.sleep(interval)
        if manager.count > 0:
            await manager.send_ping()
