"""Liveness probe tests (NFR6).

The uptime check on the deployed backend calls /health, because Cloud Run
answers /healthz itself. Both paths must stay open without a token and
return the same body.
"""
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.parametrize("path", ["/health", "/healthz"])
async def test_health_answers_without_a_token(path):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(path)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
