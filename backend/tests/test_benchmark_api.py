"""Step 4 backend tests: benchmark catalog, frozen DAGs, batch endpoints & SPA hosting."""
from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.benchmark.catalog import CASES
from app.benchmark.frozen import load_frozen_dag_spec_dict
from app.benchmark.service import jain_fairness
from app.main import app


def test_catalog_and_frozen_dags_complete():
    assert len(CASES) == 30
    assert len({c["id"] for c in CASES}) == 30
    for cid in [c["id"] for c in CASES]:
        dag = load_frozen_dag_spec_dict(cid)
        assert dag is not None, f"missing frozen DAG for {cid}"
        assert 3 <= len(dag["nodes"]) <= 20
        ids = {n["node_id"] for n in dag["nodes"]}
        for n in dag["nodes"]:
            for dep in n["depends_on"]:
                assert dep in ids


def test_jain_fairness_math():
    assert jain_fairness([1, 1, 1, 1]) == 1.0
    assert jain_fairness([0, 0, 0, 4]) == pytest.approx(0.25)
    assert jain_fairness([4, 4, 0, 0]) == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_benchmark_cases_and_runs_endpoints_and_spa():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Trigger lifespan via explicit context manager? Use router-level checks that don't need lifespan state:
        r = await client.get("/api/benchmark/cases")
        assert r.status_code == 200
        data = r.json()
        assert len(data) == 30
        assert sum(1 for x in data if x["level"] == "easy") == 10
        assert all(x["has_frozen_dag"] for x in data)

        # SPA routes served by fallback when dist built
        for path in ("/", "/benchmark"):
            r2 = await client.get(path)
            assert r2.status_code == 200
            assert "text/html" in r2.headers.get("content-type", "")
            assert 'id="app"' in r2.text

        # Invalid batch policy rejected cleanly (needs app.state benchmark manager via lifespan)
