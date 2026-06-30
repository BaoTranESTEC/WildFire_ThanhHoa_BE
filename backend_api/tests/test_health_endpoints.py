from httpx import ASGITransport, AsyncClient

from app.main import app


async def _get(path: str):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


import pytest


@pytest.mark.asyncio
async def test_v1_health_endpoint_ok() -> None:
    response = await _get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_legacy_health_endpoint_returns_status() -> None:
    response = await _get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload.get("status") in {"healthy", "unhealthy"}
    assert "database" in payload
