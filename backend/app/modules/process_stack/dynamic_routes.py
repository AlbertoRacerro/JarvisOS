"""Headless API for workspace-scoped Process dynamic runs (spec 172)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from app.modules.process_stack import (
    balance_closure,
    discriminating_experiment,
    dynamic_jobs,
    limiting_factors,
    residual_analysis,
)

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


class HypothesisRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=128)
    label: str | None = Field(default=None, min_length=1, max_length=128)


class MeasurementNoise(BaseModel):
    model_config = ConfigDict(extra="forbid")
    abs: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    rel: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class DiscriminateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runs: list[HypothesisRun] = Field(min_length=2, max_length=6)
    noise: dict[str, MeasurementNoise] = Field(default_factory=dict)
    default_rel: float = Field(default=0.05, ge=0, le=1, allow_inf_nan=False)
    utc_offset_hours: float = Field(default=0.0, ge=-14, le=14, allow_inf_nan=False)

    @field_validator("runs")
    @classmethod
    def distinct_runs(cls, runs: list[HypothesisRun]) -> list[HypothesisRun]:
        if len({run.job_id for run in runs}) != len(runs):
            raise ValueError("Runs must have distinct job ids")
        return runs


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


@router.get("/runs/{job_id}/balance-closure")
def run_balance_closure(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return balance_closure.dynamic_run_balance_closure(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs/{job_id}/limit-checks")
def run_limit_checks(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return dynamic_jobs.evaluate_dynamic_limit_checks(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc


@router.get("/runs/{job_id}/shear-exposure")
def run_shear_exposure(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    try:
        return dynamic_jobs.read_shear_exposure(workspace_id, draft_id, job_id)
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


@router.get("/runs/{job_id}/limiting-factors")
def limiting_factors_route(
    workspace_id: str,
    draft_id: str,
    job_id: str,
    max_points: int = Query(default=240, ge=2, le=1000),
) -> dict[str, Any]:
    try:
        input_payload = dynamic_jobs.read_input(workspace_id, draft_id, job_id)
        manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
        channels = [name for name in manifest.get("channels", {}) if name != "t_s"]
        arrays = dynamic_jobs.read_full_channels(workspace_id, draft_id, job_id, channels)
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc
    result = limiting_factors.analyse_run(input_payload, arrays, max_points=max_points)
    return {
        "job_id": job_id,
        "draft_id": draft_id,
        "scenario_id": str(input_payload.get("scenario_id", "")),
        **result,
    }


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


@router.post("/hypotheses/discriminate")
def discriminate(workspace_id: str, draft_id: str, payload: DiscriminateRequest) -> dict[str, Any]:
    run_inputs: list[dict[str, Any]] = []
    run_results: list[dict[str, Any]] = []
    unit_maps: list[dict[str, str]] = []
    try:
        for item in payload.runs:
            record = dynamic_jobs.status(workspace_id, draft_id, item.job_id)
            if record.get("status") != "succeeded":
                raise dynamic_jobs.DynamicJobError(
                    "RUN_NOT_SUCCEEDED", "Only a succeeded dynamic run can be analysed", 409)
            manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, item.job_id)
            channel_units = manifest.get("channels", {})
            channels = [name for name in channel_units if name != "t_s"]
            unit_maps.append(channel_units)
            arrays = dynamic_jobs.read_full_channels(workspace_id, draft_id, item.job_id, channels)
            start_epoch = dynamic_jobs.read_start_epoch(workspace_id, draft_id, item.job_id)
            identity = record.get("identity", {})
            scenario_id = str(record.get("scenario_id", identity.get("scenario_id", "")))
            label = item.label or f"{scenario_id} · {item.job_id[:8]}"
            run_inputs.append({
                "label": label, "job_id": item.job_id, "t_s": arrays["t_s"],
                **{name: arrays[name] for name in channels},
                "start_epoch": start_epoch, "utc_offset_hours": payload.utc_offset_hours,
            })
            run_results.append({
                "job_id": item.job_id, "label": label, "scenario_id": scenario_id,
                "draft_revision": identity.get("draft_revision"),
                "card_refs": identity.get("card_refs", []),
            })
    except dynamic_jobs.DynamicJobError as exc:
        raise _error(exc) from exc

    first_refs = {item.get("tag"): item for item in run_results[0]["card_refs"]}
    differing: list[list[str]] = []
    for index, result in enumerate(run_results):
        changed = []
        references = {item.get("tag"): item for item in result["card_refs"]}
        for tag in set(first_refs) | set(references):
            reference = references.get(tag, {})
            original = first_refs.get(tag, {})
            if index and (reference.get("card_digest") != original.get("card_digest")
                          or reference.get("parameter_set_digest") != original.get("parameter_set_digest")):
                changed.append(str(tag))
        differing.append(sorted(changed))

    ranking = discriminating_experiment.rank(
        run_inputs,
        {name: values.model_dump(exclude_none=True) for name, values in payload.noise.items()},
        payload.default_rel,
    )
    if ranking["status"] != "ok":
        raise HTTPException(422, detail={"code": ranking["code"], "message": ranking["reason"]})
    for result, changed in zip(run_results, differing, strict=True):
        result["differing_units"] = changed
        result.pop("card_refs")
    common_channels = set(unit_maps[0]).intersection(*(set(channel_map) for channel_map in unit_maps[1:]))
    units = {name: unit_maps[0].get(name) for name in sorted(common_channels) if name != "t_s"}
    return {"status": "ok", "runs": run_results, "units": units, "ranking": ranking}
