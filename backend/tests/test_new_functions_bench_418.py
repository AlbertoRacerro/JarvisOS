"""Offline tests for Spec 418: INKLING-HAIKU-NEW-FUNCTIONS-BENCH-1."""
from __future__ import annotations

import json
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


def _synthetic_arm(label: str, tasks_data: list[dict[str, Any]], *, sha: str = "sha-418", fail_area: str | None = None) -> dict[str, Any]:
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
        "tasks_sha256": sha,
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
