"""Benchmark batch REST endpoints (§7): /api/benchmark/*"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.benchmark.catalog import CASES, get_case
from app.benchmark.frozen import load_frozen_dag_spec_dict

router = APIRouter()


class BenchmarkRunRequest(BaseModel):
    policies: list[str] = Field(min_length=1)
    case_ids: list[str] = Field(min_length=1)
    repeat: int = Field(default=3, ge=1, le=20)
    concurrency: int = Field(default=2, ge=1, le=8)
    cache_enabled: bool = False
    auto_hitl: bool = False
    max_retries: int = Field(default=1, ge=0, le=5)
    inner_max_concurrency: int = Field(default=4, ge=1, le=8)
    weights_override: dict[str, float] | None = None


@router.get("/cases")
async def list_cases() -> list[dict[str, Any]]:
    return [
        {
            **c,
            "has_frozen_dag": load_frozen_dag_spec_dict(c["id"]) is not None,
        }
        for c in CASES
    ]


@router.post("/run")
async def start_benchmark_run(body: BenchmarkRunRequest, request: Request) -> dict[str, Any]:
    try:
        return await request.app.state.benchmark_manager.start_batch(body.model_dump())
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        detail = str(exc)
        status = 409 if "已有策略对比批次在运行" in detail else 400
        raise HTTPException(status_code=status, detail=detail) from exc


@router.get("/runs")
async def get_benchmark_runs(
    request: Request, batch_id: str | None = Query(default=None)
) -> dict[str, Any]:
    return await request.app.state.benchmark_manager.get_batch_report(batch_id)


@router.get("/frozen/{case_id}")
async def get_frozen_info(case_id: str) -> dict[str, Any]:
    try:
        case = get_case(case_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    dag = load_frozen_dag_spec_dict(case_id)
    return {"case": case, "frozen_dag": dag}
