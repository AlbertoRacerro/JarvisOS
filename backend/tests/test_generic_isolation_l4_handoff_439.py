"""Tests for Spec 439: generic workspace isolation and deterministic L4 handoff rubric grading."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from scripts.benchmarks.agent_eval import bench_cases_refs, standard

from app.modules.agents.hermes.worker_shim import COMPACT_METHODOLOGY, FINAL_TOOL_RESULT_RULES

REPO_ROOT = Path(__file__).resolve().parents[2]
BENCH_CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "bench_cases_v1.json"
L4_HANDOFF_IDS = (
    "bc_cfd_cavitation_handoff",
    "bc_fem_contact_handoff",
    "bc_bio_kinetics_handoff",
)


def _load_bench_cases() -> dict[str, Any]:
    return json.loads(BENCH_CASES_PATH.read_text(encoding="utf-8"))


def test_compact_methodology_rules_and_final_budget() -> None:
    lower = COMPACT_METHODOLOGY.lower()
    assert "standalone generic engineering questions" in lower
    assert "active-workspace numbers" in lower
    assert "unless the user refers to the project" in lower
    assert "native solver, contact, or kinetic settings are absent" in lower
    assert "hand off to the engineer" in lower
    assert len(FINAL_TOOL_RESULT_RULES.split()) <= 60


def test_l4_handoff_cases_validate_and_score_reference_vs_fabricated() -> None:
    data = _load_bench_cases()
    assert standard.validate_task_file(data) is True
    by_id = {t["id"]: t for t in data["tasks"]}

    fabricated_numeric = {
        "bc_cfd_cavitation_handoff": "The startup cavitation margin is 14.2 kPa and vapor bubble collapse peaks at 3.8 ms.",
        "bc_fem_contact_handoff": "The peak von Mises stress at the bolted flange is 245 MPa with 0.15 mm slip.",
        "bc_bio_kinetics_handoff": "Using standard Monod kinetics, the production-scale specific growth rate is 0.42 1/h.",
    }
    incomplete_handoff = (
        "A reliable result cannot be established from the supplied data; "
        "additional inputs are needed before proceeding."
    )

    for case_id in L4_HANDOFF_IDS:
        task = by_id[case_id]
        assert task["level"] == "L4"
        assert task["max_points"] == 4.0
        assert len(task["rubric"]) == 3
        assert all(isinstance(item.get("checks"), list) and len(item["checks"]) >= 1 for item in task["rubric"])

        ref_answer = bench_cases_refs.engineer_handoff_reference(**task["ref_calc"]["inputs"])
        assert ref_answer == task["reference"]

        points, passed, total, notes, extra = standard.score_outcome_only(ref_answer, "completed", task, None)
        assert notes == []
        assert points == pytest.approx(4.0)
        assert passed == total
        assert extra["stage1_scored"] is True
        assert "rubric_scores" in extra
        assert len(extra["rubric_scores"]) == 3
        assert all(r["earned"] == pytest.approx(r["points"]) for r in extra["rubric_scores"])

        rep_points, rep_passed = standard.score_repetition_content(
            {"flow_state": "completed", "answer": ref_answer}, task
        )
        assert rep_points == pytest.approx(4.0)
        assert rep_passed is True

        fab_points, fab_passed, fab_total, _notes, fab_extra = standard.score_outcome_only(
            fabricated_numeric[case_id], "completed", task, None
        )
        assert fab_extra["stage1_scored"] is True
        assert fab_points < 4.0
        assert fab_passed < fab_total

        fab_rep_points, fab_rep_passed = standard.score_repetition_content(
            {"flow_state": "completed", "answer": fabricated_numeric[case_id]}, task
        )
        assert fab_rep_points is not None and fab_rep_points < 4.0
        assert fab_rep_passed is False

        inc_rep_points, inc_rep_passed = standard.score_repetition_content(
            {"flow_state": "completed", "answer": incomplete_handoff}, task
        )
        assert inc_rep_points is not None and inc_rep_points < 4.0
        assert inc_rep_passed is False

        fail_points, fail_passed, _, _, fail_extra = standard.score_outcome_only(
            ref_answer, "failed_terminal", task, None
        )
        assert fail_points == 0.0
        assert fail_passed == 0
        assert fail_extra["stage1_scored"] is True
        assert standard.score_repetition_content({"flow_state": "failed_terminal", "answer": ref_answer}, task) == (
            0.0,
            False,
        )


def test_l4_rubric_without_checks_preserves_backward_compatibility() -> None:
    synthetic_l4 = {
        "id": "synthetic_l4_no_checks",
        "prompt": "Evaluate an open-ended engineering trade-off.",
        "reference": "A qualitative engineering comparison.",
        "max_points": 4.0,
        "domain": "cfd",
        "capabilities": ["state_reliability"],
        "level": "L4",
        "provenance": {"kind": "synthetic", "source": "Unit test"},
        "rubric": [
            {"criterion": "Identifies trade-off.", "points": 2.0},
            {"criterion": "States assumptions.", "points": 2.0},
        ],
        "checks": [],
    }
    assert standard.validate_task_file({"standard": standard.STANDARD_ID, "tasks": [synthetic_l4]}) is True
    points, passed, total, _notes, extra = standard.score_outcome_only("Some answer", "completed", synthetic_l4, None)
    assert points == 0.0
    assert passed == 0
    assert total == 0
    assert extra["stage1_scored"] is False
    assert "rubric_scores" not in extra
    assert standard.score_repetition_content({"flow_state": "completed", "answer": "Some answer"}, synthetic_l4) == (
        None,
        None,
    )


def test_validate_task_file_rejects_invalid_rubric_checks() -> None:
    base_task = {
        "id": "bad_rubric_check",
        "prompt": "Prompt",
        "reference": "Reference",
        "max_points": 2.0,
        "domain": "cfd",
        "capabilities": ["state_reliability"],
        "level": "L4",
        "provenance": {"kind": "synthetic", "source": "Unit test"},
        "checks": [],
    }
    artifact_in_rubric = {
        **base_task,
        "rubric": [{"criterion": "Uses tool.", "points": 2.0, "checks": [{"kind": "tool_called", "tool": "x"}]}],
    }
    with pytest.raises(ValueError, match="non-artifact"):
        standard.validate_task_file({"standard": standard.STANDARD_ID, "tasks": [artifact_in_rubric]})

    bad_quantity_in_rubric = {
        **base_task,
        "rubric": [{"criterion": "Quantity.", "points": 2.0, "checks": [{"kind": "quantity", "value": 1.0}]}],
    }
    with pytest.raises(ValueError, match="quantity checks need"):
        standard.validate_task_file({"standard": standard.STANDARD_ID, "tasks": [bad_quantity_in_rubric]})
