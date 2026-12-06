"""Offline verification for wave_mooring_cases_v1.json against RigidBodyWavesEvaluator."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_motion_waves_324 import motion_request

from app.modules.engineering.evaluator_contracts import EvaluationRequest
from app.modules.engineering.marine_motion import RigidBodyWavesEvaluator

REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "wave_mooring_cases_v1.json"
AGENT_EVAL_DIR = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval"
FORBIDDEN_MARKERS = ("zephyr", "/home/", "c:\\users\\")

BASE_PARAMS: dict[str, float] = {
    "mass_kg": 12000.0,
    "added_mass_surge_kg": 4500.0,
    "added_mass_heave_kg": 8000.0,
    "pitch_inertia_kg_m2": 95000.0,
    "waterplane_area_m2": 18.0,
    "gm_pitch_m": 1.2,
    "damping_surge_n_s_m": 2400.0,
    "damping_heave_n_s_m": 6500.0,
    "damping_pitch_n_m_s_rad": 18000.0,
    "mooring_kx_n_m": 18000.0,
    "mooring_kz_n_m": 0.0,
    "wave_amplitude_m": 0.85,
    "wave_period_s": 6.0,
    "water_density_kg_m3": 1025.0,
    "gravity_m_s2": 9.81,
}


def _eval_outputs(**overrides: float) -> dict[str, float]:
    params = dict(BASE_PARAMS, **overrides)
    evaluator = RigidBodyWavesEvaluator()
    req = EvaluationRequest.model_validate(motion_request("main", **params))
    res = evaluator.evaluate(req)
    assert res.status == "succeeded", res
    return {item.name: item.value.value for item in res.outputs}


def test_wave_mooring_bench_cases_validate_and_match_evaluator() -> None:
    if str(AGENT_EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_EVAL_DIR))
    import standard

    raw_text = CASES_PATH.read_text(encoding="utf-8")
    lowered = raw_text.lower()
    for marker in FORBIDDEN_MARKERS:
        assert marker not in lowered, f"Forbidden marker {marker!r} found in {CASES_PATH}"

    data = json.loads(raw_text)
    standard.validate_task_file(data)
    assert data["standard"] == "bench-standard-v1"
    assert data["cloud_ok"] is True
    tasks = data["tasks"]
    assert len(tasks) == 3

    l2_out = _eval_outputs()
    l2_expected = [
        l2_out["heave_rao"],
        l2_out["heave_amplitude"],
        l2_out["surge_amplitude"],
        l2_out["pitch_amplitude"],
        l2_out["heave_natural_period"],
        l2_out["mooring_tension"],
    ]
    for check, expected in zip(tasks[0]["checks"], l2_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-6)

    soft_out = _eval_outputs(mooring_kx_n_m=8000.0, wave_amplitude_m=1.0, wave_period_s=7.0)
    stiff_out = _eval_outputs(mooring_kx_n_m=32000.0, wave_amplitude_m=1.0, wave_period_s=7.0)
    l3_expected = [
        soft_out["surge_amplitude"],
        stiff_out["surge_amplitude"],
        soft_out["surge_amplitude"] - stiff_out["surge_amplitude"],
        soft_out["mooring_tension"],
        stiff_out["mooring_tension"],
        stiff_out["mooring_tension"] - soft_out["mooring_tension"],
    ]
    for check, expected in zip(tasks[1]["checks"], l3_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-6)

    l4_out = _eval_outputs(mooring_kx_n_m=18000.0, mooring_kz_n_m=0.0, wave_amplitude_m=0.9, wave_period_s=5.5)
    l4_expected = [
        l4_out["heave_rao"],
        l4_out["heave_amplitude"],
        l4_out["heave_natural_period"],
    ]
    for check, expected in zip(tasks[2]["checks"], l4_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-6)
