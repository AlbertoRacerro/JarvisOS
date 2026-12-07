"""Offline verification for flat_slab_pbr_cases_v1.json against bio_models.slab."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.modules.bio_models import slab

REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "flat_slab_pbr_cases_v1.json"
AGENT_EVAL_DIR = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval"
FORBIDDEN_MARKERS = ("zephyr", "/home/", "c:\\users\\")


def test_flat_slab_pbr_cases_validate_and_match_slab_model() -> None:
    if str(AGENT_EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_EVAL_DIR))
    import standard

    raw_text = CASES_PATH.read_text(encoding="utf-8")
    lowered = raw_text.lower()
    for marker in FORBIDDEN_MARKERS:
        assert marker not in lowered, f"Forbidden marker {marker!r} found in {CASES_PATH}"

    data = json.loads(raw_text)
    standard.validate_task_file(data)
    assert data["set_id"] == "flat_slab_pbr_cases_v1"
    assert data["standard"] == "bench-standard-v1"
    assert data["cloud_ok"] is True
    tasks = data["tasks"]
    assert len(tasks) == 3

    # Case 1 (L2): optical depth, transmitted incident PAR, and depth-averaged Monod light factor.
    tau = slab.optical_depth(extinction=60.0, biomass=1.5, depth_m=0.04)
    i_w = 0.85 * 800.0
    k_i = 150.0
    f_i = slab.response_average_tau(
        lambda irradiance: irradiance / (k_i + irradiance),
        i_w,
        tau,
        back_albedo=0.0,
    )
    l2_expected = [tau, i_w, f_i]
    for check, expected in zip(tasks[0]["checks"], l2_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-9)

    # Case 2 (L3): two-depth areal productivity and light-utilization ratio comparison.
    p_a1 = 1.20 * 0.025
    p_a2 = 0.45 * 0.080
    diff_pa = p_a2 - p_a1
    eta_1 = p_a1 / (0.90 * 600.0)
    eta_2 = p_a2 / (0.80 * 600.0)
    l3_expected = [p_a1, p_a2, diff_pa, eta_1 / eta_2]
    for check, expected in zip(tasks[1]["checks"], l3_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-9)

    # Case 3 (L4): missing extinction / wall transmittance, deterministic areal productivity.
    l4_expected = [0.80 * 0.03]
    for check, expected in zip(tasks[2]["checks"], l4_expected, strict=True):
        assert check["value"] == pytest.approx(expected, rel=1e-9)
