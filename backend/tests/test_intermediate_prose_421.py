"""Offline proof of the opt-in intermediate prose harness and measured fields."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.agents.hermes import supervisor as module
from app.modules.agents.hermes.message_budget import preserve_local_messages
from app.modules.agents.hermes.roles import ROLE_IDS, get_role_instructions
from app.modules.agents.hermes.supervisor import (
    INTERMEDIATE_PROSE_INSTRUCTIONS,
    HermesSupervisor,
    compact_system_message,
)
from app.modules.agents.hermes.worker_shim import (
    CHAT_WRITE_AUTHORITY,
    COMPACT_METHODOLOGY,
    FINAL_TOOL_RESULT_RULES,
    compact_history,
    compact_tool_payload,
    inject_saved_plan,
    repeated_call_response,
    tool_payload_for_context,
)
from app.modules.ai.agent_contracts import AgentSessionRef
from app.modules.ai.contracts import AIUsage, AIUsageSource

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from scripts.benchmarks.agent_eval.runner import read_step_metrics, run_eval  # noqa: E402

SESSION = AgentSessionRef(jarvis_thread_id="t1", hermes_session_id="h1", profile_id="isaac",
                          workspace_id="w1", generation=1, upstream_revision=module.UPSTREAM_REVISION)


class _Keep:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def __enter__(self) -> sqlite3.Connection:
        return self.db

    def __exit__(self, *_args: object) -> None:
        pass


def test_intermediate_prose_rule_contract() -> None:
    for clause in (
        "Answer, then reason, then next step.",
        "No greeting, hedging, pleasantries, recap, or closer.",
        "One idea per sentence.",
        "Compression and clarity conflict? Clarity wins.",
        "Never drop not/never/no/only/except. Numbers and units exact.",
        "Compress the style, not the language.",
        "tool arguments and tool results exactly",
        "the user's prompt or your final answer",
        "Do not limit reasoning.",
    ):
        assert clause in INTERMEDIATE_PROSE_INSTRUCTIONS


def _relay(monkeypatch: pytest.MonkeyPatch, enabled: bool, messages: list[dict[str, Any]]) -> tuple[
        list[dict[str, Any]], list[dict[str, Any]], sqlite3.Connection]:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE events (event_type TEXT, payload TEXT)")
    monkeypatch.setattr(module, "open_sqlite_connection", lambda: _Keep(db))
    monkeypatch.setattr(module, "log_event", lambda connection, **kw: connection.execute(
        "INSERT INTO events VALUES (?, ?)", (kw["event_type"], json.dumps(kw["payload"]))))
    calls: list[dict[str, Any]] = []

    def fake_provider(**kwargs: Any) -> Any:
        calls.append(kwargs)
        usage = AIUsage(provider_id="local", model_id="fake", input_tokens=100,
                        output_tokens=20, usage_source=AIUsageSource.actual)
        response = SimpleNamespace(text='{"answer":"Normal final answer."}', finish_reason="stop", usage=usage,
                                   raw_provider_metadata={"reasoning_tokens": 5,
                                                          "timings": {"prompt_ms": 12.5}})
        return SimpleNamespace(status="success", response=response, flow_id="flow-1")

    supervisor = HermesSupervisor("unused", runner=fake_provider)
    supervisor.bench_intermediate_prose = enabled
    supervisor.bench_preserve_context = True
    if enabled:
        supervisor.compact_system_prompt = (f"{module.PRESENTATION_INSTRUCTIONS}\n\n{COMPACT_METHODOLOGY}\n\n"
                                            f"{INTERMEDIATE_PROSE_INSTRUCTIONS}\n\n"
                                            f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
    monkeypatch.setattr(module, "bench_input_capacity", lambda _route, _output: (14000, 16000, 2000))
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    supervisor._handle_relay({"id": "r1", "session_ref": SESSION.model_dump(mode="json"),
                              "messages": messages, "tools": [], "allowed_tools": []})
    return sent, calls, db


def test_off_prompt_parity_and_on_all_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    original_user = "Keep 12.5 kg at /tmp/a.py; cite [1]. Do not remove it."
    messages = [{"role": "system", "content": "upstream"}, {"role": "user", "content": original_user}]
    for role in ROLE_IDS:
        supervisor = HermesSupervisor("unused")
        supervisor.session = SESSION.model_copy(update={"profile_id": role})
        monkeypatch.setattr(supervisor, "_alive", lambda: True)
        monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
        monkeypatch.setattr(supervisor, "_await", lambda _id, **_kw: {"status": "failed"})
        supervisor.bench_intermediate_prose = False
        supervisor.turn(original_user)
        assert supervisor.compact_system_prompt == (
            f"{get_role_instructions(role)}\n\n{COMPACT_METHODOLOGY}\n\n"
            f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        supervisor.bench_intermediate_prose = True
        supervisor.turn(original_user)
        assert supervisor.compact_system_prompt.startswith(f"{get_role_instructions(role)}\n\n{COMPACT_METHODOLOGY}")
        assert supervisor.compact_system_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        assert INTERMEDIATE_PROSE_INSTRUCTIONS in supervisor.compact_system_prompt
    off_sent, off_calls, _ = _relay(monkeypatch, False, messages)
    expected_messages = compact_system_message(
        messages,
        f"{module.PRESENTATION_INSTRUCTIONS}\n\n{COMPACT_METHODOLOGY}\n\n"
        f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}",
    )
    assert off_sent[-1]["status"] == "success"
    assert json.loads(off_calls[0]["user_prompt"]) == expected_messages
    sent, calls, _db = _relay(monkeypatch, True, messages)
    assert sent[-1]["status"] == "success"
    assert sent[-1]["text"] == '{"answer":"Normal final answer."}'
    assert json.loads(calls[0]["user_prompt"])[1]["content"] == original_user
    on_prompt = json.loads(calls[0]["user_prompt"])
    off_prompt = json.loads(off_calls[0]["user_prompt"])
    assert on_prompt[1:] == off_prompt[1:]
    expected_on_system = off_prompt[0]["content"].removesuffix(f"\n\n{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
    expected_on_system += f"\n\n{INTERMEDIATE_PROSE_INSTRUCTIONS}\n\n{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}"
    assert on_prompt[0]["content"] == expected_on_system
    measured = json.loads(_db.execute("SELECT payload FROM events WHERE event_type='hermes.step_measurement'").fetchone()[0])
    assert measured["reasoning_tokens"] == 5 and measured["visible_output_tokens"] == 15
    assert measured["prefill_ms"] == 12.5 and measured["output_kind"] == "final"


def test_preserved_context_and_explicit_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    exact = "12.5 kg /tmp/a.py [1] `x = 2` --keep --unit=kg"
    args = json.dumps({"path": "/tmp/a.py", "mass": "12.5 kg", "cite": "[1]"})
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "Normal user text."},
                {"role": "assistant", "content": "Do not lose this finding.", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "jarvis_python", "arguments": args}}]},
                {"role": "tool", "tool_call_id": "c1", "content": exact},
                {"role": "assistant", "content": "Continue."}]
    preserved, size = preserve_local_messages(messages, [], "")
    assert preserved == messages and size["lost_text_chars"] == 0
    assert compact_history(messages) != messages
    assert compact_tool_payload({"result": exact}, max_chars=10) != {"result": exact}
    oversized_payload = {"result": exact * 10_000}
    monkeypatch.delenv("JARVISOS_BENCH_PRESERVE_CONTEXT", raising=False)
    assert tool_payload_for_context(oversized_payload) != oversized_payload
    monkeypatch.setenv("JARVISOS_BENCH_PRESERVE_CONTEXT", "1")
    assert tool_payload_for_context(oversized_payload) is oversized_payload
    sent, calls, _db = _relay(monkeypatch, True, messages)
    assert sent[-1]["status"] == "success"
    prompt = json.loads(calls[0]["user_prompt"])
    assert prompt[1:] == messages[1:]
    above_old_target = [*messages, {"role": "tool", "tool_call_id": "c2", "content": exact * 450}]
    sent, calls, _ = _relay(monkeypatch, False, above_old_target)
    assert sent[-1]["status"] == "success" and json.loads(calls[0]["user_prompt"])[-1] == above_old_target[-1]
    sent, calls, _ = _relay(monkeypatch, True, above_old_target)
    assert sent[-1]["status"] == "success" and json.loads(calls[0]["user_prompt"])[-1] == above_old_target[-1]
    plan = {"steps": [{"id": "s1", "title": exact * 8, "note": exact * 8}],
            "findings": [{"key": "mass", "value": exact * 8, "unit": "kg", "source_ref": "[1]"}]}
    injected = inject_saved_plan(messages, plan, preserve=True)
    assert exact * 8 in injected[0]["content"] and "[plan truncated]" not in injected[0]["content"]
    huge = [*messages, {"role": "tool", "tool_call_id": "c2", "content": exact * 2000}]
    sent, calls, db = _relay(monkeypatch, True, huge)
    assert not calls and sent[-1]["error"] == "experimental_context_over_budget"
    assert sent[-1]["step"] == 1 and sent[-1]["estimated_tokens"] > 14000
    payload = json.loads(db.execute("SELECT payload FROM events WHERE event_type='hermes.context_over_budget'").fetchone()[0])
    assert payload["step"] == 1 and payload["context_window"] == 16000
    assert payload["input_capacity"] == 14000 and payload["output_reserve"] == 2000


def test_selected_window_and_full_repeated_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.ai import execution
    from app.modules.local_ai.runtime import model_registry

    monkeypatch.setattr(model_registry, "get_active_model_entry", lambda: SimpleNamespace(ctx_size=32768))
    monkeypatch.setattr(execution, "resolve_binding", lambda _route: (
        SimpleNamespace(context_window_tokens=8192, max_output_tokens=4096), None))
    assert module.bench_input_capacity("local:agent", 2048) == (30720, 32768, 2048)
    assert module.bench_input_capacity("local:agent", 8192) == (28672, 32768, 4096)
    monkeypatch.setattr(execution, "resolve_binding", lambda _route: (
        SimpleNamespace(provider_id="local_ollama", context_window_tokens=8192, max_output_tokens=4096), None))
    assert module.bench_input_capacity("local:coder", 8192) == (4096, 8192, 4096)
    evidence = {"code": "x = 2", "mass": "12.5 kg", "path": "/tmp/a.py", "cite": "[1]",
                "long": "a" * 1000}
    original = {"status": "succeeded", "result": evidence}
    claim = {"result": original, "text": json.dumps(evidence)}
    monkeypatch.setenv("JARVISOS_BENCH_PRESERVE_CONTEXT", "1")
    assert repeated_call_response(claim) is original
    monkeypatch.delenv("JARVISOS_BENCH_PRESERVE_CONTEXT")
    assert repeated_call_response(claim)["result"]["notice"].startswith("You already made this exact call")


def test_eval_requires_shared_context_policy(tmp_path: Path) -> None:
    tasks = tmp_path / "tasks.json"
    tasks.write_text(json.dumps({"tasks": [{"id": "one", "prompt": "Public prompt", "checks": []}]}))
    with pytest.raises(ValueError, match="requires --preserve-context-mode"):
        run_eval(tasks_path=tasks, label="proof", out_dir=tmp_path / "out", intermediate_prose_mode=True)


def test_metrics_present_and_missing(tmp_path: Path) -> None:
    db_file = tmp_path / "jarvisos.db"
    with sqlite3.connect(db_file) as db:
        db.execute("CREATE TABLE events (event_type TEXT, payload TEXT, created_at TEXT, target_id TEXT)")
        for kind, payload in [
            ("hermes.step_size", {"step": 1, "lost_text_chars": 0, "compacted_steps": 0,
                                  "trimmed_tool_results": 0, "shrunk_tool_results": 0,
                                  "intermediate_prose_mode": True, "preserve_context_mode": True}),
            ("hermes.step_measurement", {"step": 1, "output_kind": "intermediate", "input_tokens": 100,
                                          "output_tokens": 30, "reasoning_tokens": 10,
                                          "visible_output_tokens": 20, "prefill_ms": 15.0}),
            ("hermes.step_size", {"step": 2, "lost_text_chars": 0, "compacted_steps": 0,
                                  "trimmed_tool_results": 0, "shrunk_tool_results": 0,
                                  "intermediate_prose_mode": True, "preserve_context_mode": True}),
            ("hermes.step_measurement", {"step": 2, "output_kind": "final", "input_tokens": 120,
                                          "output_tokens": 40, "reasoning_tokens": 5,
                                          "visible_output_tokens": 35, "prefill_ms": 20.0}),
        ]:
            db.execute("INSERT INTO events VALUES (?, ?, '2026-01-01T00:00:00Z', 'i1')", (kind, json.dumps(payload)))
        db.execute("INSERT INTO events VALUES ('hermes.step_size', ?, '2026-01-01T00:00:00Z', 'i2')",
                   (json.dumps({"intermediate_prose_mode": False, "preserve_context_mode": False}),))
    start, end = 1767225599.0, 1767225601.0
    found = read_step_metrics(tmp_path, start, end, interaction_id="i1")
    assert found["reported_reasoning_tokens"] == 15
    assert found["intermediate_visible_output_tokens"] == 20
    assert found["final_output_tokens"] == 40
    assert found["input_tokens_reread"] == 120
    assert found["prefill_ms"] == 35.0
    assert found["lost_text_chars"] == 0 and found["compacted_steps"] == 0
    assert found["intermediate_prose_mode"] is True
    assert found["preserve_context_mode"] is True
    with sqlite3.connect(db_file) as db:
        db.execute("UPDATE events SET payload = ? WHERE event_type = 'hermes.step_measurement' "
                   "AND json_extract(payload, '$.step') = 2",
                   (json.dumps({"step": 2, "output_kind": "final", "input_tokens": None,
                                "visible_output_tokens": None, "reasoning_tokens": None, "prefill_ms": None}),))
    missing = read_step_metrics(tmp_path, start, end, interaction_id="i1")
    assert missing["reported_reasoning_tokens"] is None
    assert missing["final_output_tokens"] is None
    assert missing["input_tokens_reread"] is None
    assert missing["prefill_ms"] is None


def test_long_multipart_set_is_public_and_outcome_graded() -> None:
    data = json.loads((REPO / "scripts" / "benchmarks" / "agent_eval" / "long_multipart_tasks.json")
                      .read_text(encoding="utf-8"))
    assert data["set_id"] == "long_multipart_v1"
    assert data["workspace_id"] == "bench-loop-v1"
    assert data["cloud_ok"] is True
    assert data["provenance"]["classification"] == "public_synthetic"
    assert len(data["tasks"]) >= 3
    for task in data["tasks"]:
        assert len(task["expected_views"]) >= 3
        assert task["checks"]
        assert all(check["kind"] in {"number", "contains_any"} for check in task["checks"])


def test_long_multipart_references_match_public_snapshot(tmp_path: Path) -> None:
    from scripts.benchmarks.agent_eval.reference_snapshot import SNAPSHOT_NAME, build_snapshot

    tasks = json.loads((REPO / "scripts/benchmarks/agent_eval/long_multipart_tasks.json").read_text())
    cases = {task["id"]: task for task in tasks["tasks"]}
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    build_snapshot(snapshot_dir, "test")
    snapshot = json.loads((snapshot_dir / SNAPSHOT_NAME).read_text())

    def view(name: str, **arguments: str) -> dict[str, Any]:
        matches = [item for item in snapshot["views"] if item["arguments"]["view"] == name
                   and all(item["arguments"].get(k) == v for k, v in arguments.items())]
        assert len(matches) == 1 and matches[0]["error"] is None
        return matches[0]["result"]

    design = cases["design_tradeoffs_and_robustness"]["reference"]
    assert design["version_count"] == view("design_versions")["count"]
    assert design["kpi_preferences"] == view("kpi_preferences")["current"]["objectives"]
    assert set(design["pareto_front"]) == set(view("version_pareto")["front"])
    robust = view("version_robustness")["ranking"][0]
    assert (design["robust_version"], design["worst_case_volumetric_productivity"]) == (
        robust["id"], robust["worst_case"])

    process_case = cases["process_site_and_limiting_factor_synthesis"]
    process = process_case["reference"]
    profiles = view("flowsheet_profiles", draft_id="00000000-0000-4000-8000-000000000001",
                    job_id="11111111111111111111111111111111")
    assert process["segment_count"] == profiles["segment_count"] == 0
    assert process["pressure_profile_status"] == profiles["worst_points"]["pressure"]["status"] == "unavailable"
    assert "pressure_drop_pa" not in json.dumps(profiles) and "12450" not in json.dumps(profiles)
    assert "pressure_drop_pa" not in process and "12450" not in json.dumps(process_case)
    assert any(check["kind"] == "contains_any" and "unavailable" in check["terms"]
               for check in process_case["checks"])
    assert process["balance_verdict"] == view("balance_closure", job_id="dyn-job-1")["verdict"]
    assert process["primary_daytime_limiting_factor"] == view("limiting_factors", job_id="dyn-job-1")["dominant_factor"]
    shift = view("site_delta")["ranked_deltas"][0]
    assert (process["largest_shift_channel"], process["largest_shift_pct"]) == (
        shift["metric"], shift["relative_delta_pct"])

    economics = cases["economics_and_safety_record_synthesis"]["reference"]
    summary = view("economics_summary")
    assert economics["total_capex_installed_eur"] == summary["total_capex_installed"]
    assert economics["total_annualized_cost_eur"] == summary["total_annualized_cost"]
    assert economics["fmea_component_type"] in view("fmea_checklist", node_ref="component:comp-pump-1")["detected_types"]
    assert economics["regulation_matching_type"] in view("regulation_impact")["matched_component_types"]
