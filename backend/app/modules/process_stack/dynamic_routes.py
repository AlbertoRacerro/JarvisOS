"""Headless API for workspace-scoped Process dynamic runs (spec 172)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.modules.process_stack import dynamic_jobs, residual_analysis

router = APIRouter(prefix="/workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic",
                    tags=["process-dynamic"])


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: str = Field(min_length=1, max_length=128)


class MeasuredRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    t_s: float
    value: float


class ResidualRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: str = Field(min_length=1, max_length=128)
    measured: list[MeasuredRow] = Field(max_length=20_000)
    utc_offset_hours: float = Field(default=0.0, ge=-14, le=14)


def _error(exc: dynamic_jobs.DynamicJobError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc), **exc.detail})


@router.post("/runs", status_code=202)
async def start(workspace_id: str, draft_id: str, payload: StartRun) -> dict[str, Any]:
    try:
        return await run_in_threadpool(dynamic_jobs.start, workspace_id, draft_id, payload.scenario_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs")
def list_runs(workspace_id: str, draft_id: str, limit: int = Query(default=50, ge=1)) -> list[dict[str, Any]]:
    try:
        return dynamic_jobs.list_jobs(workspace_id, draft_id, limit)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs/{job_id}")
def get_run(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return dynamic_jobs.status(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.post("/runs/{job_id}/cancel")
def cancel(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return dynamic_jobs.cancel(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs/{job_id}/manifest")
def manifest(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs/{job_id}/series")
def series(workspace_id: str, draft_id: str, job_id: str,
           channels: str | None = None, start_s: float | None = None, end_s: float | None = None,
           max_points: int = Query(default=dynamic_jobs.DEFAULT_SERIES_POINTS, ge=1)) -> dict[str, Any]:
    try:
        return dynamic_jobs.read_series(workspace_id, draft_id, job_id,
                                        channels=channels.split(",") if channels else None,
                                        start_s=start_s, end_s=end_s, max_points=max_points)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.post("/runs/{job_id}/residual-analysis")
def residual_analysis_route(workspace_id: str, draft_id: str, job_id: str, payload: ResidualRequest) -> dict[str, Any]:
    try:
        if payload.channel == "t_s":
            raise dynamic_jobs.DynamicJobError("UNKNOWN_CHANNEL", "Requested dynamic series channel does not exist", 422)
        arrays = dynamic_jobs.read_full_channels(workspace_id, draft_id, job_id, [payload.channel, "par", "temperature"])
        start_epoch = dynamic_jobs.read_start_epoch(workspace_id, draft_id, job_id)
        unit = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id).get("channels", {}).get(payload.channel)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc
    result = residual_analysis.analyse(
        arrays["t_s"], arrays[payload.channel], [row.t_s for row in payload.measured],
        [row.value for row in payload.measured], {"par": arrays["par"], "temperature": arrays["temperature"]},
        start_epoch, payload.utc_offset_hours)
    if result["status"] != "ok":
        raise HTTPException(422, detail={"code": result["code"], "message": result["reason"]})
    return {"job_id": job_id, "channel": payload.channel, "unit": unit, **result}
