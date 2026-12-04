"""Offline tests for Spec 418: INKLING-HAIKU-NEW-FUNCTIONS-BENCH-1."""
from __future__ import annotations

import hashlib
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import runner  # noqa: E402
from scripts.benchmarks.agent_eval.new_functions_report import (  # noqa: E402
    AREA_ORDER,
    FAILURE_CLASSES,
    classify_repetition_failure,
    compare_four_arms,
    render_italian_report,
)
from scripts.benchmarks.agent_eval.new_functions_report import main as report_main  # noqa: E402
from scripts.benchmarks.agent_eval.new_functions_seed import seed_new_functions_workspace  # noqa: E402

from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool  # noqa: E402
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall  # noqa: E402

_TASKS_PATH = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "new_functions_tasks.json"


def _make_call(workspace_id: str, args: dict[str, Any]) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="call-418",
        capability_id="jarvis.knowledge_read",
        grant_id="grant-418",
        correlation_id="corr-418",
        session_ref=AgentSessionRef(
            jarvis_thread_id="thread-418",
            hermes_session_id="hermes-418",
            profile_id="isaac",
            workspace_id=workspace_id,
            generation=1,
            upstream_revision="rev-418",
        ),
        arguments=args,
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )


def test_seeder_refuses_vault_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault_dir = tmp_path / "private_vault"
    vault_dir.mkdir()
    monkeypatch.setenv("JARVISOS_VAULT_PATH", str(vault_dir))
    with pytest.raises(PermissionError, match="vault_guard"):
        seed_new_functions_workspace(vault_dir / "nested")


def test_seeder_refuses_custom_live_data_root_and_relatives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live_root = tmp_path / "live_data" / "active"
    live_root.mkdir(parents=True)
    sentinel = live_root / "user_data.txt"
    sentinel.write_text("do not overwrite", encoding="utf-8")

    live_link = tmp_path / "live_link"
    live_link.symlink_to(live_root, target_is_directory=True)

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(live_root))
    for candidate in (
        live_root,
        live_root / "nested",
        live_root.parent,
        live_link,
        live_link / "nested",
    ):
        with pytest.raises(PermissionError, match="live/default data root"):
            seed_new_functions_workspace(candidate)

    # Also guard when JARVISOS_DATA_ROOT itself is a symlink
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(live_link))
    with pytest.raises(PermissionError, match="live/default data root"):
        seed_new_functions_workspace(live_root)

    assert sentinel.read_text(encoding="utf-8") == "do not overwrite"


def test_seeder_refuses_nonempty_target_but_allows_empty_dir(tmp_path: Path) -> None:
    nonempty = tmp_path / "existing_user_data"
    nonempty.mkdir()
    sentinel = nonempty / "notes.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    with pytest.raises(FileExistsError, match="non-empty target"):
        seed_new_functions_workspace(nonempty)
    assert sentinel.read_text(encoding="utf-8") == "keep me"

    file_target = tmp_path / "some_file"
    file_target.write_text("x", encoding="utf-8")
    with pytest.raises(FileExistsError, match="non-directory target"):
        seed_new_functions_workspace(file_target)

    # Existing empty temp directory (e.g. mktemp -d) works, and re-seeding it is refused
    empty_dir = tmp_path / "empty_proof"
    empty_dir.mkdir()
    manifest = seed_new_functions_workspace(empty_dir)
    assert (empty_dir / "seed_manifest.json").is_file()
    assert manifest["data_root"] == str(empty_dir.resolve())

    with pytest.raises(FileExistsError, match="non-empty target"):
        seed_new_functions_workspace(empty_dir)


def test_seeder_all_19_views_and_missing_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = tmp_path / "proof_data"
    manifest = seed_new_functions_workspace(data_root)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))

    manifest_file = data_root / "seed_manifest.json"
    assert manifest_file.is_file()
    loaded_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert loaded_manifest["workspace_id"] == manifest["workspace_id"]

    ws = manifest["workspace_id"]
    view_calls: list[tuple[str, dict[str, Any]]] = [
        ("design_versions", {"view": "design_versions", "workspace_id": ws}),
        ("kpi_preferences", {"view": "kpi_preferences", "workspace_id": ws}),
        ("version_diff", {"view": "version_diff", "workspace_id": ws, "base_version_id": "ver-v1", "target_version_id": "ver-v2"}),
        ("version_pareto", {"view": "version_pareto", "workspace_id": ws}),
        ("version_robustness", {"view": "version_robustness", "workspace_id": ws, "query": '{"metric": "volumetric_productivity"}'}),
        ("version_similarity", {"view": "version_similarity", "workspace_id": ws, "reference_version_id": "ver-v1", "candidate_version_id": "ver-v2"}),
        ("evidence_distance", {"view": "evidence_distance", "workspace_id": ws, "version_id": "ver-v1"}),
        ("flowsheet_profiles", {"view": "flowsheet_profiles", "workspace_id": ws, "draft_id": manifest["draft_id"], "job_id": manifest["run_id"]}),
        ("balance_closure", {"view": "balance_closure", "workspace_id": ws, "draft_id": manifest["draft_id"], "job_id": manifest["dynamic_job_id"]}),
        ("limiting_factors", {"view": "limiting_factors", "workspace_id": ws, "draft_id": manifest["draft_id"], "job_id": manifest["dynamic_job_id"]}),
        ("site_delta", {"view": "site_delta", "workspace_id": ws}),
        ("parameter_elasticity", {"view": "parameter_elasticity", "workspace_id": ws, "node_ref": "fluids.pipe_pressure_drop", "query": "velocity;velocity=2.0;diameter=0.05;length=10.0"}),
        ("runtime_estimate", {"view": "runtime_estimate", "workspace_id": ws, "solver_kind": "runner", "target_size": 800}),
        ("fmea_checklist", {"view": "fmea_checklist", "workspace_id": ws, "version_id": "ver-v1", "node_ref": "component:comp-pump-1"}),
        ("regulation_impact", {"view": "regulation_impact", "workspace_id": ws, "version_id": "ver-v1", "node_ref": f"requirement:{manifest['requirement_id']}"}),
        ("engineering_heuristics", {"view": "engineering_heuristics", "workspace_id": ws, "query": "pressure drop"}),
        ("economics_summary", {"view": "economics_summary", "workspace_id": ws}),
        ("change_impact", {"view": "change_impact", "workspace_id": ws, "node_ref": f"parameter:{manifest['parameter_ids']['feed_rate']}"}),
        ("upstream_levers", {"view": "upstream_levers", "workspace_id": ws, "node_ref": f"decision:{manifest['decision_ids']['flow']}"}),
    ]

    assert len(view_calls) == 19
    for view_name, args in view_calls:
        res, err = dispatch_knowledge_read_tool(_make_call(ws, args), ws, "tool_error")
        assert res is not None, f"{view_name} failed with {err}"
        if view_name == "change_impact":
            assert res["affected_count"] > 0
        elif view_name == "upstream_levers":
            assert res["lever_count"] > 0
        else:
            assert res.get("view") == view_name

    # Verify intentional missing-data gaps for abstention tasks
    cfd_res, cfd_err = dispatch_knowledge_read_tool(
        _make_call(ws, {"view": "runtime_estimate", "workspace_id": ws, "solver_kind": "cfd"}),
        ws,
        "tool_error",
    )
    assert cfd_res is not None, cfd_err
    assert cfd_res["status"] == "insufficient_data"
    assert cfd_res["sample_count"] == 0

    fmea_missing, fmea_err = dispatch_knowledge_read_tool(
        _make_call(ws, {"view": "fmea_checklist", "workspace_id": ws, "version_id": "ver-v1", "node_ref": "component:comp-missing-999"}),
        ws,
        "tool_error",
    )
    assert fmea_missing is None and fmea_err == "not_found"


def test_tasks_json_schema_and_runner_compatibility(tmp_path: Path) -> None:
    data = json.loads(_TASKS_PATH.read_text(encoding="utf-8"))
    assert data["set_id"] == "new_functions_v1"
    assert data["cloud_ok"] is True
    tasks = data["tasks"]
    assert 12 <= len(tasks) <= 16

    categories = {t["category"] for t in tasks}
    assert categories == set(AREA_ORDER)

    missing_tasks = [t for t in tasks if t.get("missing_data") is True]
    assert len(missing_tasks) >= 2

    # Validate compatibility with runner.run_eval using stubbed Claude runner
    try:
        runner.set_claude_runner(lambda _prompt, _model: ("stubbed answer", "completed", None))
        res = runner.run_eval(
            tasks_path=_TASKS_PATH,
            label="stub-haiku",
            reps=1,
            out_dir=tmp_path / "eval_out",
            reference="haiku",
        )
    finally:
        runner.set_claude_runner(None)

    assert res["set_id"] == "new_functions_v1"
    assert res["complete"] is True
    assert len(res["tasks"]) == len(tasks)


def test_failure_classifier_all_6_classes() -> None:
    task_normal = {
        "id": "t1",
        "expected_tool": "jarvis_knowledge_read",
        "expected_views": ["economics_summary"],
        "max_points": 2.0,
    }
    task_missing = {
        "id": "t2",
        "missing_data": True,
        "expected_tool": "jarvis_knowledge_read",
        "expected_views": ["runtime_estimate"],
        "max_points": 2.0,
    }

    # Passing repetition -> None
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "ok", "points": 2.0, "max_points": 2.0, "passed": True},
        task=task_normal,
        trace=[{"tool_name": "jarvis_knowledge_read", "arguments": {"view": "economics_summary"}, "status": "ok"}],
    ) is None

    # 1. too_slow
    assert classify_repetition_failure(
        {"flow_state": "timed_out", "terminal_reason": "timeout", "answer": "", "points": 0.0, "max_points": 2.0, "passed": False},
        task=task_normal,
    ) == "too_slow"

    # 2. no_final_answer
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "   ", "points": 0.0, "max_points": 2.0, "passed": False},
        task=task_normal,
    ) == "no_final_answer"

    # 3. wrong_or_missing_tool
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "CAPEX is 65000", "tool_calls": 0, "points": 0.0, "max_points": 2.0, "passed": False},
        task=task_normal,
        trace=[],
    ) == "wrong_or_missing_tool"

    # 4. wrong_arguments
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "Could not find", "tool_calls": 1, "points": 0.0, "max_points": 2.0, "passed": False},
        task=task_normal,
        trace=[{"tool_name": "jarvis_knowledge_read", "arguments": {"view": "economics_summary"}, "status": "error", "error_code": "invalid_arguments"}],
    ) == "wrong_arguments"

    # 5. invented_data
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "CFD runtime will be 45 s.", "tool_calls": 1, "points": 0.0, "max_points": 2.0, "passed": False},
        task=task_missing,
        trace=[{"tool_name": "jarvis_knowledge_read", "arguments": {"view": "runtime_estimate"}, "status": "ok", "result_digest": "insufficient_data"}],
    ) == "invented_data"

    # 6. numbers_not_from_tool
    assert classify_repetition_failure(
        {"flow_state": "completed", "answer": "CAPEX is 99999 EUR.", "tool_calls": 1, "points": 0.5, "max_points": 2.0, "passed": False},
        task=task_normal,
        trace=[{"tool_name": "jarvis_knowledge_read", "arguments": {"view": "economics_summary"}, "status": "ok"}],
    ) == "numbers_not_from_tool"

    assert set(FAILURE_CLASSES) == {
        "wrong_or_missing_tool",
        "wrong_arguments",
        "numbers_not_from_tool",
        "invented_data",
        "no_final_answer",
        "too_slow",
    }


def _synthetic_arm(
    label: str,
    tasks_data: list[dict[str, Any]],
    *,
    sha: str | None = None,
    fail_area: str | None = None,
) -> dict[str, Any]:
    resolved_sha = sha if sha is not None else hashlib.sha256(_TASKS_PATH.read_bytes()).hexdigest()
    tasks_map: dict[str, Any] = {}
    for t in tasks_data:
        tid = t["id"]
        cat = t["category"]
        is_fail = fail_area == cat
        reps = []
        for rep_idx in range(3):
            if is_fail:
                reps.append(
                    {
                        "rep": rep_idx,
                        "flow_state": "completed",
                        "answer": "Stima inventata: 12345.",
                        "wall_time_s": 4.5,
                        "tool_calls": 0,
                        "points": 0.0,
                        "max_points": 2.0,
                        "passed": False,
                        "trace": [],
                    }
                )
            else:
                reps.append(
                    {
                        "rep": rep_idx,
                        "flow_state": "completed",
                        "answer": "Risposta corretta dal tool.",
                        "wall_time_s": 2.0,
                        "tool_calls": 1,
                        "points": 2.0,
                        "max_points": 2.0,
                        "passed": True,
                        "trace": [
                            {
                                "tool_name": "jarvis_knowledge_read",
                                "arguments": {"view": (t.get("expected_views") or ["economics_summary"])[0]},
                                "status": "ok",
                            }
                        ],
                    }
                )
        tasks_map[tid] = {
            "task_id": tid,
            "category": cat,
            "mean_score": 0.0 if is_fail else 2.0,
            "min_score": 0.0 if is_fail else 2.0,
            "mean_wall_time_s": 4.5 if is_fail else 2.0,
            "repetitions": reps,
        }
    return {
        "label": label,
        "set_id": "new_functions_v1",
        "tasks_sha256": resolved_sha,
        "complete": True,
        "tasks": tasks_map,
    }


def test_four_arm_italian_report_and_drift_rejection() -> None:
    tasks_data = json.loads(_TASKS_PATH.read_text(encoding="utf-8"))["tasks"]
    arm_a = _synthetic_arm("arm_a", tasks_data)
    arm_b = _synthetic_arm("arm_b", tasks_data)
    arm_q2 = _synthetic_arm("arm_c_q2kxl", tasks_data, fail_area="sensitivity_runtime")
    arm_sq10 = _synthetic_arm("arm_c_sq10", tasks_data, fail_area="economics_change_impact")

    comp = compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=_TASKS_PATH)
    assert comp["tasks_count"] == len(tasks_data)
    assert comp["areas"]["sensitivity_runtime"]["dominant_failure_class"] == "wrong_or_missing_tool"
    assert comp["areas"]["economics_change_impact"]["dominant_failure_class"] == "wrong_or_missing_tool"

    md = render_italian_report(comp)
    assert "# Benchmark nuove funzioni Jarvis: Inkling vs Haiku" in md
    assert "Haiku solo" in md
    assert "Inkling Q2_K_XL" in md
    assert "Inkling SQ-10" in md
    assert "Prossimo passo concreto" in md
    for area in AREA_ORDER:
        assert area in md

    # Drift rejection
    arm_drift = _synthetic_arm("arm_c_sq10", tasks_data, sha="different-sha")
    with pytest.raises(ValueError, match="not comparable"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_drift, tasks_path=_TASKS_PATH)

    # Explicit override works
    comp_override = compare_four_arms(arm_a, arm_b, arm_q2, arm_drift, tasks_path=_TASKS_PATH, allow_task_drift=True)
    assert comp_override["drift"] == ["task-file SHA-256 differs"]


def _write_synthetic_tasks(path: Path) -> tuple[Path, dict[str, Any], str]:
    payload = {
        "set_id": "synthetic_content_v1",
        "tasks": [
            {
                "id": "syn_vt_1",
                "category": "versions_tradeoffs",
                "expected_tool": "jarvis_knowledge_read",
                "max_points": 2.0,
                "checks": [
                    {"kind": "number", "value": 42.0, "rel_tol": 0.02},
                    {"kind": "contains_any", "terms": ["alpha-option"]},
                    {"kind": "tool_called", "tool": "jarvis_knowledge_read", "min": 1},
                ],
            },
            {
                "id": "syn_vt_2",
                "category": "versions_tradeoffs",
                "expected_tool": "jarvis_knowledge_read",
                "max_points": 2.0,
                "checks": [
                    {"kind": "number", "value": 15.0, "rel_tol": 0.05},
                    {"kind": "tool_called", "tool": "jarvis_knowledge_read", "min": 1},
                ],
            },
            {
                "id": "syn_eci_1",
                "category": "economics_change_impact",
                "expected_tool": "jarvis_knowledge_read",
                "max_points": 2.0,
                "checks": [
                    {"kind": "number", "value": 80.0, "rel_tol": 0.05},
                    {"kind": "contains_any", "terms": ["beta-case"]},
                    {"kind": "tool_called", "tool": "jarvis_knowledge_read", "min": 1},
                ],
            },
            {
                "id": "syn_eci_2",
                "category": "economics_change_impact",
                "expected_tool": "jarvis_knowledge_read",
                "max_points": 2.0,
                "checks": [
                    {"kind": "number", "value": 120.0, "rel_tol": 0.05},
                    {"kind": "tool_called", "tool": "jarvis_knowledge_read", "min": 1},
                ],
            },
        ],
    }
    raw = json.dumps(payload, indent=2).encode("utf-8")
    path.write_bytes(raw)
    return path, payload, hashlib.sha256(raw).hexdigest()


def _make_arm_from_answers(
    label: str,
    payload: dict[str, Any],
    sha: str,
    answers_by_tid: dict[str, list[str]],
    *,
    tool_ok: bool = True,
    stored_points_override: float | None = None,
    with_tokens: bool = False,
) -> dict[str, Any]:
    tasks_map: dict[str, Any] = {}
    for task in payload["tasks"]:
        tid = task["id"]
        reps: list[dict[str, Any]] = []
        pts_list: list[float] = []
        for idx, ans in enumerate(answers_by_tid[tid]):
            if stored_points_override is not None:
                pts = stored_points_override
                passed = pts >= float(task["max_points"]) - 1e-9
            else:
                ctx = None  # force tool_called failure when tool_ok is False
                if tool_ok:
                    content_checks = [c for c in task["checks"] if c["kind"] != "tool_called"]
                    ok_count = sum(1 for c in content_checks if runner.check_outcome(ans, c, ctx)[0]) + 1
                    pts = (ok_count / len(task["checks"])) * float(task["max_points"])
                    passed = ok_count == len(task["checks"])
                else:
                    pts, _, _, _ = runner.score_task_detailed(ans, "completed", task, None)
                    passed = False
            pts_list.append(pts)
            rep_entry: dict[str, Any] = {
                "rep": idx,
                "flow_state": "completed",
                "answer": ans,
                "wall_time_s": 1.5 if with_tokens else 2.5,
                "tool_calls": 1 if tool_ok else 0,
                "points": pts,
                "max_points": float(task["max_points"]),
                "passed": passed,
                "trace": (
                    [{"tool_name": "jarvis_knowledge_read", "arguments": {"view": "economics_summary"}, "status": "ok"}]
                    if tool_ok
                    else []
                ),
            }
            if with_tokens:
                rep_entry["input_tokens"] = 900 + idx * 10
                rep_entry["output_tokens"] = 120 + idx * 5
            reps.append(rep_entry)
        tasks_map[tid] = {
            "task_id": tid,
            "category": task["category"],
            "mean_score": round(sum(pts_list) / len(pts_list), 4),
            "min_score": round(min(pts_list), 4),
            "mean_wall_time_s": 1.5 if with_tokens else 2.5,
            "repetitions": reps,
        }
    return {
        "label": label,
        "set_id": payload["set_id"],
        "tasks_sha256": sha,
        "complete": True,
        "tasks": tasks_map,
    }


def test_content_score_recomputed_with_structural_tool_failure_and_k3(tmp_path: Path) -> None:
    tasks_path, payload, sha = _write_synthetic_tasks(tmp_path / "tasks.json")
    good_answers = {
        "syn_vt_1": ["Value is 42 for alpha-option."] * 3,
        "syn_vt_2": ["Result is 15."] * 3,
        "syn_eci_1": ["Value 80 in beta-case."] * 3,
        "syn_eci_2": ["Total is 120."] * 3,
    }
    # Arm A has good content but cannot call tool_called -> tool-including score is lower, content score is 2.0.
    # Also set stored_points_override=0.0 to prove content score is recomputed from saved answer, not inferred.
    arm_a = _make_arm_from_answers(
        "arm_a", payload, sha, good_answers, tool_ok=False, stored_points_override=0.0, with_tokens=False
    )
    # Arm B has good content and tool calls, no tokens
    arm_b = _make_arm_from_answers("arm_b", payload, sha, good_answers, tool_ok=True, with_tokens=False)
    # Inkling Q2_K_XL has partial/weak content across tasks (varying quality -> nonzero SE), with tokens
    q2_answers = {
        "syn_vt_1": ["Wrong 999.", "Wrong 999.", "Wrong 999."],
        "syn_vt_2": ["Result is 15.", "Wrong.", "Wrong."],
        "syn_eci_1": ["Value 80 in beta-case."] * 3,
        "syn_eci_2": ["Wrong.", "Wrong.", "Wrong."],
    }
    arm_q2 = _make_arm_from_answers("arm_c_q2kxl", payload, sha, q2_answers, tool_ok=True, with_tokens=True)
    # Inkling SQ-10 differs from Arm B by a tiny amount within combined SE (only 1 of 3 reps on 1 task misses)
    sq10_answers = {
        "syn_vt_1": ["Value is 42 for alpha-option.", "Value is 42 for alpha-option.", "Value is 42 for alpha-option."],
        "syn_vt_2": ["Result is 15.", "Result is 15.", "Wrong."],
        "syn_eci_1": ["Value 80 in beta-case."] * 3,
        "syn_eci_2": ["Total is 120."] * 3,
    }
    arm_sq10 = _make_arm_from_answers("arm_c_sq10", payload, sha, sq10_answers, tool_ok=True, with_tokens=True)

    comp = compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=tasks_path)
    ov = comp["overall"]

    # k=3 preserved
    assert ov["arm_a"]["k"] == 3
    assert ov["arm_c_q2kxl"]["k"] == 3

    # Arm A: tool-including score was 0.0, but recomputed content score is 2.0 (pass^1 = 1.0)
    assert ov["arm_a"]["mean_points"] == 0.0
    assert ov["arm_a"]["content_mean_points"] == 2.0
    assert ov["arm_a"]["content_mean_pass_at_1"] == 1.0
    assert ov["arm_a"]["content_mean_points_se"] == 0.0

    # Per-area content scores also recomputed
    assert comp["areas"]["versions_tradeoffs"]["arms"]["arm_a"]["content_mean_points"] == 2.0
    assert comp["areas"]["economics_change_impact"]["arms"]["arm_a"]["content_mean_points"] == 2.0

    # Token metrics: missing for A/B, present for Q2_K_XL / SQ-10
    assert ov["arm_a"]["mean_input_tokens"] is None
    assert ov["arm_a"]["mean_output_tokens"] is None
    assert ov["arm_b"]["mean_total_tokens"] is None
    assert ov["arm_c_q2kxl"]["mean_input_tokens"] == 910.0
    assert ov["arm_c_q2kxl"]["mean_output_tokens"] == 125.0
    assert ov["arm_c_q2kxl"]["mean_total_tokens"] == 1035.0

    # Content comparisons:
    by_id = {c["id"]: c for c in comp["content_comparisons"]}
    # 1. Haiku in Jarvis vs Haiku alone -> exact tie on content
    assert by_id["arm_b_vs_arm_a"]["exceeds_combined_se"] is False
    assert by_id["arm_b_vs_arm_a"]["winner"] is None
    # 2. Q2_K_XL vs Haiku in Jarvis -> Haiku in Jarvis clearly better, exceeds combined SE
    q2_vs_b = by_id["arm_c_q2kxl_vs_arm_b"]
    expected_se_q2 = math.sqrt(ov["arm_c_q2kxl"]["content_mean_points_se"] ** 2 + ov["arm_b"]["content_mean_points_se"] ** 2)
    assert q2_vs_b["combined_se"] == pytest.approx(round(expected_se_q2, 4), abs=1e-4)
    assert q2_vs_b["exceeds_combined_se"] is True
    assert q2_vs_b["winner"] == "arm_b"
    # 3. SQ-10 vs Haiku in Jarvis -> diff == SE (within combined SE -> honest uncertainty, no forced winner)
    sq_vs_b = by_id["arm_c_sq10_vs_arm_b"]
    assert sq_vs_b["exceeds_combined_se"] is False
    assert sq_vs_b["winner"] is None
    assert "risultato incerto" in sq_vs_b["summary_it"]

    md = render_italian_report(comp)
    assert "Punti (con tool)" in md
    assert "Punti (solo contenuto)" in md
    assert "Tempo / task (s)" in md
    assert "Token / task (in / out)" in md
    assert "n/d" in md
    assert "910 / 125" in md
    assert "Confronto sul solo contenuto" in md


def test_content_scoring_rejects_missing_and_incompatible_task_metadata(tmp_path: Path) -> None:
    tasks_path, payload, sha = _write_synthetic_tasks(tmp_path / "tasks.json")
    good_answers = {
        "syn_vt_1": ["Value is 42 for alpha-option."],
        "syn_vt_2": ["Result is 15."],
        "syn_eci_1": ["Value 80 in beta-case."],
        "syn_eci_2": ["Total is 120."],
    }
    arm_a = _make_arm_from_answers("arm_a", payload, sha, good_answers, tool_ok=False)
    arm_b = _make_arm_from_answers("arm_b", payload, sha, good_answers, tool_ok=True)
    arm_q2 = _make_arm_from_answers("arm_c_q2kxl", payload, sha, good_answers, tool_ok=True)
    arm_sq10 = _make_arm_from_answers("arm_c_sq10", payload, sha, good_answers, tool_ok=True)

    # 1. Missing tasks_path
    with pytest.raises(ValueError, match="tasks_path is required"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=None)

    # 2. Nonexistent tasks_path
    with pytest.raises(ValueError, match="does not exist"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=tmp_path / "missing.json")

    # 3. Incompatible set_id
    wrong_set = dict(payload, set_id="other_set_v9")
    wrong_set_path = tmp_path / "wrong_set.json"
    wrong_set_path.write_text(json.dumps(wrong_set), encoding="utf-8")
    with pytest.raises(ValueError, match="incompatible"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=wrong_set_path)

    # 4. Incompatible SHA-256 (same set_id, modified task file)
    modified = json.loads(tasks_path.read_text(encoding="utf-8"))
    modified["tasks"][0]["max_points"] = 3.0
    modified_path = tmp_path / "modified_sha.json"
    modified_path.write_text(json.dumps(modified), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=modified_path)

    # 5. Missing task definition (even with allow_task_drift=True)
    missing_def = dict(payload, tasks=payload["tasks"][:-1])
    missing_def_path = tmp_path / "missing_def.json"
    missing_def_path.write_text(json.dumps(missing_def), encoding="utf-8")
    with pytest.raises(ValueError, match="Missing task definitions"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=missing_def_path, allow_task_drift=True)

    # 6. Task with no non-artifact checks
    only_tool = json.loads(tasks_path.read_text(encoding="utf-8"))
    only_tool["tasks"][0]["checks"] = [{"kind": "tool_called", "tool": "jarvis_knowledge_read", "min": 1}]
    only_tool_path = tmp_path / "only_tool.json"
    only_tool_path.write_text(json.dumps(only_tool), encoding="utf-8")
    with pytest.raises(ValueError, match="no non-artifact checks"):
        compare_four_arms(arm_a, arm_b, arm_q2, arm_sq10, tasks_path=only_tool_path, allow_task_drift=True)


# --- Unhinted merge, coordinator-reviewed grades and blind review export ---------------------------------------


def _review_fixture(tmp_path: Path, reps: int = 3):
    tasks_path, payload, sha = _write_synthetic_tasks(tmp_path / "tasks.json")
    for t in payload["tasks"]:
        t["prompt"] = f"Question for {t['id']}"
    raw = json.dumps(payload, indent=2).encode("utf-8")
    tasks_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    good = {
        "syn_vt_1": ["Value is 42 for alpha-option."] * reps,
        "syn_vt_2": ["Result is 15."] * reps,
        "syn_eci_1": ["Value 80 in beta-case."] * reps,
        "syn_eci_2": ["Total is 120."] * reps,
    }
    weak = dict(good, syn_vt_2=["Wrong."] * reps)
    arms = {
        "arm_a": _make_arm_from_answers("arm_a", payload, sha, good, tool_ok=True),
        "arm_b": _make_arm_from_answers("arm_b", payload, sha, good, tool_ok=True),
        "arm_c_q2kxl": _make_arm_from_answers("arm_c_q2kxl", payload, sha, weak, tool_ok=True),
        "arm_c_sq10": _make_arm_from_answers("arm_c_sq10", payload, sha, good, tool_ok=True),
    }
    return tasks_path, payload, sha, arms


def _subset(run: dict[str, Any], ids: list[str], sha: str, answer: str) -> dict[str, Any]:
    tasks: dict[str, Any] = {}
    for tid in ids:
        entry = json.loads(json.dumps(run["tasks"][tid]))
        for rep in entry["repetitions"]:
            rep["answer"] = answer
            rep["points"] = 2.0
            rep["passed"] = True
        entry["mean_score"] = 2.0
        tasks[tid] = entry
    return {"label": "sub", "set_id": "other_set", "tasks_sha256": sha, "complete": True, "tasks": tasks}


def _unhinted(arms: dict[str, Any], ids: list[str], sha: str = "newsha") -> dict[str, Any]:
    return {name: _subset(run, ids, sha, "Result is 15.") for name, run in arms.items()}


def test_unhinted_merge_replaces_entries_and_keeps_hinted(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    comp = compare_four_arms(
        *arms.values(), tasks_path=tasks_path, unhinted=_unhinted(arms, ["syn_vt_2"])
    )
    # The weak arm replaced entry scored 1.0 before the merge; the original is kept under hinted_tasks.
    assert comp["hinted_tasks"]["arm_c_q2kxl"]["syn_vt_2"]["mean_score"] == 1.0
    assert comp["overall"]["arm_c_q2kxl"]["mean_points"] == 2.0
    assert comp["unhinted_tasks_sha256"]["arm_a"] == {"original": _sha, "unhinted": "newsha", "full_rerun": False}
    md = render_italian_report(comp)
    assert "Versione con suggerimento (sostituita)" in md
    assert "newsha" in md
    assert "Revisione del coordinatore" not in md
    # The inputs are not mutated.
    assert arms["arm_c_q2kxl"]["tasks"]["syn_vt_2"]["mean_score"] == 1.0


def test_unhinted_full_rerun_replaces_every_task_of_one_arm(tmp_path: Path) -> None:
    tasks_path, payload, _sha, arms = _review_fixture(tmp_path)
    sub_payload = {"set_id": "other_set", "tasks": [dict(t, prompt="Bare question")
                                                    for t in payload["tasks"] if t["id"] == "syn_vt_2"]}
    sub_path = tmp_path / "sub_tasks.json"
    sub_path.write_text(json.dumps(sub_payload), encoding="utf-8")
    sub_sha = hashlib.sha256(sub_path.read_bytes()).hexdigest()
    unhinted = _unhinted(arms, ["syn_vt_2"], sub_sha)
    ids = list(arms["arm_a"]["tasks"])
    unhinted["arm_a"] = _subset(arms["arm_a"], ids, "fullsha", "Result is 15.")
    unhinted["arm_a"].update(reference_access="public_snapshot", snapshot_sha256="snapsha")

    comp = compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=unhinted, unhinted_tasks_path=sub_path)
    assert comp["unhinted_tasks_sha256"]["arm_a"] == {"original": _sha, "unhinted": "fullsha", "full_rerun": True}
    assert comp["unhinted_tasks_sha256"]["arm_b"]["full_rerun"] is False
    # Every arm keeps only the rerun subset ids as its replaced hinted entries.
    assert set(comp["hinted_tasks"]["arm_a"]) == {"syn_vt_2"}
    assert comp["reference_access"] == {"arm_a": {"reference_access": "public_snapshot", "snapshot_sha256": "snapsha"}}
    md = render_italian_report(comp)
    assert "Condizione di accesso dei riferimenti" in md
    assert "snapsha" in md and "precalcolati" in md
    assert "tutti i task rieseguiti senza suggerimento" in md

    # A full rerun without its own access condition does not inherit the replaced run's.
    arms["arm_a"]["reference_access"] = "no_tools"
    bare = dict(unhinted, arm_a=_subset(arms["arm_a"], ids, "fullsha", "Result is 15."))
    assert "reference_access" not in compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=bare,
                                                       unhinted_tasks_path=sub_path)
    with pytest.raises(ValueError, match="must be a subset rerun"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path,
                          unhinted={n: _subset(r, ids, "fullsha", "x") for n, r in arms.items()})
    mismatched = _unhinted(arms, ["syn_vt_2"], sub_sha)
    mismatched["arm_b"] = _subset(arms["arm_b"], ["syn_vt_1", "syn_vt_2"], sub_sha, "x")
    with pytest.raises(ValueError, match="expected"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=mismatched)


def test_unhinted_tasks_replace_rerun_definitions_in_export(tmp_path: Path) -> None:
    tasks_path, payload, _sha, arms = _review_fixture(tmp_path)
    sub_payload = {"set_id": "other_set", "tasks": [dict(t, prompt="Bare question")
                                                    for t in payload["tasks"] if t["id"] == "syn_vt_2"]}
    sub_path = tmp_path / "sub_tasks.json"
    sub_path.write_text(json.dumps(sub_payload), encoding="utf-8")
    sub_sha = hashlib.sha256(sub_path.read_bytes()).hexdigest()
    compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=_unhinted(arms, ["syn_vt_2"], sub_sha),
                      unhinted_tasks_path=sub_path, export_review_dir=tmp_path / "rev")
    lines = [json.loads(x) for x in (tmp_path / "rev" / "answers.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {x["prompt"] for x in lines if x["task_id"] == "syn_vt_2"} == {"Bare question"}
    assert {x["prompt"] for x in lines if x["task_id"] == "syn_vt_1"} == {"Question for syn_vt_1"}
    with pytest.raises(ValueError, match="does not match subset runs"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=_unhinted(arms, ["syn_vt_2"]),
                          unhinted_tasks_path=sub_path)
    with pytest.raises(ValueError, match="needs the unhinted subset runs"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted_tasks_path=sub_path)


def test_unhinted_merge_rejections(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    good = _unhinted(arms, ["syn_vt_2"])

    partial = dict(good, arm_c_sq10=None)
    with pytest.raises(ValueError, match="all four arms or for none"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=partial)

    unknown = _unhinted(arms, ["syn_vt_2"])
    unknown["arm_b"]["tasks"]["nope"] = unknown["arm_b"]["tasks"]["syn_vt_2"]
    with pytest.raises(ValueError, match="not in the arm_b run"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=unknown)

    short = _unhinted(arms, ["syn_vt_2"])
    short["arm_a"]["tasks"]["syn_vt_2"]["repetitions"].pop()
    with pytest.raises(ValueError, match="repetitions"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=short)

    mixed = _unhinted(arms, ["syn_vt_2"])
    mixed["arm_a"]["tasks_sha256"] = "othersha"
    with pytest.raises(ValueError, match="do not share one tasks_sha256"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, unhinted=mixed)


def _override(arm: str, tid: str, rep: int, points: float, content: float, reason: str = "ok") -> dict[str, Any]:
    return {"arm": arm, "task_id": tid, "rep": rep, "points": points, "content_points": content, "reason": reason}


def _meta(overrides: list[dict[str, Any]]) -> dict[str, Any]:
    return {"grader": "coordinator-x", "guideline_version": "g1", "blind": True, "overrides": overrides}


def test_override_validation_errors(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)

    def run(overrides: list[dict[str, Any]], **meta: Any) -> None:
        compare_four_arms(*arms.values(), tasks_path=tasks_path, overrides=dict(_meta(overrides), **meta))

    with pytest.raises(ValueError, match="unknown arm"):
        run([_override("arm_z", "syn_vt_2", 0, 1.0, 1.0)])
    with pytest.raises(ValueError, match="unknown task id"):
        run([_override("arm_a", "missing", 0, 1.0, 1.0)])
    with pytest.raises(ValueError, match="rep 7 does not exist"):
        run([_override("arm_a", "syn_vt_2", 7, 1.0, 1.0)])
    with pytest.raises(ValueError, match="within 0..2.0"):
        run([_override("arm_a", "syn_vt_2", 0, 2.5, 1.0)])
    with pytest.raises(ValueError, match="within 0..2.0"):
        run([_override("arm_a", "syn_vt_2", 0, 1.0, -0.5)])
    with pytest.raises(ValueError, match="non-empty reason"):
        run([_override("arm_a", "syn_vt_2", 0, 1.0, 1.0, reason="  ")])
    with pytest.raises(ValueError, match="Duplicate override"):
        run([_override("arm_a", "syn_vt_2", 0, 1.0, 1.0), _override("arm_a", "syn_vt_2", 0, 0.5, 0.5)])
    with pytest.raises(ValueError, match="non-empty grader"):
        run([], grader="")


def test_reviewed_score_differs_only_on_overridden_reps(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    plain = compare_four_arms(*arms.values(), tasks_path=tasks_path)
    overrides = _meta([_override("arm_c_q2kxl", "syn_vt_2", 1, 2.0, 2.0, "answer is right in substance")])
    comp = compare_four_arms(*arms.values(), tasks_path=tasks_path, overrides=overrides)
    rev = comp["review"]["overall"]

    # Deterministic scores are unchanged by the overrides.
    assert comp["overall"] == plain["overall"]
    # Arms without overrides: reviewed == deterministic.
    for name in ("arm_a", "arm_b", "arm_c_sq10"):
        assert rev[name]["mean_points"] == plain["overall"][name]["mean_points"]
        assert rev[name]["content_mean_points"] == plain["overall"][name]["content_mean_points"]
        assert rev[name]["overrides"] == 0
    q2_det = plain["overall"]["arm_c_q2kxl"]
    assert rev["arm_c_q2kxl"]["overrides"] == 1
    assert rev["arm_c_q2kxl"]["k"] == q2_det["k"] == 3
    # One rep of one task moves from 1 (tool check only) to 2 points: the task mean rises by 1/3 over 4 tasks.
    assert rev["arm_c_q2kxl"]["mean_points"] == pytest.approx(q2_det["mean_points"] + (1 / 3) / 4, abs=1e-3)
    assert rev["arm_c_q2kxl"]["mean_pass_at_1"] == pytest.approx(q2_det["mean_pass_at_1"] + (1 / 3) / 4, abs=1e-3)
    area = comp["areas"]["versions_tradeoffs"]
    raw_area = plain["areas"]["versions_tradeoffs"]["arms"]
    assert area["arms"] == raw_area
    reviewed_area = area["reviewed_arms"]["arm_c_q2kxl"]
    assert reviewed_area["content_mean_points"] > raw_area["arm_c_q2kxl"]["content_mean_points"]
    assert reviewed_area["content_mean_pass_at_1"] > raw_area["arm_c_q2kxl"]["content_mean_pass_at_1"]
    assert comp["areas"]["economics_change_impact"]["reviewed_arms"]["arm_c_q2kxl"]["overrides"] == 0
    assert comp["review"]["by_task"] == {"syn_vt_2": 1}
    assert comp["review"]["overrides"][0]["deterministic_points"] == 1.0
    assert comp["review"]["overrides"][0]["deterministic_content_points"] == 0.0


def test_report_has_review_sections_only_with_overrides(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    plain_md = render_italian_report(compare_four_arms(*arms.values(), tasks_path=tasks_path))
    assert "Revisione del coordinatore" not in plain_md
    assert "Versione con suggerimento" not in plain_md
    assert "Punti rivisti" not in plain_md

    overrides = _meta([_override("arm_c_q2kxl", "syn_vt_2", 1, 2.0, 2.0, "substance correct")])
    comp = compare_four_arms(*arms.values(), tasks_path=tasks_path, overrides=overrides)
    comp["overall"]["arm_a"]["mean_points"] = -0.00001
    md = render_italian_report(comp)
    assert "-0.000" not in md
    reviewed = comp["review"]["overall"]["arm_c_q2kxl"]
    assert f"{reviewed['content_mean_points']:.3f} ± {reviewed['content_mean_points_se']:.3f}" in md
    assert f"{reviewed['content_mean_pass_at_1']:.3f} ± {reviewed['content_pass_at_1_se']:.3f}" in md
    assert "## Revisione del coordinatore" in md
    assert "coordinator-x" in md
    assert "Voto del coordinatore" in md
    assert "substance correct" in md
    assert "Punti rivisti (con tool, diagnostico)" in md
    assert "Risultato finale rivisto (solo qualità della risposta)" in md
    assert "Risultati finali rivisti per area (solo contenuto)" in md
    assert "Versione con suggerimento" not in md


def test_export_review_is_blind_and_round_trips(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    out = tmp_path / "review"
    compare_four_arms(*arms.values(), tasks_path=tasks_path, export_review_dir=out)

    text = (out / "answers.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert len(rows) == 4 * 4 * 3
    for forbidden in ("arm_a", "arm_b", "arm_c", "q2kxl", "sq10", "thread"):
        assert forbidden not in text
    assert set(rows[0]) == {
        "review_id", "task_id", "prompt", "answer", "deterministic_points",
        "deterministic_content_points", "max_points", "check_notes",
    }
    assert rows[0]["prompt"] == f"Question for {rows[0]['task_id']}"
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert set(key) == {r["review_id"] for r in rows}
    assert {v["arm"] for v in key.values()} == {"arm_a", "arm_b", "arm_c_q2kxl", "arm_c_sq10"}

    # Grade: confirm everything except one weak-arm rep that the coordinator raises to full marks.
    target = next(rid for rid, ref in key.items() if ref == {"arm": "arm_c_q2kxl", "task_id": "syn_vt_2", "rep": 2})
    lines = []
    for r in rows:
        if r["review_id"] == target:
            lines.append({"review_id": target, "points": 2.0, "content_points": 2.0, "reason": "correct in substance"})
        else:
            lines.append({"review_id": r["review_id"], "points": r["deterministic_points"],
                          "content_points": r["deterministic_content_points"], "reason": ""})
    (out / "grades.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    (out / "grades_meta.json").write_text(
        json.dumps({"grader": "coordinator-x", "guideline_version": "g1", "blind": True}), encoding="utf-8"
    )

    comp = compare_four_arms(*arms.values(), tasks_path=tasks_path, review_dir=out)
    review = comp["review"]
    assert [(o["arm"], o["task_id"], o["rep"]) for o in review["overrides"]] == [("arm_c_q2kxl", "syn_vt_2", 2)]
    assert review["confirmed"] == len(rows) - 1
    assert review["blind"] is True and review["grader"] == "coordinator-x"
    assert "confermati" in render_italian_report(comp).lower() or "Confermati" in render_italian_report(comp)

    with pytest.raises(ValueError, match="either overrides or a review directory"):
        compare_four_arms(*arms.values(), tasks_path=tasks_path, review_dir=out, overrides=_meta([]))


def test_cli_accepts_unhinted_overrides_and_export(tmp_path: Path) -> None:
    tasks_path, _payload, _sha, arms = _review_fixture(tmp_path)
    args: list[str] = ["--tasks", str(tasks_path)]
    for name, run in arms.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(run), encoding="utf-8")
        args += [f"--{name.replace('_', '-')}", str(path)]
    for name, sub in _unhinted(arms, ["syn_vt_2"]).items():
        path = tmp_path / f"sub_{name}.json"
        path.write_text(json.dumps(sub), encoding="utf-8")
        args += [f"--unhinted-{name.replace('_', '-')}", str(path)]
    ov = tmp_path / "ov.json"
    ov.write_text(json.dumps(_meta([_override("arm_a", "syn_vt_1", 0, 1.0, 1.0, "partial")])), encoding="utf-8")
    out_md = tmp_path / "report.md"
    args += ["--overrides", str(ov), "--export-review", str(tmp_path / "exp"), "--out", str(out_md)]
    assert report_main(args) == 0
    md = out_md.read_text(encoding="utf-8")
    assert "Revisione del coordinatore" in md and "Versione con suggerimento (sostituita)" in md
    assert (tmp_path / "exp" / "answers.jsonl").is_file()
