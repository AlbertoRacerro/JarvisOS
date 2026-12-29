from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from app.modules.ai import local_file_open_routes


def _load_script(name: str) -> Any:
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"{name}_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_local_file_open_uses_cmd_start_and_refreshes_stale_wsl_interop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "note with spaces.md"
    target.write_text("hello", encoding="utf-8")
    launched: list[tuple[list[str], dict[str, str]]] = []

    monkeypatch.setattr(local_file_open_routes.sys, "platform", "linux")
    monkeypatch.setattr(
        local_file_open_routes,
        "_find_windows_binary",
        lambda name, _fb: f"/mnt/c/Windows/{name}",
    )
    monkeypatch.setattr(local_file_open_routes, "_to_windows_path", lambda _p: r"C:\Users\demo\note with spaces.md")
    monkeypatch.setattr(
        local_file_open_routes,
        "_live_wsl_interop_env",
        lambda: {"WSL_INTEROP": "/run/WSL/live_interop"},
    )
    monkeypatch.setattr(
        local_file_open_routes.subprocess,
        "Popen",
        lambda args, **kw: launched.append((list(args), dict(kw.get("env") or {}))),
    )

    local_file_open_routes._launch_local_file(target, reveal=False)
    local_file_open_routes._launch_local_file(target, reveal=True)

    assert launched[0][0] == ["/mnt/c/Windows/cmd.exe", "/c", "start", "", r"C:\Users\demo\note with spaces.md"]
    assert launched[0][1]["WSL_INTEROP"] == "/run/WSL/live_interop"
    assert launched[1][0] == ["/mnt/c/Windows/explorer.exe", r"/select,C:\Users\demo\note with spaces.md"]
    assert launched[1][1]["WSL_INTEROP"] == "/run/WSL/live_interop"


def test_local_worker_probe_and_chat_busy_yield() -> None:
    lw = _load_script("local_worker")
    cfg = lw.DEFAULT_WORKERS["local-nano"]

    def fake_idle(url: str, **_kw: Any) -> Any:
        if url.endswith("/v1/models"):
            return {"data": [{"id": cfg["model"], "status": {"value": "loaded"}}]}
        return [{"is_processing": False}]

    assert lw.probe_endpoint(cfg, http_fn=fake_idle)["ready"] is True

    def fake_busy(url: str, **_kw: Any) -> Any:
        if url.endswith("/v1/models"):
            return {"data": [{"id": cfg["model"], "status": {"value": "loaded"}}]}
        return [{"is_processing": True}]

    busy = lw.probe_endpoint(cfg, http_fn=fake_busy)
    assert busy["ready"] is False and busy["reason"] == "chat_busy" and busy["chat_busy"] is True


def test_local_worker_tools_jail_and_protect_conformance_tests(tmp_path: Path) -> None:
    lw = _load_script("local_worker")
    sample = tmp_path / "hello.py"
    sample.write_text("x = 1\n", encoding="utf-8")

    assert "1: x = 1" in lw.dispatch_tool(tmp_path, "read_file", {"path": "hello.py"})
    assert lw.dispatch_tool(tmp_path, "edit_file", {"path": "hello.py", "old_text": "x = 1", "new_text": "x = 2"}).startswith("ok:")
    assert sample.read_text(encoding="utf-8") == "x = 2\n"

    # Blocks escape, .git, frozen conformance tests, and git commit
    assert "error:" in lw.dispatch_tool(tmp_path, "read_file", {"path": "../outside.txt"})
    assert "error:" in lw.dispatch_tool(tmp_path, "write_file", {"path": ".git/config", "content": "bad"})
    assert "error:" in lw.dispatch_tool(tmp_path, "write_file", {"path": "backend/tests/test_foo_conformance.py", "content": "bad"})
    assert "error:" in lw.dispatch_tool(tmp_path, "run_check", {"command": "git commit -m nope"})
    assert "error:" in lw.dispatch_tool(tmp_path, "run_check", {"command": "pytest && rm -rf /"})


def test_local_worker_end_to_end_run_with_mock_openai(tmp_path: Path) -> None:
    lw = _load_script("local_worker")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "notes.txt").write_text("alpha\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Change alpha to beta in notes.txt.", encoding="utf-8")
    ev = tmp_path / "ev"

    turn = {"n": 0}

    def fake_http(url: str, *, payload: Any = None, **_kw: Any) -> Any:
        if url.endswith("/v1/models"):
            return {"data": [{"id": lw.DEFAULT_WORKERS["local-qwen4"]["model"]}]}
        if url.endswith("/slots"):
            return [{"is_processing": False}]
        turn["n"] += 1
        if turn["n"] == 1:
            return {
                "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "tc1",
                            "type": "function",
                            "function": {
                                "name": "edit_file",
                                "arguments": json.dumps({"path": "notes.txt", "old_text": "alpha", "new_text": "beta"}),
                            },
                        }],
                    }
                }],
            }
        return {
            "usage": {"prompt_tokens": 180, "completion_tokens": 25},
            "choices": [{"message": {"content": "Updated notes.txt from alpha to beta."}}],
        }

    res = lw.run_worker(task_file=task, worktree=wt, model_key="local-qwen4", evidence_dir=ev, http_fn=fake_http)
    assert res["status"] == "completed"
    assert res["steps"] == 2
    assert (wt / "notes.txt").read_text(encoding="utf-8") == "beta\n"
    assert (ev / "result.json").is_file()
    assert (ev / "transcript.jsonl").is_file()


def test_local_worker_does_not_cut_reasoning_nor_call_a_cut_answer_completed(tmp_path: Path) -> None:
    lw = _load_script("local_worker")
    wt = tmp_path / "wt"
    wt.mkdir()
    subprocess.run(["git", "init", "-q", str(wt)], check=True)
    (wt / "new.txt").write_text("added\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Do it.", encoding="utf-8")
    sent: list[dict[str, Any]] = []

    def run(choice: dict[str, Any], name: str) -> dict[str, Any]:
        def fake_http(url: str, *, payload: Any = None, **_kw: Any) -> Any:
            if url.endswith("/v1/models"):
                return {"data": [{"id": lw.DEFAULT_WORKERS["local-nano"]["model"]}]}
            if url.endswith("/slots"):
                return []
            sent.append(payload)
            return {"choices": [choice]}

        return lw.run_worker(task_file=task, worktree=wt, model_key="local-nano", evidence_dir=tmp_path / name,
                             config_path=tmp_path / "none.json", http_fn=fake_http)

    cut = run({"message": {"content": ""}, "finish_reason": "length"}, "cut")
    assert (cut["status"], cut["failure_reason"]) == ("failed", "cut_by_token_limit")
    assert run({"message": {"content": " "}, "finish_reason": "stop"}, "empty")["failure_reason"] == "empty_answer"
    assert run({"message": {"content": "Done."}, "finish_reason": "stop"}, "done")["status"] == "completed"
    assert sent[0]["reasoning_effort"] == "high" and not {"max_tokens", "temperature"} & set(sent[0])
    assert "+added" in (tmp_path / "done" / "diff.patch").read_text(encoding="utf-8")


def test_worker_routing_picks_live_local_worker_first_on_tier1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wr = _load_script("worker_routing")
    cfg = tmp_path / "local-workers.json"
    cfg.write_text(
        json.dumps({
            "schema": "local-workers.v1",
            "workers": [
                {"key": "local-nano", "pool": "local-nano", "model": "nemochonk-nano-95b-a7b-siphon-5090", "family": "mistral", "capability": 1, "host": "127.0.0.1", "port": 18085},
                {"key": "local-qwen4", "pool": "local-qwen4", "model": "Qwen4-35B-A3B-STQ-2.750bpw-12GB", "family": "qwen", "capability": 1, "host": "127.0.0.1", "port": 18084},
            ],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_FILE", str(cfg))

    pools = {
        "local-nano": wr.Pool("local-nano", {"local": 1.0}, 1.0, source="live"),
        "local-qwen4": wr.unreadable("local-qwen4", "model_not_loaded"),
        "gemini": wr.Pool("gemini", {"5h": 0.99, "weekly": 0.99}, 0.99, source="live"),
        "codex": wr.Pool("codex", {"5h": 0.95, "weekly": 0.95}, 0.95, source="live"),
        "claude": wr.Pool("claude", {"5h": 0.60, "weekly": 0.60}, 0.60, source="live"),
    }
    decision = wr.decide("low", "low", pools)
    assert decision["worker"] == "local-nano"
    assert "scripts/local_worker.py" in decision["command"]

    # Tier 2 tasks never route to capability-1 local workers
    med = wr.decide("medium", "low", pools)
    assert med["worker"] == "helium-medium"

    # Admission allows 1 live local worker, refuses a 2nd concurrent local worker on the single GPU
    model = next(m for m in wr.all_models() if m.key == "local-nano")
    argv = ["bash", "-c", wr.bare_command(model)]
    assert wr.admitted_worker_command("local-nano", None, argv, pools, active_in_pool=0) is True
    assert wr.admitted_worker_command("local-nano", None, argv, pools, active_in_pool=1) is False


def test_worker_routing_local_worker_module_thread_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    import concurrent.futures

    wr = _load_script("worker_routing")
    monkeypatch.delitem(sys.modules, "routing_local_worker", raising=False)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        mods = list(pool.map(lambda _: wr._local_worker_module(), range(6)))
    assert all(hasattr(m, "probe_endpoint") for m in mods)
    assert len({id(m) for m in mods}) == 1


def test_local_worker_cooperative_pause_checkpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lw = _load_script("local_worker")
    pause_path = tmp_path / "local-workers-pause.json"
    active_path = tmp_path / "local-worker-active.json"
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_PAUSE_FILE", str(pause_path))
    monkeypatch.setenv("JARVISOS_LOCAL_WORKER_ACTIVE_FILE", str(active_path))

    # When paused before start, probe reports operator_paused and run_worker refuses cleanly.
    pause_path.write_text(json.dumps({"paused": True, "reason": "transcription"}), encoding="utf-8")
    probed = lw.probe_endpoint(lw.DEFAULT_WORKERS["local-qwen4"], http_fn=lambda *_a, **_k: {})
    assert probed["ready"] is False
    assert probed["reason"] == "operator_paused"

    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "notes.txt").write_text("alpha\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Change alpha to beta.", encoding="utf-8")
    with pytest.raises(lw.Refused) as exc_info:
        lw.run_worker(task_file=task, worktree=wt, model_key="local-qwen4", evidence_dir=tmp_path / "ev0", http_fn=lambda *_a, **_k: {})
    assert exc_info.value.reason == "operator_paused"

    # When paused mid-run (during step 1), worker finishes step 1's tool edit, checkpoints cleanly, and clears active file.
    pause_path.write_text(json.dumps({"paused": False}), encoding="utf-8")

    def fake_http(url: str, *, payload: Any = None, **_kw: Any) -> Any:
        if url.endswith("/v1/models"):
            return {"data": [{"id": lw.DEFAULT_WORKERS["local-qwen4"]["model"]}]}
        if url.endswith("/slots"):
            return [{"is_processing": False}]
        # Operator hits Pause while model is answering step 1
        pause_path.write_text(json.dumps({"paused": True, "reason": "operator_pause"}), encoding="utf-8")
        return {
            "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "tc1",
                        "type": "function",
                        "function": {
                            "name": "edit_file",
                            "arguments": json.dumps({"path": "notes.txt", "old_text": "alpha", "new_text": "beta"}),
                        },
                    }],
                }
            }],
        }

    ev = tmp_path / "ev1"
    res = lw.run_worker(task_file=task, worktree=wt, model_key="local-qwen4", evidence_dir=ev, http_fn=fake_http)
    assert res["status"] == "paused_checkpoint"
    assert res["failure_reason"] == "operator_paused"
    assert res["steps"] == 1
    assert (wt / "notes.txt").read_text(encoding="utf-8") == "beta\n"
    assert not active_path.exists()


def test_local_worker_pause_api_status_and_stale_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.local_ai.runtime import model_registry

    pause_path = tmp_path / "local-workers-pause.json"
    active_path = tmp_path / "local-worker-active.json"
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_PAUSE_FILE", str(pause_path))
    monkeypatch.setenv("JARVISOS_LOCAL_WORKER_ACTIVE_FILE", str(active_path))
    monkeypatch.setattr(model_registry, "list_models", lambda: {"registry_present": True, "models": [], "active_id": None})

    # Active worker with live current PID -> checkpointing=True, safe_to_use_gpu=False
    active_path.write_text(json.dumps({"worker": "local-qwen4", "model": "qwen4", "pid": os.getpid(), "step": 2, "max_steps": 18, "state": "running"}), encoding="utf-8")
    st = model_registry.set_local_worker_pause(paused=True, unload_model=False)
    assert st["paused"] is True
    assert st["checkpointing"] is True
    assert st["safe_to_use_gpu"] is False
    assert st["active_worker"]["step"] == 2

    # Stale dead PID is ignored -> safe_to_use_gpu=True
    active_path.write_text(json.dumps({"worker": "local-qwen4", "model": "qwen4", "pid": 99999999, "step": 2, "max_steps": 18, "state": "running"}), encoding="utf-8")
    st2 = model_registry.get_local_worker_pause_status()
    assert st2["paused"] is True
    assert st2["active_worker"] is None
    assert st2["checkpointing"] is False
    assert st2["safe_to_use_gpu"] is True

    # 1-click pause+unload while active defers VRAM unload until checkpoint finishes, then auto-unloads once.
    unloads = {"count": 0}
    monkeypatch.setattr(model_registry, "unload_active_model", lambda: (unloads.__setitem__("count", unloads["count"] + 1) or {"unloaded": True, "stopped_models": []}))
    active_path.write_text(json.dumps({"worker": "local-qwen4", "model": "qwen4", "pid": os.getpid(), "step": 3, "max_steps": 18, "state": "running"}), encoding="utf-8")
    st_wait = model_registry.set_local_worker_pause(paused=True, unload_model=True)
    assert st_wait["checkpointing"] is True
    assert unloads["count"] == 0

    active_path.unlink()
    st_ready = model_registry.get_local_worker_pause_status()
    assert st_ready["safe_to_use_gpu"] is True
    assert st_ready["unloaded"] is True
    assert unloads["count"] == 1
    # Second poll does not repeat unload
    st_ready2 = model_registry.get_local_worker_pause_status()
    assert st_ready2["unloaded"] is False
    assert unloads["count"] == 1

    # Resume clears pause flag
    st3 = model_registry.set_local_worker_pause(paused=False)
    assert st3["paused"] is False
    assert st3["safe_to_use_gpu"] is False


def test_local_worker_auto_resume_after_continuous_gpu_idle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime, timedelta

    from app.modules.local_ai.runtime import model_registry

    pause_path = tmp_path / "local-workers-pause.json"
    active_path = tmp_path / "local-worker-active.json"
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_PAUSE_FILE", str(pause_path))
    monkeypatch.setenv("JARVISOS_LOCAL_WORKER_ACTIVE_FILE", str(active_path))
    monkeypatch.setenv("JARVISOS_GPU_AUTO_RESUME_SECONDS", "300")
    monkeypatch.setattr(model_registry, "list_models", lambda: {"registry_present": True, "models": [], "active_id": None})
    monkeypatch.setattr(model_registry, "unload_active_model", lambda: {"unloaded": True, "stopped_models": []})

    reloaded = {"count": 0}
    clock = {"now": datetime(2026, 12, 27, 18, 0, 0, tzinfo=UTC)}
    gpu_state = {"available": True, "gpu_util_pct": 0, "vram_used_mib": 2500, "compute_apps": 1, "idle": False}

    model_registry.set_local_worker_pause(paused=True, unload_model=True)

    # 1. External app (e.g. Whisper) holds VRAM -> never resumes or kills it
    r1 = model_registry.tick_local_worker_auto_resume(
        gpu_probe=lambda: dict(gpu_state),
        now_fn=lambda: clock["now"],
        start_model_fn=lambda: reloaded.__setitem__("count", reloaded["count"] + 1),
    )
    assert r1["action"] == "busy"
    assert reloaded["count"] == 0

    # 2. User closes Whisper -> GPU idle, timer starts (0s elapsed)
    gpu_state.update(vram_used_mib=320, compute_apps=0, idle=True)
    r2 = model_registry.tick_local_worker_auto_resume(
        gpu_probe=lambda: dict(gpu_state),
        now_fn=lambda: clock["now"],
        start_model_fn=lambda: reloaded.__setitem__("count", reloaded["count"] + 1),
    )
    assert r2["action"] == "waiting"
    assert r2["remaining_s"] == 300

    # 3. After 2 minutes still waiting
    clock["now"] += timedelta(seconds=120)
    r3 = model_registry.tick_local_worker_auto_resume(
        gpu_probe=lambda: dict(gpu_state),
        now_fn=lambda: clock["now"],
        start_model_fn=lambda: reloaded.__setitem__("count", reloaded["count"] + 1),
    )
    assert r3["action"] == "waiting"
    assert r3["remaining_s"] == 180
    assert reloaded["count"] == 0

    # 4. After 5+ minutes continuous idle -> auto-resumes workers and reloads model
    clock["now"] += timedelta(seconds=185)
    r4 = model_registry.tick_local_worker_auto_resume(
        gpu_probe=lambda: dict(gpu_state),
        now_fn=lambda: clock["now"],
        start_model_fn=lambda: reloaded.__setitem__("count", reloaded["count"] + 1),
    )
    assert r4["action"] == "resumed"
    assert reloaded["count"] == 1
    assert model_registry.get_local_worker_pause_status()["paused"] is False


def test_worker_routing_asks_for_the_first_local_model_that_suits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wr = _load_script("worker_routing")
    cfg = tmp_path / "local-workers.json"
    rows = [{"key": key, "model": f"{key}-served", "port": port} for key, port in (("local-nano", 18085), ("local-qwen4", 18084))]
    cfg.write_text(json.dumps({"workers": rows}), encoding="utf-8")
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_FILE", str(cfg))
    wanted = tmp_path / "local-worker-wanted.json"

    def nano(reason: str) -> list[dict[str, str]]:
        return [{"worker": "local-nano", "skipped": reason}]

    wr.ask_for_local_model({"status": "no_worker", "skipped": nano("operator_paused")})
    wr.ask_for_local_model({"worker": "luna", "alternatives": [{"worker": "haiku"}], "skipped": nano("measured_inadequate")})
    assert not wanted.exists()
    for decision in (
        {"worker": "luna", "skipped": nano("model_not_loaded")},
        {"worker": "local-qwen4", "skipped": nano("model_mismatch")},  # Nano is still the one to try
        {"worker": "local-nano", "skipped": [{"worker": "local-qwen4", "skipped": "model_not_loaded"}]},  # and to keep
    ):
        wr.ask_for_local_model(decision)
        assert json.loads(wanted.read_text(encoding="utf-8"))["model"] == "local-nano-served"
        wanted.unlink()


def test_the_status_says_who_uses_the_model_for_the_light(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.local_ai.runtime import away_worker, model_registry

    active_path = tmp_path / "local-worker-active.json"
    monkeypatch.setenv("JARVISOS_LOCAL_WORKERS_PAUSE_FILE", str(tmp_path / "local-workers-pause.json"))
    monkeypatch.setenv("JARVISOS_LOCAL_WORKER_ACTIVE_FILE", str(active_path))
    monkeypatch.setattr(model_registry, "list_models", lambda: {"registry_present": True, "models": [], "active_id": None})
    chat = {"seconds": 9999.0}
    monkeypatch.setattr(away_worker, "seconds_without_chat", lambda: chat["seconds"])
    monkeypatch.setitem(away_worker._loan, "id", None)

    free = model_registry.get_local_worker_pause_status()
    assert free["supervisor_using_model"] is False and free["chat_answering"] is False

    active_path.write_text(json.dumps({"worker": "w", "model": "m", "task": "Fix it", "pid": os.getpid(), "step": 3,
                                      "max_steps": 18, "state": "running"}), encoding="utf-8")
    busy = model_registry.get_local_worker_pause_status()
    assert busy["supervisor_using_model"] is True and busy["active_worker"]["task"] == "Fix it"

    active_path.unlink()
    monkeypatch.setitem(away_worker._loan, "id", "nano")  # lent, between two steps
    assert model_registry.get_local_worker_pause_status()["supervisor_using_model"] is True
    monkeypatch.setitem(away_worker._loan, "id", None)

    chat["seconds"] = 0.0
    assert model_registry.get_local_worker_pause_status()["chat_answering"] is True

    def unreadable() -> float:
        raise OSError("no database")

    monkeypatch.setattr(away_worker, "seconds_without_chat", unreadable)
    assert model_registry.get_local_worker_pause_status()["chat_answering"] is None


def test_the_worker_and_its_checks_run_gently(monkeypatch: pytest.MonkeyPatch) -> None:
    lw = _load_script("local_worker")
    seen: dict[str, Any] = {}
    monkeypatch.setattr(os, "nice", lambda n: seen.__setitem__("nice", n))
    monkeypatch.setattr(os, "sched_getaffinity", lambda _pid: set(range(8)))
    monkeypatch.setattr(os, "sched_setaffinity", lambda _pid, cores: seen.__setitem__("cores", set(cores)))
    monkeypatch.setattr(subprocess, "run", lambda argv, **_k: seen.__setitem__("ionice", argv))
    lw.be_gentle()
    assert seen["nice"] == 19 and seen["cores"] == {0, 1, 2, 3} and seen["ionice"][:3] == ["ionice", "-c", "3"]

