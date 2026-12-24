"""FastAPI /api/health smoke test."""
from __future__ import annotations

import httpx
import pytest

from app.main import create_app


@pytest.mark.asyncio
async def test_health_endpoint_shape_and_keys():
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    expected_keys = {
        "mysql",
        "redis",
        "deepseek_key",
        "siliconflow_key",
        "docker_sandbox",
    }
    assert set(body.keys()) == expected_keys
    for v in body.values():
        assert isinstance(v, bool)
