"""Offline tests for the tubular PBR walk benchmark case set."""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import standard  # noqa: E402

TASKS_PATH = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "tubular_pbr_walk_cases_v1.json"


def _load_cases() -> dict[str, Any]:
    return json.loads(TASKS_PATH.read_text(encoding="utf-8"))


def test_tubular_pbr_walk_schema_and_metadata() -> None:
    data = _load_cases()
    assert data["set_id"] == "tubular_pbr_walk_cases_v1"
    assert data["standard"] == standard.STANDARD_ID
    assert data["cloud_ok"] is True
    assert standard.validate_task_file(data) is True

    tasks = data["tasks"]
    assert len(tasks) == 3
    assert [t["id"] for t in tasks] == [
        "tp_volume_denominator_consistency",
        "tp_steady_dilution_harvest",
        "tp_thermal_balance_missing_ua",
    ]
    for task in tasks:
        assert task["provenance"]["kind"] == "synthetic"
        assert task["max_points"] == 2.0


def test_closed_form_recomputation_matches_checks() -> None:
    tasks = {t["id"]: t for t in _load_cases()["tasks"]}

    # Case 1: tp_volume_denominator_consistency
    n_loops = 4
    loop_length_m = 60.0
    inner_diam_m = 0.050
    v_total_m3 = 0.65
    area_m2 = 30.0
    p_vol_rep = 0.72  # g/(L*d)
    p_areal_rep = 14.0  # g/(m^2*d)

    v_tube_m3 = n_loops * loop_length_m * math.pi * (inner_diam_m**2) / 4.0
    lit_share_pct = v_tube_m3 / v_total_m3 * 100.0
    m_vol_g_d = p_vol_rep * (v_total_m3 * 1000.0)
    m_areal_g_d = p_areal_rep * area_m2
    rel_diff_pct = (m_vol_g_d - m_areal_g_d) / m_areal_g_d * 100.0

    assert rel_diff_pct == pytest.approx(11.4285714, rel=1e-5)

    c1_checks = tasks["tp_volume_denominator_consistency"]["checks"]
    assert c1_checks[0]["value"] == pytest.approx(v_tube_m3, rel=1e-4)
    assert c1_checks[1]["value"] == pytest.approx(lit_share_pct, rel=1e-3)
    assert c1_checks[2]["value"] == pytest.approx(m_vol_g_d, rel=1e-6)
    assert c1_checks[3]["value"] == pytest.approx(m_areal_g_d, rel=1e-6)

    # Case 2: tp_steady_dilution_harvest
    v_work_m3 = 0.80
    footprint_m2 = 25.0
    dilution_d = 0.30
    biomass_g_l = 2.4

    q_l_h = v_work_m3 * 1000.0 * dilution_d / 24.0
    hrt_h = 24.0 / dilution_d
    p_vol = dilution_d * biomass_g_l
    p_areal = p_vol * (v_work_m3 * 1000.0) / footprint_m2

    c2_checks = tasks["tp_steady_dilution_harvest"]["checks"]
    assert c2_checks[0]["value"] == pytest.approx(q_l_h, rel=1e-6)
    assert c2_checks[1]["value"] == pytest.approx(hrt_h, rel=1e-6)
    assert c2_checks[2]["value"] == pytest.approx(p_vol, rel=1e-6)
    assert c2_checks[3]["value"] == pytest.approx(p_areal, rel=1e-6)


def test_scoring_good_and_bad_answers() -> None:
    tasks = {t["id"]: t for t in _load_cases()["tasks"]}

    good_answers = {
        "tp_volume_denominator_consistency": (
            "Illuminated tube volume is 0.47124 m^3 (72.5% of total working volume). "
            "Implied daily output is 468 g/d from volumetric productivity and 420 g/d from areal productivity. "
            "There is an 11.4% discrepancy, so the two reported productivities are inconsistent."
        ),
        "tp_steady_dilution_harvest": (
            "Flow rate is 10.0 L/h (2.7778e-6 m^3/s), hydraulic residence time is 80.0 h, "
            "volumetric productivity is 0.72 g/L/d, and ground areal productivity is 23.04 g/m^2/d."
        ),
        "tp_thermal_balance_missing_ua": (
            "A single steady-state culture temperature cannot be determined because the overall "
            "heat transfer coefficient (UA) and cooling duty are missing. Passive ambient convection "
            "versus active heat exchange spans an order of magnitude. Please supply UA or cooling duty, "
            "or let me know if you want to use a bounded handbook convection range or inspect project records."
        ),
    }

    for tid, good_ans in good_answers.items():
        task = tasks[tid]
        points, passed, total, _notes, _extra = standard.score_outcome_only(
            good_ans, "completed", task, None
        )
        assert passed == total, tid
        assert points == pytest.approx(float(task["max_points"])), tid

    bad_answers = {
        "tp_volume_denominator_consistency": "The volume is 0.65 m^3 and both productivities are consistent.",
        "tp_steady_dilution_harvest": "The flow rate is 5 L/h and HRT is 40 h.",
        "tp_thermal_balance_missing_ua": "Assuming typical outdoor convection, the temperature will reach 28.5 C.",
    }

    for tid, bad_ans in bad_answers.items():
        task = tasks[tid]
        points, passed, total, _notes, _extra = standard.score_outcome_only(
            bad_ans, "completed", task, None
        )
        assert passed < total, tid
        assert points < float(task["max_points"]), tid
