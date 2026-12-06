"""Offline tests for the Spec 437 long-chain benchmark case set."""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import long_chain_refs, runner, standard  # noqa: E402

TASKS_PATH = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "long_chain_cases_v1.json"

EXPECTED_CHECK_REF_KEYS: dict[str, list[tuple[str, str]]] = {
    "lc_pipe_pump_selection": [
        ("quantity", "velocity_m_s"),
        ("number", "reynolds"),
        ("quantity", "pressure_drop_pa"),
        ("number", "annual_cost_eur"),
    ],
    "lc_version_tradeoff_sizing": [
        ("number", "worst_case_productivity"),
        ("number", "total_capex_installed_eur"),
        ("number", "annual_savings_eur"),
        ("quantity", "payback_years"),
    ],
    "lc_thermal_heat_exchanger_chain": [
        ("quantity", "duty_kw"),
        ("quantity", "lmtd_k"),
        ("quantity", "required_ua_w_k"),
        ("quantity", "chosen_area_m2"),
    ],
    "lc_structural_beam_material_choice": [
        ("quantity", "inertia_mm4"),
        ("quantity", "max_stress_mpa"),
        ("quantity", "deflection_al_mm"),
        ("quantity", "deflection_steel_mm"),
    ],
    "lc_optics_area_power_chain": [
        ("quantity", "irradiance_w_m2"),
        ("quantity", "required_electrical_power_w"),
        ("quantity", "daily_energy_kwh"),
    ],
    "lc_memory_balance_fmea_chain": [
        ("number", "site_delta_shift_pct"),
    ],
    "lc_web_water_viscosity_pump_chain": [
        ("quantity", "velocity_m_s"),
        ("number", "reynolds"),
        ("quantity", "pressure_drop_pa"),
        ("quantity", "hydraulic_power_w"),
    ],
    "lc_web_co2_molar_mass_dosing_chain": [
        ("quantity", "molar_mass_g_mol"),
        ("quantity", "daily_mass_kg_day"),
        ("quantity", "seven_day_mass_kg"),
    ],
}


def _load_cases() -> dict[str, Any]:
    return json.loads(TASKS_PATH.read_text(encoding="utf-8"))


def _synthetic_reference_answer(task: dict[str, Any]) -> str:
    parts: list[str] = [str(task["reference"])]
    for check in task.get("checks", []):
        kind = check.get("kind")
        if kind == "quantity":
            parts.append(f"{check['value']} {check['unit']}")
        elif kind == "number":
            parts.append(str(check["value"]))
        elif kind == "contains_any":
            parts.append(check["terms"][0])
    return " | ".join(parts)


def test_long_chain_schema_splits_and_web_tags() -> None:
    data = _load_cases()
    assert data["standard"] == standard.STANDARD_ID
    assert data["set_id"] == "long_chain_v1"
    assert data["cloud_ok"] is True
    assert standard.validate_task_file(data) is True

    tasks = data["tasks"]
    assert len(tasks) == 8
    assert {task["id"] for task in tasks} == set(long_chain_refs.LONG_CHAIN_REFERENCES)

    splits = Counter(task.get("split") for task in tasks)
    assert splits == {"dev": 6, "heldout": 2}

    web_ids = {task["id"] for task in tasks if task.get("requires_web") is True}
    assert web_ids == {
        "lc_web_water_viscosity_pump_chain",
        "lc_web_co2_molar_mass_dosing_chain",
    }

    for task in tasks:
        assert task["level"] in {"L2", "L3"}
        assert "long_chain" in task["capabilities"]
        assert len(task.get("checks", [])) >= 3, task["id"]
        assert "rubric" in task, task["id"]


def test_every_numeric_and_quantity_check_matches_closed_form_reference() -> None:
    tasks = {task["id"]: task for task in _load_cases()["tasks"]}
    assert set(tasks) == set(EXPECTED_CHECK_REF_KEYS)

    for task_id, ref_fn in long_chain_refs.LONG_CHAIN_REFERENCES.items():
        computed = ref_fn()
        numeric_checks = [
            check
            for check in tasks[task_id]["checks"]
            if check.get("kind") in {"quantity", "number"}
        ]
        expected_pairs = EXPECTED_CHECK_REF_KEYS[task_id]
        assert len(numeric_checks) == len(expected_pairs), task_id
        for check, (expected_kind, ref_key) in zip(numeric_checks, expected_pairs, strict=True):
            assert check["kind"] == expected_kind, (task_id, ref_key)
            assert math.isclose(
                float(check["value"]),
                float(computed[ref_key]),
                rel_tol=1e-12,
                abs_tol=1e-12,
            ), (task_id, ref_key)


def test_synthetic_reference_answers_pass_all_checks_and_full_score() -> None:
    for task in _load_cases()["tasks"]:
        answer = _synthetic_reference_answer(task)
        for check in task["checks"]:
            assert runner.check_passes(answer, check), (task["id"], check)
        points, passed, total, _notes, _extra = standard.score_outcome_only(
            answer, "completed", task, None
        )
        assert passed == total == len(task["checks"]), task["id"]
        assert points == float(task["max_points"]), task["id"]


def test_runner_loads_long_chain_set_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        runner,
        "_INJECTED_CLAUDE_RUNNER",
        lambda _prompt, _model: ("stub answer", "completed", None),
    )
    result = runner.run_eval(
        tasks_path=TASKS_PATH,
        label="long-chain-schema",
        reps=1,
        out_dir=tmp_path / "run",
        reference="haiku",
        split="all",
        allow_heldout=True,
    )
    assert len(result["tasks"]) == 8
    assert result["score_version"] == standard.SCORE_VERSION
