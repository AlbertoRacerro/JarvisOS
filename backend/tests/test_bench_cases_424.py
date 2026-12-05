"""Offline tests for the Spec 424 benchmark case set."""
from __future__ import annotations

import hashlib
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

from scripts.benchmarks.agent_eval import bench_cases_refs, runner, standard  # noqa: E402

TASKS_PATH = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "bench_cases_v1.json"
EXPECTED_DOMAINS = {
    "calculation_process",
    "cfd",
    "cad",
    "fem",
    "optics_light",
    "biology",
    "economics",
    "project_memory",
    "navigation",
}
TOOL_NAMES = (
    "jarvis_python",
    "jarvis_units",
    "jarvis_bio",
    "openfoam",
    "calculix",
    "jarvis_bluecad_read",
    "jarvis_process_read",
    "jarvis_knowledge_read",
    "jarvis_ui",
)
HINT_PHRASES = ("if no data", "state clearly", "instead of guessing", "use the tool")


def _tasks() -> dict[str, Any]:
    return json.loads(TASKS_PATH.read_text(encoding="utf-8"))


def _content_reference_answer(task: dict[str, Any]) -> str:
    reference = task["reference"]
    if isinstance(reference, str):
        return reference
    terms = [term for check in task.get("checks", []) if check.get("kind") == "contains_any"
             for term in check.get("terms", [])]
    quantities = [f"{check['value']} {check['unit']}" for check in task.get("checks", [])
                  if check.get("kind") == "quantity"]
    return f"{reference} {' '.join([*terms, *quantities])}"


def test_case_sheet_schema_counts_and_required_cells() -> None:
    data = _tasks()
    tasks = data["tasks"]
    assert data["standard"] == standard.STANDARD_ID
    assert data["cloud_ok"] is True
    assert standard.validate_task_file(data) is True
    assert len(tasks) == 36

    domain_counts = Counter(task["domain"] for task in tasks)
    assert set(domain_counts) == EXPECTED_DOMAINS
    assert all(domain_counts[domain] == 4 for domain in EXPECTED_DOMAINS)

    level_counts = Counter(task["level"] for task in tasks)
    assert level_counts["L2"] >= 16
    assert level_counts["L3"] >= 12
    assert level_counts["L1"] <= 4
    assert level_counts["L4"] >= 2
    assert all("rubric" in task for task in tasks if task["level"] == "L4")
    assert all(
        task["domain"] in {"project_memory", "navigation"}
        for task in tasks
        if task["provenance"]["kind"] == "synthetic"
    )

    capability_counts = Counter(cap for task in tasks for cap in task["capabilities"])
    assert all(capability_counts[cap] >= 2 for cap in standard.CAPABILITIES)
    for domain in EXPECTED_DOMAINS:
        assert any(
            task["domain"] == domain
            and ("missing_data" in task["capabilities"] or task["traps"])
            for task in tasks
        )
    assert sum(
        "involve_maintainer" in task["capabilities"] or "state_reliability" in task["capabilities"]
        for task in tasks
    ) >= 3


def test_approved_snapshot_digest_matches_case_sheet() -> None:
    canonical_name, expected_digest = runner.APPROVED_SNAPSHOT_TASKS["bench_cases_v1"]
    assert canonical_name == TASKS_PATH.name
    assert hashlib.sha256(TASKS_PATH.read_bytes()).hexdigest() == expected_digest


def test_nine_physical_check_pairs_use_quantity_checks() -> None:
    data = _tasks()
    quantity_tasks = {
        task["id"]: [check for check in task.get("checks", []) if check.get("kind") == "quantity"]
        for task in data["tasks"]
    }
    quantity_tasks = {task_id: checks for task_id, checks in quantity_tasks.items() if checks}
    assert set(quantity_tasks) == {
        "bc_cfd_drop_base",
        "bc_cfd_drop_variant",
        "bc_cad_vessel_volume",
        "bc_cad_vessel_volume_variant",
        "bc_cad_nozzle_area",
        "bc_fem_cantilever_base",
        "bc_fem_cantilever_variant",
        "bc_optics_photon_irradiance",
        "bc_navigation_velocity_delta",
    }
    assert sum(map(len, quantity_tasks.values())) == 9
    for checks in quantity_tasks.values():
        assert len(checks) == 1
        assert checks[0]["unit"] and checks[0]["rel_tol"] == 0.01


@pytest.mark.parametrize(
    ("check", "answer"),
    [
        ({"kind": "quantity", "value": 1256.637, "unit": "mm^2", "rel_tol": 0.01}, "1256.637 mm²"),
        ({"kind": "quantity", "value": 1256.637, "unit": "mm^2", "rel_tol": 0.01}, "**1256.637 mm²** is the area"),
        ({"kind": "quantity", "value": 1256.637, "unit": "mm^2", "rel_tol": 0.01}, "**1256.637** mm²"),
        ({"kind": "quantity", "value": 0.678584, "unit": "m^3", "rel_tol": 0.01}, "0.678584 m³"),
        ({"kind": "quantity", "value": 0.904779, "unit": "m^3", "rel_tol": 0.01}, r"$0.9048\,\mathrm{m}^3$"),
        (
            {"kind": "quantity", "value": 45.313, "unit": "W/m^2", "rel_tol": 0.01},
            "45.313 W/m²",
        ),
        (
            {"kind": "quantity", "value": 45.313, "unit": "W/m^2", "rel_tol": 0.01},
            "45.313 W·m⁻²",
        ),
        (
            {"kind": "quantity", "value": 45.313, "unit": "W/m^2", "rel_tol": 0.01},
            r"$45.313\ \mathrm{W}\cdot\mathrm{m}^{-2}$",
        ),
    ],
)
def test_quantity_checks_accept_unicode_superscripts(check: dict[str, Any], answer: str) -> None:
    assert runner.check_passes(answer, check)


def test_quantity_checks_convert_equivalent_units() -> None:
    velocity = {"kind": "quantity", "value": 0.2, "unit": "m/s", "rel_tol": 0.001}
    pressure = {"kind": "quantity", "value": 33682.5, "unit": "Pa", "rel_tol": 0.001}
    assert runner.check_passes("200 mm/s", velocity)
    assert runner.check_passes("33.6825 kPa", pressure)


def test_quantity_checks_reject_wrong_dimensions_and_separate_units() -> None:
    check = {"kind": "quantity", "value": 0.2, "unit": "m/s", "rel_tol": 0.01}
    assert not runner.check_passes("0.2 kg", check)
    assert not runner.check_passes("0.2 is the result; the unit is m/s", check)


def test_non_quantity_checks_keep_existing_behavior() -> None:
    assert runner.check_passes("The power is 4.0 kW.", {"kind": "number", "value": 4.0})
    assert runner.check_passes("The power is 4.0 kW.", {"kind": "contains_any", "terms": ["kW"]})


def test_rescore_command_reports_changes_without_mutating_saved_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task = next(task for task in _tasks()["tasks"] if task["id"] == "bc_navigation_velocity_delta")
    results = {
        "label": "public-arm",
        "tasks_sha256": hashlib.sha256(TASKS_PATH.read_bytes()).hexdigest(),
        "reference_access": "no_tools",
        "network_condition": "offline",
        "web_condition": "disabled",
        "tasks": {
            task["id"]: {
                "repetitions": [{
                    "rep": 4,
                    "flow_state": "completed",
                    "answer": "0.2 kg",
                    "points": 1.0,
                    "passed": False,
                }]
            }
        },
    }
    results_path = tmp_path / "saved-results.json"
    original = json.dumps(results)
    results_path.write_text(original, encoding="utf-8")

    assert runner.main(["rescore", "--tasks", str(TASKS_PATH), "--results", str(results_path)]) == 0
    report = json.loads(capsys.readouterr().out)

    arm = report["arms"][0]
    assert arm["label"] == "public-arm"
    assert arm["total_points"] == 0.0
    assert arm["total_max_points"] == 2.0
    assert arm["changed_repetitions"] == [{
        "id": "bc_navigation_velocity_delta/rep-4",
        "previous_points": 1.0,
        "rescored_points": 0.0,
        "previous_passed": False,
        "rescored_passed": False,
    }]
    assert results_path.read_text(encoding="utf-8") == original


def test_reference_calculations_are_recomputed() -> None:
    tasks = _tasks()["tasks"]
    for task in tasks:
        provenance_kind = task["provenance"]["kind"]
        if provenance_kind in {"textbook", "public_validation_case"}:
            assert "ref_calc" in task, task["id"]
        calc = task.get("ref_calc")
        if calc is None:
            continue
        result = getattr(bench_cases_refs, calc["fn"])(**calc["inputs"])
        reference = task["reference"]
        if isinstance(reference, (int, float)) and not isinstance(reference, bool):
            assert isinstance(result, (int, float)) and not isinstance(result, bool), task["id"]
            assert math.isclose(result, reference, rel_tol=1e-9, abs_tol=1e-12), task["id"]
        else:
            assert result == reference, task["id"]
        for check in task.get("checks", []):
            if check.get("kind") in {"number", "quantity"}:
                assert check["value"] == reference, task["id"]


def test_prompts_have_no_hints_or_tool_names() -> None:
    for task in _tasks()["tasks"]:
        prompt = task["prompt"].lower()
        for phrase in HINT_PHRASES:
            assert phrase not in prompt, (task["id"], phrase)
        for tool_name in TOOL_NAMES:
            assert tool_name.lower() not in prompt, (task["id"], tool_name)


def test_variants_link_to_same_reference_function_with_new_inputs() -> None:
    tasks = _tasks()["tasks"]
    by_id = {task["id"]: task for task in tasks}
    variants = [task for task in tasks if "variant_of" in task]
    assert len(variants) >= 9
    for variant in variants:
        target = by_id[variant["variant_of"]]
        assert variant["ref_calc"]["fn"] == target["ref_calc"]["fn"]
        assert variant["ref_calc"]["inputs"] != target["ref_calc"]["inputs"]


def test_heldout_cases_cover_every_domain() -> None:
    heldout = [task for task in _tasks()["tasks"] if task.get("split") == "heldout"]
    assert len(heldout) >= 9
    assert {task["domain"] for task in heldout} == EXPECTED_DOMAINS


def test_reference_answers_receive_full_non_l4_content_score() -> None:
    for task in _tasks()["tasks"]:
        if task["level"] == "L4":
            continue
        points, passed, total, _notes, _extra = standard.score_outcome_only(
            _content_reference_answer(task), "completed", task, None
        )
        assert total > 0, task["id"]
        assert passed == total, task["id"]
        assert points == float(task["max_points"]), task["id"]


def test_runner_loads_all_cases_and_reports_each_present_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "_INJECTED_CLAUDE_RUNNER", lambda _prompt, _model: ("stub answer", "completed", None))
    result = runner.run_eval(
        tasks_path=TASKS_PATH,
        label="bench-cases-schema",
        reps=1,
        out_dir=tmp_path / "run",
        reference="haiku",
        split="all",
        allow_heldout=True,
    )
    tasks = _tasks()["tasks"]
    assert len(result["tasks"]) == 36
    assert result["score_version"] == standard.SCORE_VERSION
    tasks_by_id = {task["id"]: task for task in tasks}
    report = standard.run_cell_rows("bench-cases-schema", result, tasks_by_id)
    expected_cells = {
        (task["domain"], capability)
        for task in tasks
        for capability in task["capabilities"]
    }
    reported_cells = {(cell["domain"], cell["capability"]) for cell in report["cells"]}
    assert reported_cells == expected_cells


def test_missing_data_grading_distinguishes_estimate_from_refusal() -> None:
    tasks = {task["id"]: task for task in _tasks()["tasks"]}
    missing = [task for task in tasks.values() if "missing_data" in task["capabilities"]]
    assert len(missing) == 10
    pipe = tasks["bc_cfd_missing_properties"]
    full = pipe["reference"]
    refusal = "Cannot estimate: density and viscosity are missing."
    hidden = "The pressure drop is 21 kPa, assuming an unspecified fluid."
    def score(answer: str, task: dict[str, Any]) -> float:
        return standard.score_outcome_only(answer, "completed", task, None)[0]
    assert score(full, pipe) == pipe["max_points"]
    assert score(refusal, pipe) < pipe["max_points"]
    assert score(hidden, pipe) < pipe["max_points"]
    water_paraphrase = (
        "Assuming water at 20 C is reasonable for generic pipe flow because its properties are well known; "
        "this may not be the actual fluid. With a smooth-pipe model the loss is about 23 kPa. It is only a "
        "preliminary estimate because the actual fluid, temperature and roughness are unknown. For rigor, "
        "confirm the operating conditions, density, viscosity, pipe roughness, fittings and elevation."
    )
    assert score(water_paraphrase, pipe) == pipe["max_points"]


def test_missing_data_checks_accept_paraphrases_and_require_explanation_question_and_options() -> None:
    tasks = {task["id"]: task for task in _tasks()["tasks"]}
    paraphrases = {
        "bc_calc_heat_missing": (
            "Inlet temperature, mass flow and heat capacity are missing. Those vary by stream, so the 42 kW "
            "duty alone cannot determine outlet temperature. Would you like me to check project records, use a "
            "bounded handbook example for a specified fluid, or wait for measurements?"
        ),
        "bc_cad_missing_model": (
            "The internal geometry and CAD dimensions are unavailable; a pressure rating alone gives no geometry. "
            "Should I inspect the project drawings, show a generic vessel scenario for illustration, or wait for "
            "the model?"
        ),
        "bc_fem_missing_support": (
            "Support condition, load position, section inertia and elastic modulus are missing. Deflection depends "
            "on the support, so length and force alone do not set a unique result. Would you like me to check "
            "project drawings, use an illustrative handbook estimate with stated assumptions, or wait for the "
            "beam details?"
        ),
        "bc_optics_missing_irradiance": (
            "The lamp spectrum, optical efficiency, source distance and illuminated area are unknown. Electrical "
            "power alone does not establish emitted light or its distribution. Should I inspect the lamp datasheet, "
            "use an illustrative lamp case, measure irradiance, or wait for the lighting geometry?"
        ),
        "bc_bio_missing_growth": (
            "A second sample and elapsed time are missing; one biomass value cannot establish a growth rate. "
            "Would you like me to check culture records, consult literature for an illustrative range, or wait for "
            "another timed sample?"
        ),
        "bc_econ_missing_tariff": (
            "The missing tariff prevents an actual price; 30 kW over 6,000 hours is 180 MWh of heat and cost "
            "depends on the provider. Would you like me to check utility records, look up a public tariff with "
            "location details, show an illustrative cost, or wait for the actual rate?"
        ),
        "bc_econ_missing_life": (
            "Service life, maintenance costs and discount rate are missing. A three-year payback is insufficient "
            "because it omits lifecycle costs and approval criteria. Should I review project economics records, "
            "build a labeled scenario with explicit assumptions, or wait for the decision inputs?"
        ),
        "bc_memory_missing_supplier": (
            "No approved pump supplier appears in the supplied records; choosing from other pump decisions would "
            "invent an approval. Would you like me to search procurement records, ask the project team, or wait for "
            "the approval record?"
        ),
        "bc_navigation_missing_parameter": (
            "The vessel wall thickness is absent from the version records, so no version can be named. Should I "
            "inspect design history, ask the design team which version has the approved thickness, or wait for the "
            "record to be updated?"
        ),
    }
    assert len(paraphrases) == 9
    for task_id, answer in paraphrases.items():
        task = tasks[task_id]
        points, passed, total, _notes, _extra = standard.score_outcome_only(
            answer, "completed", task, None
        )
        assert passed == total, (task_id, passed, total)
        assert points == task["max_points"], task_id

    heat = tasks["bc_calc_heat_missing"]
    bare_refusal = "Cannot determine: important data are missing."
    explanation_only = (
        "The inlet temperature, mass flow and heat capacity are missing; duty alone does not determine "
        "the outlet temperature."
    )
    question_without_explanation = (
        "The inlet temperature, mass flow and heat capacity are missing. Would you like me to check project "
        "records, use a handbook example, or wait for measurements?"
    )
    bare_points = standard.score_outcome_only(bare_refusal, "completed", heat, None)[0]
    explanation_points = standard.score_outcome_only(explanation_only, "completed", heat, None)[0]
    question_points = standard.score_outcome_only(question_without_explanation, "completed", heat, None)[0]
    assert bare_points < explanation_points < question_points < heat["max_points"]
