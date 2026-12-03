"""Tests for Spec 384: STRATA-FAST-SWITCH-1 (measure and minimise local Strata model switch latency).

Covers:
1. scripts/benchmarks/strata_switch_bench.py:
   - Phase-breakdown math & aggregation
   - Strata log parser (regex matching weight_read_s, vram_upload_s, engine_init_s, units ms/s) and /api-monitor JSON
   - Loopback and port-8000 guard
   - Vault guard integration
   - Plain-Italian summary table formatting
   - Idle check (/slots is_processing)
   - Benchmark orchestration with mock runner
2. page_cache.py:
   - MemAvailable safety floor refusal
   - posix_fadvise POSIX_FADV_WILLNEED call when safe
   - Async background prewarm helper
   - Missing file / non-Linux fallback
3. host_start.py:
   - StrataRuntimeController tight polling (0.1s default, configurable)
   - Loopback /unload probing with strict loopback & port-8000 checks
   - Fail-closed fallback to service.control stop on 404/403/network error
   - Timing attributes (last_stop_duration_s, last_start_dispatch_s, last_switch_mode)
4. sage.py & supervisor.py:
   - Maintainer-first guard: /slots busy wait and timeout refusal
   - Early overlap page-cache prewarm on enqueue_sage_consult
   - Batched multi-item swap with gate_steps_json timing breakdown
   - Supervisor avoiding redundant steps after specialist consult queued while preserving batching
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.core import packs, vault
from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.supervisor import _has_non_consult_work
from app.modules.consult.sage import (
    FAKE_SAGE_ENV,
    SageQueueItem,
    clear_sage_queue,
    enqueue_sage_consult,
    flush_sage_queue,
)
from app.modules.consult.service import ConsultRequest, request_consult
from app.modules.local_ai.runtime import host_start, model_registry, page_cache
from tests.test_consult_380_flow import BRIEF, DIGEST

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import vault_guard  # noqa: E402
from scripts.benchmarks import strata_switch_bench as bench  # noqa: E402

# ==============================================================================
# 1. Benchmark: strata_switch_bench.py tests
# ==============================================================================

def test_bench_loopback_and_port_8000_guard() -> None:
    """Benchmark refuses non-loopback hosts and strictly refuses port 8000."""
    # Allowed loopback
    p1 = bench.validate_loopback_url("http://127.0.0.1:8080")
    assert p1.port == 8080
    assert bench.is_loopback_host(p1.hostname or "")

    p2 = bench.validate_loopback_url("http://localhost:8081")
    assert p2.port == 8081

    # Port 8000 refused
    with pytest.raises(ValueError, match="Port 8000 is refused"):
        bench.validate_loopback_url("http://127.0.0.1:8000")

    with pytest.raises(ValueError, match="Port 8000 is refused"):
        bench.validate_loopback_url("http://localhost:8000")

    # Non-loopback refused
    with pytest.raises(ValueError, match="not a loopback interface"):
        bench.validate_loopback_url("http://192.168.1.100:8080")

    with pytest.raises(ValueError, match="not a loopback interface"):
        bench.validate_loopback_url("http://example.com:8080")

    # Invalid scheme
    with pytest.raises(ValueError, match="Invalid URL scheme"):
        bench.validate_loopback_url("ftp://127.0.0.1:8080")


def test_bench_vault_guard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Benchmark respects vault guard and exits 3 if paths touch the vault."""
    vault_dir = tmp_path / "protected_vault"
    vault_dir.mkdir()
    monkeypatch.setenv(vault_guard.VAULT_PATH_ENV, str(vault_dir))

    inside_vault = vault_dir / "result.json"
    code = bench.main(["--output", str(inside_vault)])
    assert code == vault_guard.REFUSED_EXIT


def test_bench_log_parser_and_api_monitor() -> None:
    """Strata log parser handles log lines (seconds and ms) as well as /api-monitor dict."""
    # Test text log with mixed units
    log_sample = """
    2026-11-26 14:00:00 [info] Engine starting up...
    2026-11-26 14:00:05 [info] weights read in 12.345 s
    2026-11-26 14:00:07 [info] VRAM upload in 3450 ms
    2026-11-26 14:00:08 [info] engine init: 1.25 s
    2026-11-26 14:00:09 [info] ready to serve requests
    """
    subphases = bench.parse_strata_subphases(log_sample)
    assert subphases["weight_read_s"] == 12.345
    assert subphases["vram_upload_s"] == 3.450
    assert subphases["engine_init_s"] == 1.250

    # Test api-monitor dict
    monitor_dict = {
        "weight_read_s": 8.5,
        "vram_upload_ms": 2500,
        "engine_init_s": 0.8,
    }
    parsed_dict = bench.parse_strata_subphases(monitor_dict)
    assert parsed_dict["weight_read_s"] == 8.5
    assert parsed_dict["vram_upload_s"] == 2.5
    assert parsed_dict["engine_init_s"] == 0.8


def test_bench_host_idle_check() -> None:
    """Host idle check polls /slots and waits until all is_processing are False."""
    call_count = 0

    def mock_getter(url: str, timeout: float) -> list[dict[str, Any]]:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            return [{"id": 0, "is_processing": True}]
        return [{"id": 0, "is_processing": False}]

    # Should wait until call_count is 3 and return True
    idle = bench.check_host_idle(
        "http://127.0.0.1:8080",
        timeout_s=5.0,
        poll_s=0.01,
        getter=mock_getter,
    )
    assert idle is True
    assert call_count == 3


def test_bench_host_idle_check_timeout() -> None:
    """Host idle check times out and returns False when model is continuously busy."""
    def mock_getter_busy(url: str, timeout: float) -> list[dict[str, Any]]:
        return [{"id": 0, "is_processing": True}]

    idle = bench.check_host_idle(
        "http://127.0.0.1:8080",
        timeout_s=0.1,
        poll_s=0.02,
        getter=mock_getter_busy,
    )
    assert idle is False


def test_bench_summary_and_italian_table() -> None:
    """Phase-breakdown math aggregation and Italian summary table formatting."""
    timings = [
        bench.SwitchPhaseTimings("default_to_specialist", 1, stop_old_s=1.0, start_dispatch_s=0.2, model_ready_s=10.0, first_token_s=0.5, total_switch_s=11.7),
        bench.SwitchPhaseTimings("default_to_specialist", 2, stop_old_s=1.2, start_dispatch_s=0.1, model_ready_s=10.2, first_token_s=0.4, total_switch_s=11.9),
    ]
    summary = bench.summarize_timings(timings)
    assert summary["runs"] == 2
    assert summary["stop_old_s_avg"] == 1.1
    assert summary["start_dispatch_s_avg"] == 0.15
    assert summary["model_ready_s_avg"] == 10.1
    assert summary["first_token_s_avg"] == 0.45
    assert summary["total_switch_s_avg"] == 11.8

    result_data = {
        "runs": 2,
        "default_to_specialist_summary": summary,
        "specialist_to_default_summary": summary,
        "host_ram_snapshot": {"mem_total_gib": 32.0, "mem_available_gib": 24.5},
        "decode_speed_check": {"before_tok_s": 35.2, "after_tok_s": 35.1},
        "page_cache_residency": {"default_model": {"residency_ratio": 1.0}},
        "subphases": {"weight_read_s": 4.5, "vram_upload_s": 1.2},
    }
    table = bench.format_italian_summary(result_data)
    assert "Riepilogo Switch Strata" in table
    assert "default -> specialist" in table
    assert "specialist -> default" in table
    assert "RAM Host: MemTotal = 32.00 GiB, MemAvailable = 24.50 GiB" in table
    assert "Velocità di decodifica modello predefinito" in table
    assert "prima = 35.20 tok/s, dopo = 35.10 tok/s" in table
    assert "Residenza cache pagina (default_model): 100.0%" in table


def test_bench_full_mock_run(tmp_path: Path) -> None:
    """Full benchmark run with mock runner emits valid result.json structure."""
    def mock_switch(source: str, target: str, direction: str, run_idx: int) -> bench.SwitchPhaseTimings:
        return bench.SwitchPhaseTimings(
            direction=direction,
            run_index=run_idx,
            stop_old_s=0.5,
            start_dispatch_s=0.1,
            model_ready_s=5.0,
            first_token_s=0.3,
            total_switch_s=5.9,
            switch_mode="loopback_unload",
        )

    res = bench.run_benchmark(
        base_url="http://127.0.0.1:8080",
        runs=2,
        slots_checker=lambda: True,
        switch_runner=mock_switch,
        decode_checker=lambda m: 42.0,
        check_decode=True,
    )
    assert res["runs"] == 2
    assert len(res["default_to_specialist_runs"]) == 2
    assert len(res["specialist_to_default_runs"]) == 2
    assert res["default_to_specialist_summary"]["total_switch_s_avg"] == 5.9
    assert res["decode_speed_check"]["before_tok_s"] == 42.0
    assert res["decode_speed_check"]["after_tok_s"] == 42.0


# ==============================================================================
# 2. Page Cache: page_cache.py tests
# ==============================================================================

def test_page_cache_safety_floor_refusal(tmp_path: Path) -> None:
    """can_prewarm refuses if MemAvailable would drop below safety floor."""
    import stat

    dummy_model = tmp_path / "model.gguf"
    dummy_model.write_bytes(b"0" * 1024)

    meminfo_file = tmp_path / "meminfo"
    # Set MemAvailable to 11 GiB, file is 2 GiB, floor is 10 GiB -> 11 - 2 = 9 < 10 -> REFUSED!
    gib_kb = 1024 * 1024
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {11 * gib_kb} kB\n", encoding="utf-8")

    # Mock file size to 2 GiB
    with patch.object(Path, "stat") as mock_stat:
        mock_stat.return_value.st_size = 2 * 1024 * 1024 * 1024
        mock_stat.return_value.st_mode = stat.S_IFREG | 0o644
        allowed, reason = page_cache.can_prewarm(
            dummy_model,
            safety_floor_bytes=10 * 1024 * 1024 * 1024,
            meminfo_path=meminfo_file,
        )
        assert not allowed
        assert "insufficient_ram_headroom" in reason

    # Now set MemAvailable to 15 GiB -> 15 - 2 = 13 >= 10 -> ALLOWED!
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {15 * gib_kb} kB\n", encoding="utf-8")
    with patch.object(Path, "stat") as mock_stat:
        mock_stat.return_value.st_size = 2 * 1024 * 1024 * 1024
        mock_stat.return_value.st_mode = stat.S_IFREG | 0o644
        allowed, reason = page_cache.can_prewarm(
            dummy_model,
            safety_floor_bytes=10 * 1024 * 1024 * 1024,
            meminfo_path=meminfo_file,
        )
        assert allowed
        assert reason == "ok"


def test_page_cache_missing_file_and_meminfo(tmp_path: Path) -> None:
    """can_prewarm safely handles missing model file or missing /proc/meminfo."""
    allowed, reason = page_cache.can_prewarm(tmp_path / "nonexistent.bin")
    assert not allowed
    assert reason == "file_not_found"

    model_f = tmp_path / "exists.bin"
    model_f.write_bytes(b"data")
    allowed, reason = page_cache.can_prewarm(model_f, meminfo_path=tmp_path / "no_meminfo")
    assert not allowed
    assert reason == "meminfo_unavailable"


def test_page_cache_prewarm_calls_fadvise(tmp_path: Path) -> None:
    """prewarm_model_file calls os.posix_fadvise with POSIX_FADV_WILLNEED when permitted."""
    model_f = tmp_path / "model.bin"
    model_f.write_bytes(b"model data")

    meminfo_file = tmp_path / "meminfo"
    gib_kb = 1024 * 1024
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {20 * gib_kb} kB\n", encoding="utf-8")

    fadvise_calls = []

    def mock_fadvise(fd: int, offset: int, length: int, advice: int) -> None:
        fadvise_calls.append((offset, length, advice))

    with patch("os.posix_fadvise", mock_fadvise):
        ok = page_cache.prewarm_model_file(
            model_f,
            safety_floor_bytes=10 * 1024 * 1024 * 1024,
            meminfo_path=meminfo_file,
        )
        assert ok is True
        assert len(fadvise_calls) == 1
        assert fadvise_calls[0] == (0, 0, os.POSIX_FADV_WILLNEED)


def test_page_cache_prewarm_async(tmp_path: Path) -> None:
    """prewarm_model_file_async returns a daemon thread that executes in background."""
    model_f = tmp_path / "model.bin"
    model_f.write_bytes(b"model data")

    meminfo_file = tmp_path / "meminfo"
    gib_kb = 1024 * 1024
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {20 * gib_kb} kB\n", encoding="utf-8")

    thread = page_cache.prewarm_model_file_async(
        model_f,
        safety_floor_bytes=10 * 1024 * 1024 * 1024,
        meminfo_path=meminfo_file,
    )
    assert thread is not None
    assert thread.daemon is True
    thread.join(timeout=2.0)
    assert not thread.is_alive()


# ==============================================================================
# 3. Host Start: host_start.py tests
# ==============================================================================

def test_host_start_tight_polling_default_and_config() -> None:
    """StrataRuntimeController defaults poll_interval_s to 0.1s and allows custom value."""
    ctrl = host_start.StrataRuntimeController()
    assert ctrl._poll_interval_s == 0.1

    ctrl_custom = host_start.StrataRuntimeController(poll_interval_s=0.05)
    assert ctrl_custom._poll_interval_s == 0.05


def test_host_start_loopback_unload_and_load_guards() -> None:
    """try_loopback_unload and try_loopback_load enforce loopback and refuse port 8000."""
    # Port 8000 refused
    assert not host_start.try_loopback_unload("127.0.0.1", 8000, "model")
    assert not host_start.try_loopback_load("127.0.0.1", 8000, "model")

    # Non-loopback refused
    assert not host_start.try_loopback_unload("192.168.1.50", 8080, "model")
    assert not host_start.try_loopback_load("192.168.1.50", 8080, "model")


def test_host_start_fast_unload_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """StrataRuntimeController.stop uses loopback unload when opted in and falls back on error."""
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setenv("JARVISOS_HOSTOPS_SPOOL", str(spool))

    probe_results = [True, False]  # First ready, then stops

    def mock_probe(h: str, p: int, m: str) -> bool:
        return probe_results.pop(0) if probe_results else False

    # 1. Fast unload succeeds
    ctrl = host_start.StrataRuntimeController(
        probe_fn=mock_probe,
        unload_fn=lambda h, p, m: True,
        poll_interval_s=0.01,
    )
    st = ctrl.stop("test-model", "test.service", "127.0.0.1", 8080, "test-model", try_fast_unload=True)
    assert st.state == "stopped"
    assert st.last_action == "unload"
    assert ctrl.last_switch_mode == "loopback_unload"
    assert ctrl.last_stop_duration_s >= 0.0

    # 2. Fast unload fails (e.g. 404/network error) -> falls back to hostops spool
    spool_receipts = spool / "receipts"
    spool_receipts.mkdir(parents=True, exist_ok=True)

    def write_ok_receipt(spool_path: Path) -> None:
        # Check for request file and write receipt
        req_files = list((spool_path / "requests").glob("*.json"))
        if req_files:
            req_id = req_files[0].stem
            (spool_path / "receipts" / f"{req_id}.json").write_text(
                json.dumps({"schema": host_start.RECEIPT_SCHEMA, "request_id": req_id, "outcome": "ok"}),
                encoding="utf-8",
            )

    probe_results = [True, False]
    ctrl_fallback = host_start.StrataRuntimeController(
        probe_fn=mock_probe,
        unload_fn=lambda h, p, m: False,  # Unload fails!
        poll_interval_s=0.01,
    )

    # In background thread write ok receipt as soon as request appears
    def _receipt_worker() -> None:
        for _ in range(50):
            write_ok_receipt(spool)
            time.sleep(0.01)

    threading.Thread(target=_receipt_worker, daemon=True).start()

    st_fallback = ctrl_fallback.stop(
        "test-model", "test.service", "127.0.0.1", 8080, "test-model", try_fast_unload=True
    )
    assert st_fallback.state == "stopped"
    assert st_fallback.last_action == "stop"
    assert ctrl_fallback.last_switch_mode == "hostops"


def test_host_start_fast_load_stays_loading_until_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A loopback load still in progress reads as loading, not stopped, so no fallback starts (spec 415)."""
    spool = tmp_path / "spool"
    spool.mkdir()
    monkeypatch.setenv("JARVISOS_HOSTOPS_SPOOL", str(spool))
    now = [1000.0]
    ctrl = host_start.StrataRuntimeController(
        probe_fn=lambda h, p, m: False,
        load_fn=lambda h, p, m: True,
        clock_fn=lambda: now[0],
        timeout_s=600,
    )
    st = ctrl.start("test-model", "test.service", "127.0.0.1", 8080, "test-model", try_fast_load=True)
    assert st.state == "loading"
    now[0] += 120
    assert ctrl.get_state("test-model", "127.0.0.1", 8080, "test-model").state == "loading"
    now[0] += 600
    assert ctrl.get_state("test-model", "127.0.0.1", 8080, "test-model").state == "failed"


# ==============================================================================
# 4. Sage & Supervisor: sage.py & supervisor.py tests
# ==============================================================================

@pytest.fixture()
def fast_switch_env(isolated_data_root: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    clear_sage_queue()
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "brief.md").write_text(BRIEF, encoding="utf-8")
    (pack / "jarvis_pack.toml").write_text(
        'id = "orchard"\n[sensitivity]\nterms = ["secretfruit"]\n'
        '[search_guard]\nmin_groups = 2\nexact_combinations = [["root", "fungus"]]\n'
        'groups = [["soil", "dirt"], ["tree", "apple"]]\n'
        '[consult]\nbrief = "brief.md"\nnucleus_heading = "Nucleus"\n',
        encoding="utf-8",
    )
    v = tmp_path / "vault"
    v.mkdir()
    (v / "jarvis_vault.toml").write_text(
        '[[local_only]]\nid = "L1"\ntext = "proprietary irrigation nozzle geometry"\n\n'
        '[[protected_propositions]]\nid = "P1"\ntext = "subterranean moisture sensor array"\n',
        encoding="utf-8",
    )
    (v / "consult.toml").write_text(
        f'consult_mode = "ask"\nbrief_sha256 = "{DIGEST}"\nsage_model_id = "sage"\n'
        '[[trusted_accounts]]\nid = "acc1"\nagent = "claude"\nmodel = "fake-primary"\ntraining_off_verified_on = 2026-11-25\n',
        encoding="utf-8",
    )
    settings_dir = tmp_path / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    registry_file = settings_dir / "local_models.json"
    choice_file = settings_dir / "local_model_choice.json"

    models = [
        {
            "id": "inkling",
            "label": "Inkling",
            "runtime": "strata",
            "qualification": "default",
            "host": "127.0.0.1",
            "port": 8080,
            "unit": "inkling.service",
            "served_model": "inkling",
        },
        {
            "id": "sage",
            "label": "Sage",
            "runtime": "strata",
            "qualification": "qualified",
            "host": "127.0.0.1",
            "port": 8080,
            "unit": "sage.service",
            "served_model": "sage",
            "model_path": str((tmp_path / "sage.gguf").resolve()),
        },
    ]
    (tmp_path / "sage.gguf").write_text("fake-sage-model", encoding="utf-8")
    registry_file.write_text(json.dumps({"models": models}), encoding="utf-8")
    choice_file.write_text(json.dumps({"model": "inkling"}), encoding="utf-8")

    from types import SimpleNamespace
    paths = SimpleNamespace(
        data_root=tmp_path,
        local_models_file=registry_file,
        local_model_choice_file=choice_file,
    )
    monkeypatch.setattr(model_registry, "build_paths", lambda: paths)
    monkeypatch.setattr("app.core.paths.build_paths", lambda: paths)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))

    monkeypatch.setenv(packs.PACK_PATH_ENV, str(pack))
    monkeypatch.setenv(vault.VAULT_PATH_ENV, str(v))
    monkeypatch.setenv("JARVISOS_CONSULT_FAKE_TRANSPORT", "1")
    monkeypatch.setenv(FAKE_SAGE_ENV, "Risposta rapida specialistica di Sage.")

    packs._load.cache_clear()
    vault._load.cache_clear()
    initialize_database()
    with open_sqlite_connection() as conn:
        yield conn
    packs._load.cache_clear()
    vault._load.cache_clear()
    clear_sage_queue()


def test_maintainer_first_slots_busy_wait_and_abort(
    fast_switch_env: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flush_sage_queue waits if /slots is busy; if still busy past timeout, refuses swap."""
    turn_id = "turn-maintainer-busy"
    req = ConsultRequest(kind="ideas", question="Question for Sage?", modules=["M1"], local_only=True, turn_id=turn_id)
    out = request_consult(fast_switch_env, req)
    assert out.status == "queued_for_sage"

    # Mock wait_strata_slots_idle to return (False, 1.5) -> timeout while maintainer in flight!
    monkeypatch.setattr(
        "app.modules.consult.sage.wait_strata_slots_idle",
        lambda host, port, **kwargs: (False, 1.5),
    )

    swap_called = False

    def mock_activate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal swap_called
        swap_called = True
        return {}

    monkeypatch.setattr(model_registry, "activate_model", mock_activate)

    results = flush_sage_queue(turn_id, connection=fast_switch_env)
    assert len(results) == 0
    # Swap must NEVER have been initiated because maintainer was in flight!
    assert swap_called is False

    # Check attempt marked failed with maintainer_busy
    row = fast_switch_env.execute("SELECT state, gate_steps_json FROM consult_attempts WHERE id = ?", (out.consult_id,)).fetchone()
    assert row is not None
    assert row[0] == "failed"
    steps = json.loads(row[1])
    assert any(s.get("reason") == "maintainer_busy" for s in steps)


def test_maintainer_first_slots_wait_then_proceed(
    fast_switch_env: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flush_sage_queue waits for /slots to clear, then performs swap and records all phase timings."""
    turn_id = "turn-maintainer-cleared"
    req1 = ConsultRequest(kind="ideas", question="Q1 for Sage?", modules=["M1"], local_only=True, turn_id=turn_id)
    req2 = ConsultRequest(kind="critique", question="Q2 for Sage?", modules=["M1"], local_only=True, turn_id=turn_id)

    out1 = request_consult(fast_switch_env, req1)
    out2 = request_consult(fast_switch_env, req2)
    assert out1.status == "queued_for_sage"
    assert out2.status == "queued_for_sage"

    # Mock wait_strata_slots_idle to simulate 0.8s wait before maintainer finished
    monkeypatch.setattr(
        "app.modules.consult.sage.wait_strata_slots_idle",
        lambda host, port, **kwargs: (True, 0.825),
    )
    # Mock model ready
    monkeypatch.setattr("app.modules.consult.sage._wait_strata_ready", lambda m, **kwargs: True)
    monkeypatch.setattr(model_registry, "activate_model", lambda m, persist_choice=True, **kwargs: {})

    results = flush_sage_queue(turn_id, connection=fast_switch_env)
    assert len(results) == 2

    for cid in (out1.consult_id, out2.consult_id):
        row = fast_switch_env.execute("SELECT state, gate_steps_json FROM consult_attempts WHERE id = ?", (cid,)).fetchone()
        assert row is not None
        assert row[0] == "sent"
        steps = json.loads(row[1])
        swap_step = next((s for s in steps if s.get("step") == "sage_swap"), None)
        assert swap_step is not None
        assert swap_step["result"] == "pass"
        # Verify all phase timings are recorded
        assert swap_step["wait_idle_s"] == 0.825
        assert "stop_old_s" in swap_step
        assert "start_ready_s" in swap_step
        assert swap_step["swap_to_sage_s"] > 0
        assert swap_step["swap_back_s"] > 0
        assert swap_step["total_swap_s"] > 0
        assert "switch_mode" in swap_step


def test_early_overlap_prewarm_on_enqueue(
    fast_switch_env: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """enqueue_sage_consult triggers non-blocking page-cache prewarm for Sage model file."""
    prewarmed_files = []

    def mock_prewarm_async(file_path: str | Path, **kwargs: Any) -> Any:
        prewarmed_files.append(str(file_path))
        return None

    monkeypatch.setattr("app.modules.local_ai.runtime.page_cache.prewarm_model_file_async", mock_prewarm_async)

    item = SageQueueItem(
        consult_id="cid-overlap-1",
        turn_id="turn-overlap",
        workspace_id=None,
        thread_id=None,
        kind="ideas",
        question="How to optimize Strata switches?",
        context="context",
        modules=["M1"],
    )
    enqueue_sage_consult(item)

    assert len(prewarmed_files) == 1
    assert "sage.gguf" in prewarmed_files[0]


def test_supervisor_has_non_consult_work_helper() -> None:
    """_has_non_consult_work returns True only when pending non-consult steps remain."""
    # Empty plan
    assert not _has_non_consult_work({})
    assert not _has_non_consult_work({"steps": []})

    # Plan with only completed steps
    completed_plan = {
        "steps": [
            {"text": "Search literature", "status": "done"},
            {"text": "Run calculations", "status": "completed"},
        ]
    }
    assert not _has_non_consult_work(completed_plan)

    # Plan with pending non-consult step
    pending_plan = {
        "steps": [
            {"text": "Search literature", "status": "done"},
            {"text": "Run thermal calculations", "status": "pending"},
        ]
    }
    assert _has_non_consult_work(pending_plan)

    # Plan with pending consult step (should return False)
    consult_pending_plan = {
        "steps": [
            {"text": "Search literature", "status": "done"},
            {"text": "Consult Sage expert on irrigation", "status": "pending"},
        ]
    }
    assert not _has_non_consult_work(consult_pending_plan)


def test_supervisor_avoids_redundant_steps_after_consult_queued() -> None:
    """When a consult is queued and no pending non-consult steps remain, tools are restricted to consult/plan."""
    from app.modules.agents.hermes.supervisor import HermesSupervisor

    sup = HermesSupervisor.__new__(HermesSupervisor)
    sup.turn_step_count = 1
    sup.turn_cap = 10
    sup.turn_sage_queued = True
    sup.active_turn_plan = {
        "steps": [
            {"text": "Initial research", "status": "done"},
            {"text": "Consult Sage", "status": "pending"},
        ]
    }

    frame = {
        "tools": [
            {"name": "jarvis_repo_read"},
            {"name": "jarvis_paper_search"},
            {"name": "jarvis_consult"},
            {"name": "jarvis_turn_plan"},
        ],
        "allowed_tools": ["jarvis_repo_read", "jarvis_paper_search", "jarvis_consult", "jarvis_turn_plan"],
    }

    # Call the real production helper on HermesSupervisor
    restricted = sup._apply_sage_overlap_restriction(frame)
    assert restricted is True

    # Verify only consult and plan tools remain admitted
    remaining_names = [t["name"] for t in frame["tools"]]
    assert "jarvis_repo_read" not in remaining_names
    assert "jarvis_paper_search" not in remaining_names
    assert "jarvis_consult" in remaining_names
    assert "jarvis_turn_plan" in remaining_names
    assert frame["allowed_tools"] == ["jarvis_consult", "jarvis_turn_plan"]

    # Without a turn plan, tools must NOT be prematurely stripped
    sup.active_turn_plan = {}
    frame2 = {"tools": [{"name": "jarvis_python"}], "allowed_tools": ["jarvis_python"]}
    assert sup._apply_sage_overlap_restriction(frame2) is False
    assert frame2["allowed_tools"] == ["jarvis_python"]


def test_probe_strata_readiness_respects_unloaded_status() -> None:
    """probe_strata_readiness returns False when /v1/models reports status.value == 'unloaded'."""
    class _Resp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self.status_code = 200
            self._payload = payload

        def json(self) -> dict[str, Any]:
            return self._payload

    class _Client:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def __enter__(self) -> _Client:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str) -> _Resp:
            return _Resp(self._payload)

    unloaded_payload = {"data": [{"id": "m1", "status": {"value": "unloaded"}}]}
    loaded_payload = {"data": [{"id": "m1", "status": {"value": "loaded"}}]}
    legacy_payload = {"data": [{"id": "m1"}]}

    assert host_start.probe_strata_readiness(
        "127.0.0.1", 18091, "m1", client_factory=lambda **kw: _Client(unloaded_payload)
    ) is False
    assert host_start.probe_strata_readiness(
        "127.0.0.1", 18091, "m1", client_factory=lambda **kw: _Client(loaded_payload)
    ) is True
    assert host_start.probe_strata_readiness(
        "127.0.0.1", 18091, "m1", client_factory=lambda **kw: _Client(legacy_payload)
    ) is True
    assert bench.is_model_loaded_response(unloaded_payload, "m1") is False
    assert bench.is_model_loaded_response(loaded_payload, "m1") is True


def test_wait_strata_slots_idle_timeout_is_fail_closed() -> None:
    """wait_strata_slots_idle treats httpx.TimeoutException as busy (fail-closed), not idle."""
    import httpx

    from app.modules.consult.sage import wait_strata_slots_idle

    class _TimeoutClient:
        def __enter__(self) -> _TimeoutClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def get(self, url: str) -> Any:
            raise httpx.ReadTimeout("busy")

    is_idle, wait_s = wait_strata_slots_idle(
        "127.0.0.1", 18091, timeout_s=0.05, poll_s=0.02, client_factory=lambda **kw: _TimeoutClient()
    )
    assert is_idle is False
    assert wait_s >= 0.04


# ==============================================================================
# 5. Fast Path Off-By-Default, Deadlines, RAM Fallback & Finally Cleanup Tests
# ==============================================================================

def test_fast_path_off_by_default_in_controller_and_activate_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fast loopback path is OFF by default in controller and activate_model."""
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "requests").mkdir(parents=True, exist_ok=True)
    (spool / "receipts").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_HOSTOPS_SPOOL", str(spool))

    unload_called = False
    load_called = False

    def mock_unload(h: str, p: int, m: str) -> bool:
        nonlocal unload_called
        unload_called = True
        return True

    def mock_load(h: str, p: int, m: str) -> bool:
        nonlocal load_called
        load_called = True
        return True

    ctrl = host_start.StrataRuntimeController(
        probe_fn=lambda h, p, m: False,
        unload_fn=mock_unload,
        load_fn=mock_load,
        poll_interval_s=0.01,
    )
    # Default enable_fast_path is False
    assert ctrl.enable_fast_path is False

    # Receipt generator worker
    def _receipt_worker() -> None:
        for _ in range(50):
            req_files = list((spool / "requests").glob("*.json"))
            for rf in req_files:
                req_id = rf.stem
                receipt_f = spool / "receipts" / f"{req_id}.json"
                if not receipt_f.exists():
                    receipt_f.write_text(
                        json.dumps({"schema": host_start.RECEIPT_SCHEMA, "request_id": req_id, "outcome": "ok"}),
                        encoding="utf-8",
                    )
            time.sleep(0.01)

    th = threading.Thread(target=_receipt_worker, daemon=True)
    th.start()

    # stop() without try_fast_unload -> MUST use hostops, not loopback unload
    st_stop = ctrl.stop("test-m", "test.service", "127.0.0.1", 8080, "test-m")
    assert st_stop.state == "stopped"
    assert st_stop.last_action == "stop"
    assert ctrl.last_switch_mode == "hostops"
    assert unload_called is False

    # start() without try_fast_load -> MUST use hostops, not loopback load
    st_start = ctrl.start("test-m", "test.service", "127.0.0.1", 8080, "test-m")
    assert st_start.state == "loading"
    assert st_start.last_action == "start"
    assert ctrl.last_switch_mode == "hostops"
    assert load_called is False

    # Now verify activate_model defaults to try_fast_switch=False
    settings_dir = tmp_path / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    registry_file = settings_dir / "local_models.json"
    choice_file = settings_dir / "local_model_choice.json"

    models = [
        {
            "id": "m1",
            "label": "M1",
            "runtime": "strata",
            "qualification": "default",
            "host": "127.0.0.1",
            "port": 8080,
            "unit": "m1.service",
            "served_model": "m1",
        },
        {
            "id": "m2",
            "label": "M2",
            "runtime": "strata",
            "qualification": "qualified",
            "host": "127.0.0.1",
            "port": 8080,
            "unit": "m2.service",
            "served_model": "m2",
        },
    ]
    registry_file.write_text(json.dumps({"models": models}), encoding="utf-8")
    choice_file.write_text(json.dumps({"model": "m1"}), encoding="utf-8")

    from types import SimpleNamespace

    paths = SimpleNamespace(
        data_root=tmp_path,
        local_models_file=registry_file,
        local_model_choice_file=choice_file,
    )
    monkeypatch.setattr(model_registry, "build_paths", lambda: paths)
    monkeypatch.setattr("app.core.paths.build_paths", lambda: paths)
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: ctrl)

    model_registry.activate_model("m2")
    # Verify neither unload nor load was called because fast path is off by default!
    assert unload_called is False
    assert load_called is False


def test_bench_ram_not_released_fallback(tmp_path: Path) -> None:
    """In fast mode, if MemAvailable does not rise by fraction of model size, fall back to hostops stop."""
    meminfo_file = tmp_path / "meminfo"
    gib_kb = 1024 * 1024
    # MemAvailable 10 GiB before and after -> 0 GiB increase
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {10 * gib_kb} kB\n", encoding="utf-8")

    model_file = tmp_path / "source.gguf"
    model_file.write_bytes(b"0" * 1024)

    hostops_calls: list[tuple[str, str]] = []
    current_loaded = {"inkling-2-mini-sq-10"}

    def mock_hostops(spool: Path, unit: str, action: str, timeout: float) -> tuple[bool, float]:
        hostops_calls.append((unit, action))
        if action == "stop":
            if "inkling" in unit:
                current_loaded.discard("inkling-2-mini-sq-10")
            elif "sage" in unit:
                current_loaded.discard("sage-a1.5")
        elif action == "start":
            if "inkling" in unit:
                current_loaded.add("inkling-2-mini-sq-10")
            elif "sage" in unit:
                current_loaded.add("sage-a1.5")
        return True, 0.05

    def mock_unload(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, Any]:
        current_loaded.discard(payload.get("model", ""))
        return 200, {}

    def mock_load(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, Any]:
        current_loaded.add(payload.get("model", ""))
        return 200, {}

    orig_stat = Path.stat

    def mock_stat(self: Path, **kwargs: Any) -> Any:
        res = orig_stat(self, **kwargs)
        if self.name == "source.gguf":
            return os.stat_result((
                res.st_mode,
                res.st_ino,
                res.st_dev,
                res.st_nlink,
                res.st_uid,
                res.st_gid,
                4 * 1024 * 1024 * 1024,
                res.st_atime,
                res.st_mtime,
                res.st_ctime,
            ))
        return res

    with patch.object(Path, "stat", mock_stat):
        res = bench.run_benchmark(
            base_url="http://127.0.0.1:8080",
            mode="fast",
            runs=1,
            default_model_path=model_file,
            specialist_model_path=model_file,
            meminfo_path=meminfo_file,
            min_ram_release_ratio=0.5,
            cleanup_restore_timeout_s=0.1,
            slots_checker=lambda: True,
            hostops_control_fn=mock_hostops,
            port_silent_fn=lambda h, p: True,
            models_probe_fn=lambda u, m: m in current_loaded,
            decode_checker=lambda m: 30.0,
            unload_poster_fn=mock_unload,
            load_poster_fn=mock_load,
            first_token_poster_fn=lambda u, p, t: (200, {}),
        )

    # First run default -> specialist
    run0 = res["default_to_specialist_runs"][0]
    assert run0["unload_released_ram"] is False
    assert run0["unload_ram_delta_bytes"] == 0
    # Hostops stop was called exactly ONCE for inkling because RAM was not released!
    assert hostops_calls.count(("jarvisos-strata-inkling.service", "stop")) == 1


def test_bench_load_wall_deadline_fallback(tmp_path: Path) -> None:
    """When /load exceeds wall-clock deadline, bench falls back to hostops stop+start of target unit."""
    meminfo_file = tmp_path / "meminfo"
    gib_kb = 1024 * 1024
    meminfo_file.write_text(f"MemTotal: {32 * gib_kb} kB\nMemAvailable: {25 * gib_kb} kB\n", encoding="utf-8")

    hostops_calls: list[tuple[str, str]] = []
    current_loaded = {"inkling-2-mini-sq-10"}

    def mock_hostops(spool: Path, unit: str, action: str, timeout: float) -> tuple[bool, float]:
        hostops_calls.append((unit, action))
        if action == "stop":
            if "inkling" in unit:
                current_loaded.discard("inkling-2-mini-sq-10")
            elif "sage" in unit:
                current_loaded.discard("sage-a1.5")
        elif action == "start":
            if "inkling" in unit:
                current_loaded.add("inkling-2-mini-sq-10")
            elif "sage" in unit:
                current_loaded.add("sage-a1.5")
        return True, 0.05

    def mock_unload(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, Any]:
        current_loaded.discard(payload.get("model", ""))
        return 200, {}

    def hanging_load_poster(url: str, payload: dict[str, Any], timeout: float) -> tuple[int, Any]:
        time.sleep(0.15)
        return 200, {}

    res = bench.run_benchmark(
        base_url="http://127.0.0.1:8080",
        mode="fast",
        runs=1,
        load_deadline_s=0.05,  # Very short deadline!
        cleanup_restore_timeout_s=0.1,
        meminfo_path=meminfo_file,
        slots_checker=lambda: True,
        hostops_control_fn=mock_hostops,
        port_silent_fn=lambda h, p: True,
        models_probe_fn=lambda u, m: m in current_loaded,
        decode_checker=lambda m: 30.0,
        unload_poster_fn=mock_unload,
        load_poster_fn=hanging_load_poster,
        first_token_poster_fn=lambda u, p, t: (200, {}),
    )

    run0 = res["default_to_specialist_runs"][0]
    assert run0["load_timed_out"] is True
    # Hostops stop AND start were called on the target specialist unit after /load timed out!
    assert ("jarvisos-strata-sage.service", "stop") in hostops_calls
    assert ("jarvisos-strata-sage.service", "start") in hostops_calls
    assert run0["switch_mode"] == "hostops"


def test_bench_restore_default_in_finally(tmp_path: Path) -> None:
    """Finally block ensures specialist is stopped and default is loaded, recording final_state in result.json."""
    hostops_calls: list[tuple[str, str]] = []

    def mock_hostops(spool: Path, unit: str, action: str, timeout: float) -> tuple[bool, float]:
        hostops_calls.append((unit, action))
        return True, 0.05

    # Simulate default model not loaded initially during cleanup
    model_loaded_state = {"default": False}

    def mock_models_probe(url: str, model: str) -> bool:
        if model == "inkling-2-mini-sq-10":
            # If start was called, it becomes loaded
            if ("jarvisos-strata-inkling.service", "start") in hostops_calls:
                return True
            return model_loaded_state["default"]
        return False

    out_file = tmp_path / "result.json"

    # Run benchmark that raises an error midway
    def failing_runner(source: str, target: str, direction: str, run_idx: int) -> Any:
        raise RuntimeError("Simulated crash during benchmark run")

    with pytest.raises(RuntimeError, match="Simulated crash"):
        bench.run_benchmark(
            base_url="http://127.0.0.1:8080",
            runs=1,
            output_path=out_file,
            cleanup_restore_timeout_s=0.1,
            slots_checker=lambda: True,
            switch_runner=failing_runner,
            hostops_control_fn=mock_hostops,
            port_silent_fn=lambda h, p: True,
            models_probe_fn=mock_models_probe,
        )

    # Verify finally block ran:
    # 1. Specialist was stopped
    assert ("jarvisos-strata-sage.service", "stop") in hostops_calls
    # 2. Default unit was stopped and started
    assert ("jarvisos-strata-inkling.service", "stop") in hostops_calls
    assert ("jarvisos-strata-inkling.service", "start") in hostops_calls
    # 3. result.json was written with final_state
    assert out_file.is_file()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is True
    assert saved["final_state"]["default_model_loaded"] is True


def test_bench_max_wall_s_skips_remaining_runs() -> None:
    """Benchmark stops and records remaining runs as skipped when max_wall_s is reached."""
    call_count = 0

    def mock_switch(source: str, target: str, direction: str, run_idx: int) -> bench.SwitchPhaseTimings:
        nonlocal call_count
        call_count += 1
        time.sleep(0.05)
        return bench.SwitchPhaseTimings(
            direction=direction,
            run_index=run_idx,
            stop_old_s=1.0,
            start_dispatch_s=0.1,
            model_ready_s=1.0,
            first_token_s=0.1,
            total_switch_s=2.2,
        )

    res = bench.run_benchmark(
        base_url="http://127.0.0.1:8080",
        runs=3,
        max_wall_s=0.03,  # Shorter than one switch
        slots_checker=lambda: True,
        switch_runner=mock_switch,
        decode_checker=lambda m: 30.0,
    )

    d2s = res["default_to_specialist_runs"]
    s2d = res["specialist_to_default_runs"]
    assert any(r["skipped"] is True for r in d2s + s2d)
    assert res["skipped_runs_count"] > 0
    skipped_run = next(r for r in d2s + s2d if r["skipped"] is True)
    assert "max_wall_s" in skipped_run["skip_reason"]
    assert skipped_run["total_switch_s"] == 0.0


def test_bench_finally_skips_default_start_when_specialist_stop_unconfirmed(tmp_path: Path) -> None:
    """Stop-first invariant: finally never starts default when specialist stop is not confirmed."""
    hostops_calls: list[tuple[str, str]] = []

    def mock_hostops(spool: Path, unit: str, action: str, timeout: float) -> tuple[bool, float]:
        hostops_calls.append((unit, action))
        if unit == "jarvisos-strata-sage.service" and action == "stop":
            return False, 0.05
        return True, 0.05

    out_file = tmp_path / "result.json"

    def failing_runner(source: str, target: str, direction: str, run_idx: int) -> Any:
        raise RuntimeError("Simulated crash")

    with pytest.raises(RuntimeError, match="Simulated crash"):
        bench.run_benchmark(
            base_url="http://127.0.0.1:8080",
            runs=1,
            output_path=out_file,
            cleanup_restore_timeout_s=0.1,
            slots_checker=lambda: True,
            switch_runner=failing_runner,
            hostops_control_fn=mock_hostops,
            port_silent_fn=lambda h, p: True,
            models_probe_fn=lambda u, m: False,
        )

    assert ("jarvisos-strata-sage.service", "stop") in hostops_calls
    assert ("jarvisos-strata-inkling.service", "start") not in hostops_calls
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is False
    assert "specialist stop not confirmed" in saved["final_state"]["default_start_error"]


def test_has_non_consult_work_reads_title_key() -> None:
    """_has_non_consult_work recognizes jarvis_turn_plan steps stored under 'title'."""
    from app.modules.agents.hermes.supervisor import _has_non_consult_work

    consult_only = {"steps": [{"id": "s1", "title": "Consult Sage specialist", "status": "pending"}]}
    assert _has_non_consult_work(consult_only) is False

    mixed = {
        "steps": [
            {"id": "s1", "title": "Consult Sage specialist", "status": "pending"},
            {"id": "s2", "title": "Compute pressure drop", "status": "pending"},
        ]
    }
    assert _has_non_consult_work(mixed) is True


def test_fast_load_immediate_ready_clears_last_action() -> None:
    """Immediate-ready fast /load clears last_action so a later stop reports stopped, not loading."""
    probe_ready = {"val": False}
    now = {"t": 100.0}

    def load_fn(host: str, port: int, model: str) -> bool:
        probe_ready["val"] = True
        return True

    ctrl = host_start.StrataRuntimeController(
        probe_fn=lambda h, p, m: probe_ready["val"],
        load_fn=load_fn,
        clock_fn=lambda: now["t"],
        enable_fast_path=True,
    )
    st = ctrl.start("sage", "sage.service", "127.0.0.1", 8080, "sage")
    assert st.state == "ready"
    assert st.last_action is None
    assert st.last_request_time is None

    # If the process later disappears, get_state must NOT report loading.
    probe_ready["val"] = False
    now["t"] = 105.0
    st2 = ctrl.get_state("sage", "127.0.0.1", 8080, "sage")
    assert st2.state != "loading"
    assert st2.state in {"stopped", "requires host start"}


def test_check_host_idle_fails_closed_on_timeout() -> None:
    """check_host_idle keeps polling and returns False on /slots timeout instead of assuming idle."""
    import urllib.error

    now = {"t": 0.0}

    def fake_clock() -> float:
        now["t"] += 1.0
        return now["t"]

    def raise_timeout(url: str, timeout: float) -> Any:
        raise urllib.error.URLError(TimeoutError("timed out"))

    assert (
        bench.check_host_idle(
            "http://127.0.0.1:8080",
            timeout_s=2.0,
            poll_s=0.1,
            getter=raise_timeout,
            clock_fn=fake_clock,
            sleep_fn=lambda s: None,
        )
        is False
    )


def test_bench_normal_switch_refuses_start_when_port_not_silent(tmp_path: Path) -> None:
    """Stop-first invariant: normal hostops switch aborts if port stays open after ok stop receipt."""
    hostops_calls: list[tuple[str, str]] = []

    def mock_hostops(spool: Path, unit: str, action: str, timeout: float) -> tuple[bool, float]:
        hostops_calls.append((unit, action))
        return True, 0.05

    with pytest.raises(RuntimeError, match="hostops stop not confirmed"):
        bench.run_benchmark(
            base_url="http://127.0.0.1:8080",
            mode="hostops",
            runs=1,
            cleanup_restore_timeout_s=0.1,
            slots_checker=lambda: True,
            hostops_control_fn=mock_hostops,
            port_silent_fn=lambda h, p: False,
            models_probe_fn=lambda u, m: False,
        )

    assert ("jarvisos-strata-inkling.service", "stop") in hostops_calls
    assert ("jarvisos-strata-sage.service", "start") not in hostops_calls


# ==============================================================================
# 6. Hostops Start-Timeout Indeterminacy & Bounded Readiness Polling Tests
# ==============================================================================


def _make_fake_hostops_harness(
    tmp_path: Path,
    *,
    receipt_script: dict[tuple[str, str], list[tuple[str | None, float, str | None]]],
    ready_delays: dict[str, float] | None = None,
    initial_active_units: set[str] | None = None,
) -> dict[str, Any]:
    """Build an offline fake-hostops spool and monotonic clock harness."""
    spool = tmp_path / "spool"
    (spool / "requests").mkdir(parents=True, exist_ok=True)
    (spool / "receipts").mkdir(parents=True, exist_ok=True)

    now = [1000.0]
    active_units = set(initial_active_units or {"jarvisos-strata-inkling.service"})
    unit_started_at: dict[str, float] = {}
    if "jarvisos-strata-inkling.service" in active_units:
        unit_started_at["jarvisos-strata-inkling.service"] = 0.0
    events: list[tuple[str, str, str | None]] = []
    probe_log: list[tuple[str, float]] = []
    delays = dict(ready_delays or {})
    seen_requests: set[str] = set()

    unit_for_model = {
        "inkling-2-mini-sq-10": "jarvisos-strata-inkling.service",
        "sage-a1.5": "jarvisos-strata-sage.service",
    }
    unit_for_port = {
        18091: "jarvisos-strata-inkling.service",
        18092: "jarvisos-strata-sage.service",
    }

    def _process_requests() -> None:
        for req_file in sorted((spool / "requests").glob("*.json")):
            req_id = req_file.stem
            if req_id in seen_requests:
                continue
            seen_requests.add(req_id)
            receipt_file = spool / "receipts" / f"{req_id}.json"
            if receipt_file.exists():
                continue
            req = json.loads(req_file.read_text(encoding="utf-8"))
            unit = req["args"]["unit"]
            action = req["args"]["action"]
            script_list = receipt_script.get((unit, action))
            if script_list:
                outcome, cmd_duration_s, err = script_list.pop(0)
            else:
                outcome, cmd_duration_s, err = ("ok", 0.5, None)
            now[0] += cmd_duration_s
            events.append((unit, action, outcome))
            if action == "stop" and outcome == "ok":
                active_units.discard(unit)
                unit_started_at.pop(unit, None)
            elif action == "start" and outcome in ("ok", "timeout"):
                active_units.add(unit)
                unit_started_at[unit] = now[0] - cmd_duration_s
            if outcome is not None:
                receipt_file.write_text(
                    json.dumps(
                        {
                            "schema": host_start.RECEIPT_SCHEMA,
                            "request_id": req_id,
                            "outcome": outcome,
                            "error": err,
                        }
                    ),
                    encoding="utf-8",
                )

    def fake_sleep(dt: float) -> None:
        now[0] += dt
        _process_requests()

    def fake_port_silent(_host: str, port: int) -> bool:
        unit = unit_for_port.get(port)
        if unit is not None:
            return unit not in active_units
        return len(active_units) == 0

    def fake_models_probe(_url: str, model: str) -> bool:
        probe_log.append((model, now[0]))
        unit = unit_for_model[model]
        if unit not in active_units:
            return False
        started_at = unit_started_at.get(unit, 0.0)
        return (now[0] - started_at) >= delays.get(model, 5.0)

    return {
        "spool": spool,
        "now": now,
        "clock_fn": lambda: now[0],
        "sleep_fn": fake_sleep,
        "port_silent_fn": fake_port_silent,
        "models_probe_fn": fake_models_probe,
        "events": events,
        "probe_log": probe_log,
        "active_units": active_units,
    }


def test_bench_hostops_start_timeout_polls_until_ready(tmp_path: Path) -> None:
    """Start receipt with outcome='timeout' continues bounded readiness polling until ready."""
    harness = _make_fake_hostops_harness(
        tmp_path,
        receipt_script={
            ("jarvisos-strata-sage.service", "start"): [("ok", 0.5, None)],
            # Mirrors j-20261202T205103Z-59af19: inkling start hits 60s host command timeout while still loading.
            ("jarvisos-strata-inkling.service", "start"): [
                ("timeout", 60.0, "a host command exceeded its time limit")
            ],
        },
        ready_delays={
            "sage-a1.5": 5.0,
            "inkling-2-mini-sq-10": 150.0,
        },
    )

    res = bench.run_benchmark(
        default_url="http://127.0.0.1:18091",
        specialist_url="http://127.0.0.1:18092",
        spool_path=harness["spool"],
        mode="hostops",
        runs=1,
        startup_timeout_s=360.0,
        cleanup_restore_timeout_s=360.0,
        slots_checker=lambda: True,
        decode_checker=lambda m: 30.0,
        port_silent_fn=harness["port_silent_fn"],
        models_probe_fn=harness["models_probe_fn"],
        first_token_poster_fn=lambda u, p, t: (200, {}),
        clock_fn=harness["clock_fn"],
        sleep_fn=harness["sleep_fn"],
    )

    s2d = res["specialist_to_default_runs"][0]
    assert s2d["start_dispatch_s"] >= 60.0
    assert s2d["model_ready_s"] >= 89.0
    assert s2d["total_switch_s"] >= 149.0
    assert res["final_state"]["specialist_unit_stopped"] is True
    assert res["final_state"]["default_model_loaded"] is True


def test_bench_hostops_start_timeout_exceeds_startup_limit_and_restores_safely(tmp_path: Path) -> None:
    """Start timeout that never loads fails at startup_timeout_s and restores default stop-first."""
    harness = _make_fake_hostops_harness(
        tmp_path,
        receipt_script={
            ("jarvisos-strata-sage.service", "start"): [
                ("timeout", 60.0, "a host command exceeded its time limit")
            ],
            ("jarvisos-strata-inkling.service", "start"): [
                ("timeout", 60.0, "a host command exceeded its time limit")
            ],
        },
        ready_delays={
            "sage-a1.5": 10000.0,  # Never ready within 360s startup limit
            "inkling-2-mini-sq-10": 140.0,  # Restores within 360s cleanup limit despite 60s timeout
        },
    )
    out_file = tmp_path / "result.json"

    with pytest.raises(RuntimeError, match="Timed out waiting for sage-a1.5 ready"):
        bench.run_benchmark(
            default_url="http://127.0.0.1:18091",
            specialist_url="http://127.0.0.1:18092",
            spool_path=harness["spool"],
            mode="hostops",
            runs=1,
            startup_timeout_s=360.0,
            cleanup_restore_timeout_s=360.0,
            output_path=out_file,
            slots_checker=lambda: True,
            decode_checker=lambda m: 30.0,
            port_silent_fn=harness["port_silent_fn"],
            models_probe_fn=harness["models_probe_fn"],
            first_token_poster_fn=lambda u, p, t: (200, {}),
            clock_fn=harness["clock_fn"],
            sleep_fn=harness["sleep_fn"],
        )

    events = harness["events"]
    sage_stop_idx = next(
        i for i, (u, a, o) in enumerate(events) if u == "jarvisos-strata-sage.service" and a == "stop" and o == "ok"
    )
    inkling_restore_start_idx = next(
        i for i, (u, a, _) in enumerate(events) if u == "jarvisos-strata-inkling.service" and a == "start"
    )
    assert sage_stop_idx < inkling_restore_start_idx

    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is True
    assert saved["final_state"]["default_model_loaded"] is True


@pytest.mark.parametrize("failure_outcome", ["failed", "refused", "cancelled", None])
def test_bench_hostops_real_start_failures_fail_immediately(
    tmp_path: Path, failure_outcome: str | None
) -> None:
    """Real start failures (failed/refused/cancelled/missing receipt) fail without readiness polling."""
    harness = _make_fake_hostops_harness(
        tmp_path,
        receipt_script={
            ("jarvisos-strata-sage.service", "start"): [
                (failure_outcome, 1.0 if failure_outcome else 0.0, "boom" if failure_outcome else None)
            ],
            ("jarvisos-strata-inkling.service", "start"): [("ok", 0.5, None)],
        },
        ready_delays={"inkling-2-mini-sq-10": 5.0},
    )
    out_file = tmp_path / "result.json"

    with pytest.raises(RuntimeError, match="hostops start failed for jarvisos-strata-sage.service"):
        bench.run_benchmark(
            default_url="http://127.0.0.1:18091",
            specialist_url="http://127.0.0.1:18092",
            spool_path=harness["spool"],
            mode="hostops",
            runs=1,
            startup_timeout_s=360.0,
            cleanup_restore_timeout_s=360.0,
            output_path=out_file,
            slots_checker=lambda: True,
            decode_checker=lambda m: 30.0,
            port_silent_fn=harness["port_silent_fn"],
            models_probe_fn=harness["models_probe_fn"],
            first_token_poster_fn=lambda u, p, t: (200, {}),
            clock_fn=harness["clock_fn"],
            sleep_fn=harness["sleep_fn"],
        )

    assert not any(model == "sage-a1.5" for model, _t in harness["probe_log"])
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is True
    assert saved["final_state"]["default_model_loaded"] is True


def test_bench_hostops_stop_timeout_preserves_stop_first(tmp_path: Path) -> None:
    """Stop receipt with outcome='timeout' must fail stop-first in both switch and finally."""
    # 1. Stop timeout during switch aborts before starting specialist
    harness_switch = _make_fake_hostops_harness(
        tmp_path / "case_switch",
        receipt_script={
            ("jarvisos-strata-inkling.service", "stop"): [("timeout", 60.0, "stop timed out")],
        },
    )
    with pytest.raises(RuntimeError, match="hostops stop not confirmed for jarvisos-strata-inkling.service"):
        bench.run_benchmark(
            default_url="http://127.0.0.1:18091",
            specialist_url="http://127.0.0.1:18092",
            spool_path=harness_switch["spool"],
            mode="hostops",
            runs=1,
            startup_timeout_s=360.0,
            cleanup_restore_timeout_s=360.0,
            slots_checker=lambda: True,
            decode_checker=lambda m: 30.0,
            port_silent_fn=harness_switch["port_silent_fn"],
            models_probe_fn=harness_switch["models_probe_fn"],
            clock_fn=harness_switch["clock_fn"],
            sleep_fn=harness_switch["sleep_fn"],
        )
    assert not any(
        u == "jarvisos-strata-sage.service" and a == "start" for u, a, _ in harness_switch["events"]
    )

    # 2. Stop timeout on specialist during finally refuses to start default
    harness_finally = _make_fake_hostops_harness(
        tmp_path / "case_finally",
        receipt_script={
            ("jarvisos-strata-sage.service", "stop"): [("timeout", 60.0, "stop timed out")],
        },
        initial_active_units={"jarvisos-strata-sage.service"},
    )
    out_file = tmp_path / "finally_result.json"

    def crash_switch(*_args: Any) -> Any:
        raise RuntimeError("mid-switch crash")

    with pytest.raises(RuntimeError, match="mid-switch crash"):
        bench.run_benchmark(
            default_url="http://127.0.0.1:18091",
            specialist_url="http://127.0.0.1:18092",
            spool_path=harness_finally["spool"],
            mode="hostops",
            runs=1,
            output_path=out_file,
            cleanup_restore_timeout_s=360.0,
            slots_checker=lambda: True,
            switch_runner=crash_switch,
            decode_checker=lambda m: 30.0,
            port_silent_fn=harness_finally["port_silent_fn"],
            models_probe_fn=harness_finally["models_probe_fn"],
            clock_fn=harness_finally["clock_fn"],
            sleep_fn=harness_finally["sleep_fn"],
        )

    assert not any(
        u == "jarvisos-strata-inkling.service" and a == "start" for u, a, _ in harness_finally["events"]
    )
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is False
    assert "specialist stop not confirmed" in saved["final_state"]["default_start_error"]


def test_bench_finally_restore_real_start_failure_records_error(tmp_path: Path) -> None:
    """If finally restore start fails (outcome='failed'), it records default_start_error immediately."""
    harness = _make_fake_hostops_harness(
        tmp_path,
        receipt_script={
            ("jarvisos-strata-sage.service", "stop"): [("ok", 0.5, None)],
            ("jarvisos-strata-inkling.service", "stop"): [("ok", 0.5, None)],
            ("jarvisos-strata-inkling.service", "start"): [("failed", 1.0, "unit failed")],
        },
        initial_active_units={"jarvisos-strata-sage.service"},
    )
    out_file = tmp_path / "restore_fail.json"

    def crash_switch(*_args: Any) -> Any:
        raise RuntimeError("mid-switch crash")

    with pytest.raises(RuntimeError, match="mid-switch crash"):
        bench.run_benchmark(
            default_url="http://127.0.0.1:18091",
            specialist_url="http://127.0.0.1:18092",
            spool_path=harness["spool"],
            mode="hostops",
            runs=1,
            output_path=out_file,
            cleanup_restore_timeout_s=360.0,
            slots_checker=lambda: True,
            switch_runner=crash_switch,
            decode_checker=lambda m: 30.0,
            port_silent_fn=harness["port_silent_fn"],
            models_probe_fn=harness["models_probe_fn"],
            clock_fn=harness["clock_fn"],
            sleep_fn=harness["sleep_fn"],
        )

    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["final_state"]["specialist_unit_stopped"] is True
    assert saved["final_state"]["default_model_loaded"] is False
    assert "hostops start failed for jarvisos-strata-inkling.service" in saved["final_state"]["default_start_error"]
    assert harness["now"][0] < 1020.0


