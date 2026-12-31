from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from app.core.paths import build_paths
from app.modules.process_stack.residual_analysis import analyse
from tests import test_process_dynamic_jobs as jobs

api = jobs.api  # the shared fake-engine fixture
START_EPOCH = 1_700_000_000.0
HOUR = 3600.0


def _model() -> dict[str, np.ndarray]:
    """Four days at 30 minute steps: a daily PAR curve, a slower temperature and a smooth channel."""
    t = np.arange(0, 4 * 86400 + 1, 1800.0)
    par = 800.0 * np.clip(np.sin(2 * np.pi * (t / 86400.0 - 0.25)), 0.0, None)
    temperature = 295.0 + 3.0 * np.sin(2 * np.pi * (t / 86400.0 - 0.4)) + 1e-6 * t
    value = 1.0 + 0.5 * np.sin(2 * np.pi * t / (3 * 86400.0)) + 1e-6 * t
    return {"t": t, "par": par, "temperature": temperature, "value": value}


def _run(model: dict[str, np.ndarray], measured_t: np.ndarray, measured: np.ndarray, offset: float = 0.0) -> dict[str, Any]:
    return analyse(model["t"], model["value"], measured_t, measured,
                   {"par": model["par"], "temperature": model["temperature"]}, START_EPOCH, offset)


def _sample_times() -> np.ndarray:
    return np.arange(900.0, 4 * 86400 - 900.0, 1800.0)  # between model rows, so interpolation is exercised


def _driver(result: dict[str, Any], name: str) -> dict[str, Any]:
    return next(row for row in result["drivers"] if row["driver"] == name)


def test_par_proportional_offset_is_flagged_as_light_response() -> None:
    model, ts, k = _model(), _sample_times(), 0.002
    par_at = np.interp(ts, model["t"], model["par"])
    measured = np.interp(ts, model["t"], model["value"]) + k * (par_at - par_at.mean())
    result = _run(model, ts, measured)
    assert result["status"] == "ok"
    assert _driver(result, "par")["flagged"] and _driver(result, "par")["spearman_rho"] > 0.9
    assert result["flagged"][0] == "par"
    assert result["message"] == "The model misses when light (PAR) is high: check the light response"
    assert abs(result["summary"]["bias"]) < 1e-9  # the offset is centred on the mean PAR by construction


def test_negative_par_coefficient_reads_low_side() -> None:
    model, ts = _model(), _sample_times()
    par_at = np.interp(ts, model["t"], model["par"])
    measured = np.interp(ts, model["t"], model["value"]) - 0.002 * par_at
    result = _run(model, ts, measured)
    assert _driver(result, "par")["direction"] == "measured below model"
    assert result["message"] == "The model misses when light (PAR) is high: check the light response"


def test_elapsed_drift_is_flagged_and_unrelated_par_is_not() -> None:
    model, ts, c = _model(), _sample_times(), 0.01
    measured = np.interp(ts, model["t"], model["value"]) + c * ts / HOUR
    result = _run(model, ts, measured)
    assert _driver(result, "elapsed_h")["flagged"]
    assert not _driver(result, "par")["flagged"]  # PAR is a whole number of daily cycles, so it is not tied to elapsed time
    assert result["flagged"][0] == "elapsed_h"
    assert result["message"].endswith("check the slow drift (fouling, adaptation, a missing loss term)")
    assert result["summary"]["lag1_autocorrelation"] > 0.9


def test_constant_offset_flags_nothing_and_reports_bias() -> None:
    model, ts, c = _model(), _sample_times(), 0.3
    measured = np.interp(ts, model["t"], model["value"]) + c
    result = _run(model, ts, measured)
    assert result["flagged"] == []
    assert abs(result["summary"]["bias"] - c) < 1e-9
    assert result["message"] == f"The residual is a constant offset: measured sits {c:.4g} above the model on average"
    assert result["summary"]["relative_bias"] is not None


def test_small_white_noise_finds_no_structure() -> None:
    model, ts = _model(), _sample_times()
    noise = np.random.default_rng(396).normal(0.0, 0.01, len(ts))
    result = _run(model, ts, np.interp(ts, model["t"], model["value"]) + noise)
    assert result["flagged"] == []
    assert result["message"] == "No structured residual found at this sample size"
    assert abs(result["summary"]["lag1_autocorrelation"]) < 0.2


def test_outside_points_are_dropped_and_duplicate_model_times_use_the_post_event_row() -> None:
    mt = np.array([0.0, 3600.0, 3600.0, 7200.0])
    mv = np.array([0.0, 10.0, 20.0, 20.0])
    zeros = np.zeros(4)
    # model at 1800 is 5 (interpolated before the event); at 3600 it is the post-event 20; at 0 it is 0.
    ts = np.array([-100.0, 0.0, 1800.0, 3600.0, 5400.0, 7200.0, 7300.0, 4000.0])
    values = np.array([9.0, 0.0, 5.0, 21.0, 20.0, 22.0, 9.0, math.nan])
    result = analyse(mt, mv, ts, values, {"par": zeros}, START_EPOCH, 0.0)
    assert result["summary"]["n_dropped_outside"] == 2
    assert result["summary"]["n_dropped_nonfinite"] == 1
    assert result["summary"]["n_used"] == 5
    residuals = np.array([0.0, 0.0, 1.0, 0.0, 2.0])  # by construction of the values above
    assert result["summary"]["bias"] == residuals.mean()
    assert abs(result["summary"]["rmse"] - math.sqrt((residuals ** 2).mean())) < 1e-12
    assert abs(result["summary"]["mae"] - residuals.mean()) < 1e-12


def test_time_of_day_bins_follow_the_utc_offset() -> None:
    hours = np.arange(0.0, 48.0)
    mt = np.array([0.0, 48 * HOUR])
    mv = np.zeros(2)
    start = 86400.0 * 19000  # midnight UTC
    local_hours = set(range(9, 15)) | set(range(33, 39))  # local 12:00-17:59 with an offset of +3 h
    values = np.array([1.0 if int(h) in local_hours else 0.0 for h in hours])
    result = analyse(mt, mv, hours * HOUR, values, {"par": np.zeros(2)}, start, 3.0)
    bins = {b["label"]: b for b in _driver(result, "time_of_day_h")["bins"]}
    assert bins["12-18 h"]["mean_residual"] == 1.0 and bins["12-18 h"]["n"] == 12
    assert bins["0-6 h"]["mean_residual"] == 0.0 and bins["6-12 h"]["mean_residual"] == 0.0
    assert bins["12-18 h"]["driver_min"] == 12.0 and bins["12-18 h"]["driver_max"] == 17.0
    # A mid-day plateau is not monotone in the hour, so the rank rule does not flag it (see the spec's finding rule).
    assert _driver(result, "time_of_day_h")["bin_spread"] == 1.0


def test_refusals_never_raise() -> None:
    model = _model()
    ts = _sample_times()
    values = np.interp(ts, model["t"], model["value"])
    drivers = {"par": model["par"], "temperature": model["temperature"]}
    few = analyse(model["t"], model["value"], ts[:3], values[:3], drivers, START_EPOCH, 0.0)
    assert few["status"] == "refused" and few["code"] == "TOO_FEW_POINTS"
    short = analyse(model["t"], model["value"], ts, values[:-1], drivers, START_EPOCH, 0.0)
    assert short["status"] == "refused" and short["code"] == "LENGTH_MISMATCH"
    bad_model = analyse(model["t"][:-1], model["value"], ts, values, drivers, START_EPOCH, 0.0)
    assert bad_model["code"] == "LENGTH_MISMATCH"
    nan_time = ts.copy()
    nan_time[2] = math.nan
    assert analyse(model["t"], model["value"], nan_time, values, drivers, START_EPOCH, 0.0)["code"] == "NONFINITE_TIME"
    assert analyse(model["t"], model["value"], ts, ["x"] * len(ts), drivers, START_EPOCH, 0.0)["code"] == "INVALID_INPUT"
    assert analyse([], [], ts, values, {}, START_EPOCH, 0.0)["status"] == "refused"
    assert analyse(model["t"], model["value"], ts + 1e9, values, drivers, START_EPOCH, 0.0)["code"] == "TOO_FEW_POINTS"


def test_analysis_is_deterministic() -> None:
    model, ts = _model(), _sample_times()
    measured = np.interp(ts, model["t"], model["value"]) + 0.001 * np.interp(ts, model["t"], model["par"])
    assert json.dumps(_run(model, ts, measured)) == json.dumps(_run(model, ts, measured))


# ---- route -------------------------------------------------------------------------------------------------

def _prepare_run(api: Any, status: str = "succeeded") -> tuple[str, str]:
    client, engine, wid, did, base = api
    model = _model()
    original = engine.prepare

    def prepare(workspace_id: str, draft_id: str, scenario_id: str) -> Any:
        snapshot = original(workspace_id, draft_id, scenario_id)
        snapshot.payload["start_epoch"] = START_EPOCH
        return snapshot

    engine.prepare = prepare
    result = engine.EngineResult(status, rows=len(model["t"]))
    result.series = {"t_s": model["t"], "par": model["par"], "temperature": model["temperature"], "PBR_X": model["value"]}
    result.manifest = {"fidelity": "T1", "channels": {"t_s": "s", "par": "umol/m2/s", "temperature": "K", "PBR_X": "g/L"}}
    engine.result = result
    _, job_id = jobs._start(api)
    jobs._wait(client, base, did, job_id, status)
    return base + f"/{did}/dynamic/runs/{job_id}", job_id


def _body(channel: str = "PBR_X", k: float = 0.002) -> dict[str, Any]:
    model, ts = _model(), _sample_times()
    par_at = np.interp(ts, model["t"], model["par"])
    measured = np.interp(ts, model["t"], model["value"]) + k * (par_at - par_at.mean())
    return {"channel": channel, "measured": [{"t_s": float(t), "value": float(v)} for t, v in zip(ts, measured, strict=True)]}


def _snapshot_files(wid: str, job_id: str) -> dict[str, str]:
    root = build_paths().data_root / "process_dynamic" / wid / job_id
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def test_route_returns_the_light_finding_and_leaves_the_run_directory_untouched(api: Any) -> None:
    client, _, wid, _, _ = api
    url, job_id = _prepare_run(api)
    before = _snapshot_files(wid, job_id)
    mtimes = {p: Path(p).stat().st_mtime_ns for p in (str(build_paths().data_root / "process_dynamic" / wid / job_id / n) for n in before)}
    first = client.post(f"{url}/residual-analysis", json=_body())
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["unit"] == "g/L" and body["channel"] == "PBR_X" and body["status"] == "ok"
    assert body["flagged"][0] == "par"
    assert body["message"] == "The model misses when light (PAR) is high: check the light response"
    assert "process_dynamic" not in first.text and str(build_paths().data_root) not in first.text
    assert client.post(f"{url}/residual-analysis", json=_body()).content == first.content
    assert _snapshot_files(wid, job_id) == before
    assert {p: Path(p).stat().st_mtime_ns for p in mtimes} == mtimes


def test_route_refuses_plainly(api: Any) -> None:
    client, _, _, _, _ = api
    url, _ = _prepare_run(api)
    unknown = client.post(f"{url}/residual-analysis", json=_body(channel="nope"))
    assert unknown.status_code == 422 and unknown.json()["detail"]["code"] == "UNKNOWN_CHANNEL"
    assert client.post(f"{url}/residual-analysis", json=_body(channel="t_s")).status_code == 422
    few = _body()
    few["measured"] = few["measured"][:3]
    refused = client.post(f"{url}/residual-analysis", json=few)
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "TOO_FEW_POINTS"
    assert client.post(f"{url}/residual-analysis", json={**_body(), "utc_offset_hours": 15}).status_code == 422
    large_measured = client.post(f"{url}/residual-analysis", json={**_body(), "measured": [{"t_s": 0.0, "value": 1.0}] * 20_001})
    assert large_measured.status_code == 200
    assert client.post(f"{url}/residual-analysis", json={**_body(), "extra": 1}).status_code == 422
    wrong_draft = url.replace(url.split("/drafts/")[1].split("/")[0], "wrong-draft")
    assert client.post(f"{wrong_draft}/residual-analysis", json=_body()).status_code == 404


def test_route_refuses_a_run_that_did_not_succeed_and_a_tampered_series(api: Any) -> None:
    client, _, wid, _, _ = api
    failed_url, _ = _prepare_run(api, "failed")
    refused = client.post(f"{failed_url}/residual-analysis", json=_body())
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "RUN_NOT_SUCCEEDED"
    ok_url, job_id = _prepare_run(api)
    path = build_paths().data_root / "process_dynamic" / wid / job_id / "series.npz"
    path.write_bytes(path.read_bytes() + b"tamper")
    tampered = client.post(f"{ok_url}/residual-analysis", json=_body())
    assert tampered.status_code == 409 and tampered.json()["detail"]["code"] == "ARTIFACT_DIGEST_MISMATCH"
