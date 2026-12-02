"""Offline coverage of slow Strata starts and fallback recovery."""
import json
import threading
from types import SimpleNamespace

import pytest

from app.modules.local_ai.runtime import host_start, model_registry


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    spool = tmp_path / "spool"
    (spool / "receipts").mkdir(parents=True)
    monkeypatch.setenv("JARVISOS_HOSTOPS_SPOOL", str(spool))
    clock = [0.0]
    ready = [False]
    controller = host_start.StrataRuntimeController(
        clock_fn=lambda: clock[0], probe_fn=lambda *_: ready[0],
        port_silence_probe_fn=lambda *_: True, timeout_s=600,
    )
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: controller)
    monkeypatch.setattr(model_registry, "read_stored_model_choice", lambda: None)
    model_file = tmp_path / "fallback.gguf"
    model_file.write_bytes(b"fake")
    monkeypatch.setattr(model_registry, "peek_model_sha256", lambda *_: (None, False))
    strata = model_registry.ModelEntry("strata", "Strata", "strata", "default", unit="strata.service",
                                       port=9876, served_model="strata")
    fallback = model_registry.ModelEntry("fallback", "Fallback", "llama_cpp", "qualified",
                                         model_path=str(model_file))
    entries = [strata, fallback]
    monkeypatch.setattr(model_registry, "llama_cpp_runtime_config", lambda: SimpleNamespace(manage=True))
    monkeypatch.setattr(model_registry, "config_for_entry", lambda _: object())
    class Owner:
        active_model_id = "strata"
        starts = 0
        stops = 0
        def start(self):
            self.starts += 1
        def stop(self):
            self.stops += 1
    owner = Owner()
    monkeypatch.setattr(model_registry, "get_llama_cpp_runtime_owner", lambda: owner)
    def receipt(outcome):
        state = controller.start("strata", "strata.service", "127.0.0.1", 9876, "strata")
        (spool / "receipts" / f"{state.last_request_id}.json").write_text(json.dumps({
            "schema": host_start.RECEIPT_SCHEMA, "request_id": state.last_request_id, "outcome": outcome,
        }))
    return controller, clock, ready, entries, owner, receipt


def state(controller):
    return controller.get_state("strata", "127.0.0.1", 9876, "strata")


def test_timeout_stays_loading_and_cannot_start_fallback(scenario):
    controller, clock, _, entries, owner, receipt = scenario
    receipt("timeout")
    clock[0] = 90
    assert state(controller).state == "loading"
    assert state(controller).elapsed_seconds == 90
    assert not model_registry.determine_fallback(entries)[0]
    model_registry._ensure_fallback_started(owner, entries[1], entries)
    assert owner.active_model_id == "strata" and owner.starts == 0


@pytest.mark.parametrize("outcome", ["failed", "cancelled", "interrupted"])
def test_failure_receipts_allow_fallback(scenario, outcome):
    controller, _, _, entries, _, receipt = scenario
    receipt(outcome)
    assert state(controller).state == "failed"
    assert model_registry.determine_fallback(entries)[1] == entries[1]


def test_timeout_past_limit_allows_fallback(scenario):
    controller, clock, _, entries, _, receipt = scenario
    receipt("timeout")
    clock[0] = 601
    assert state(controller).state == "failed"
    assert model_registry.determine_fallback(entries)[1] == entries[1]


def test_ready_strata_replaces_managed_fallback_without_writing_registry(scenario, tmp_path, monkeypatch):
    _, _, ready, entries, owner, receipt = scenario
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"models": [
        {"id": "strata", "label": "Strata", "runtime": "strata", "qualification": "default",
         "unit": "strata.service", "port": 9876, "served_model": "strata"},
        {"id": "fallback", "label": "Fallback", "runtime": "llama_cpp", "qualification": "qualified",
         "model_path": entries[1].model_path, "model_sha256": "a" * 64},
    ]}))
    before = registry.read_bytes()
    monkeypatch.setattr(model_registry, "build_paths", lambda: SimpleNamespace(local_models_file=registry))
    receipt("failed")
    model_registry._ensure_fallback_started(owner, entries[1], entries)
    assert owner.active_model_id == "fallback" and owner.starts == 1
    ready[0] = True
    assert model_registry.get_active_model_entry().id == entries[0].id
    assert owner.stops == 1 and owner.active_model_id == "strata"
    assert registry.read_bytes() == before


def test_unmanaged_fallback_is_not_stopped(scenario, monkeypatch):
    _, _, ready, entries, owner, receipt = scenario
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    monkeypatch.setattr(model_registry, "llama_cpp_runtime_config", lambda: SimpleNamespace(manage=False))
    receipt("failed")
    model_registry._ensure_fallback_started(owner, entries[1], entries)
    ready[0] = True
    assert model_registry.list_models()["active_id"] == "strata"
    assert owner.stops == 0


def test_explicit_temporary_selection_is_not_recovered(scenario, monkeypatch):
    controller, _, ready, entries, owner, _ = scenario
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    monkeypatch.setattr(controller, "stop", lambda *_: SimpleNamespace(state="stopped"))
    owner.switch_model = lambda *_: {}
    owner._automatic_fallback_id = "fallback"
    model_registry.activate_model("fallback", persist_choice=False)
    ready[0] = True
    assert model_registry.get_active_model_entry().id == "fallback"
    assert model_registry.list_models()["active_id"] == "fallback"
    assert owner.stops == 0


def test_ineligible_recovery_does_not_wait_for_owner_lock(scenario, monkeypatch):
    _, _, _, entries, owner, _ = scenario
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    owner._lock = threading.Lock()
    owner.active_model_id = "fallback"
    result = []
    with owner._lock:
        thread = threading.Thread(target=lambda: result.append(model_registry.get_active_model_entry()))
        thread.start()
        thread.join(timeout=1)
        assert not thread.is_alive()
    assert result == [entries[1]]


def test_immediate_timeout_receipt_stays_loading(scenario, monkeypatch):
    controller, _, _, _, _, _ = scenario
    monkeypatch.setattr(host_start, "check_receipt", lambda *_: ("timeout", "timed out"))
    assert controller.start("strata", "strata.service", "127.0.0.1", 9876, "strata").state == "loading"


def test_initial_automatic_fallback_recovers(scenario, monkeypatch):
    from app.modules.local_ai.runtime import llama_cpp

    _, _, ready, entries, _, receipt = scenario
    receipt("failed")
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    monkeypatch.setattr(llama_cpp, "_OWNER", None)
    monkeypatch.setattr(llama_cpp, "LlamaCppRuntimeOwner", lambda _: SimpleNamespace(stop=lambda: None))
    owner = llama_cpp.get_llama_cpp_runtime_owner()
    assert owner.active_model_id == owner._automatic_fallback_id == "fallback"
    ready[0] = True
    model_registry._recover_configured_strata(owner, entries)
    assert owner.active_model_id == "strata"
    assert owner._automatic_fallback_id is None


def test_initial_no_spool_fallback_has_no_marker(scenario, monkeypatch):
    from app.modules.local_ai.runtime import llama_cpp

    _, _, _, entries, _, _ = scenario
    monkeypatch.delenv("JARVISOS_HOSTOPS_SPOOL")
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    monkeypatch.setattr(llama_cpp, "_OWNER", None)
    monkeypatch.setattr(llama_cpp, "LlamaCppRuntimeOwner", lambda _: SimpleNamespace())
    owner = llama_cpp.get_llama_cpp_runtime_owner()
    assert owner.active_model_id == "fallback"
    assert getattr(owner, "_automatic_fallback_id", None) is None


def test_fallback_does_not_wait_for_owner_lock(scenario):
    _, _, _, entries, owner, receipt = scenario
    receipt("failed")
    owner._lock = threading.RLock()
    with owner._lock:
        thread = threading.Thread(target=model_registry._ensure_fallback_started, args=(owner, entries[1], entries))
        thread.start()
        thread.join(timeout=1)
        assert not thread.is_alive()
    assert owner.active_model_id == "strata" and owner.starts == 0
    assert getattr(owner, "_automatic_fallback_id", None) is None


def test_fallback_rechecks_active_identity(scenario, monkeypatch):
    controller, _, _, entries, owner, receipt = scenario
    receipt("failed")
    owner._lock = threading.RLock()
    def probe(*_):
        owner.active_model_id = "explicit"
        return False
    monkeypatch.setattr(controller, "probe", probe)
    model_registry._ensure_fallback_started(owner, entries[1], entries)
    assert owner.active_model_id == "explicit" and owner.starts == 0
    assert getattr(owner, "_automatic_fallback_id", None) is None


def test_eligible_recovery_does_not_wait_for_owner_lock(scenario, monkeypatch):
    _, _, ready, entries, owner, _ = scenario
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    owner._lock = threading.RLock()
    owner.active_model_id = owner._automatic_fallback_id = "fallback"
    ready[0] = True
    result = []
    with owner._lock:
        thread = threading.Thread(target=lambda: result.append(model_registry.get_active_model_entry()))
        thread.start()
        thread.join(timeout=1)
        assert not thread.is_alive()
    assert result == [entries[1]]
    assert model_registry.get_active_model_entry() == entries[0]
    assert owner.stops == 1


def test_initial_fallback_marker_survives_strata_ready_race(scenario, monkeypatch):
    from app.modules.local_ai.runtime import llama_cpp

    _, _, ready, entries, _, receipt = scenario
    receipt("failed")
    monkeypatch.setattr(model_registry, "read_registry", lambda: (entries, True))
    monkeypatch.setattr(llama_cpp, "_OWNER", None)
    original = model_registry.find_fallback_llama_entry

    def find_then_ready(rows):
        found = original(rows)
        ready[0] = True  # Strata answers right after the initial fallback decision.
        return found

    monkeypatch.setattr(model_registry, "find_fallback_llama_entry", find_then_ready)
    monkeypatch.setattr(llama_cpp, "LlamaCppRuntimeOwner", lambda _: SimpleNamespace(stop=lambda: None))
    owner = llama_cpp.get_llama_cpp_runtime_owner()
    assert owner.active_model_id == owner._automatic_fallback_id == "fallback"
    model_registry._recover_configured_strata(owner, entries)
    assert owner.active_model_id == "strata"


def test_fallback_rechecks_strata_state_inside_lock(scenario, monkeypatch):
    controller, _, _, entries, owner, receipt = scenario
    receipt("failed")
    owner._lock = threading.RLock()
    original_probe = controller.probe

    def probe_then_restart(*args):
        result = original_probe(*args)
        # A concurrent activation restarts the same Strata model before the fallback takes the lock.
        controller.start("strata", "strata.service", "127.0.0.1", 9876, "strata")
        return result

    monkeypatch.setattr(controller, "probe", probe_then_restart)
    model_registry._ensure_fallback_started(owner, entries[1], entries)
    assert owner.active_model_id == "strata" and owner.starts == 0
    assert getattr(owner, "_automatic_fallback_id", None) is None
    assert controller.cached_state("strata") == "loading"
