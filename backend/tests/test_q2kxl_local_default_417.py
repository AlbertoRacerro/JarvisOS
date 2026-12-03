from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.modules.local_ai.runtime import host_start, llama_cpp, model_registry
from app.modules.local_ai.runtime.host_start import StrataModelState
from app.modules.local_ai.runtime.llama_cpp import LlamaCppRuntimeConfig, LlamaCppRuntimeOwner
from app.modules.local_ai.runtime.model_registry import (
    ModelEntry,
    activate_model,
    config_for_entry,
    list_models,
    read_registry,
    restore_default,
)


def _setup_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, Any]]
) -> Path:
    settings_dir = tmp_path / "settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    registry_file = settings_dir / "local_models.json"
    choice_file = settings_dir / "local_model_choice.json"
    registry_file.write_text(json.dumps({"models": entries}), encoding="utf-8")
    paths = SimpleNamespace(
        data_root=tmp_path,
        local_models_file=registry_file,
        local_model_choice_file=choice_file,
    )
    monkeypatch.setattr(model_registry, "build_paths", lambda: paths)
    monkeypatch.setattr(llama_cpp, "build_paths", lambda: paths)
    return registry_file


def _base_entries(tmp_path: Path) -> list[dict[str, Any]]:
    return [
        {
            "id": "inkling-q2kxl",
            "label": "Inkling GSQ-RCO Q2_K_XL",
            "runtime": "llama_cpp",
            "qualification": "default",
            "model_path": str(tmp_path / "models" / "q2kxl.gguf"),
            "model_sha256": "a" * 64,
            "binary_path": str(tmp_path / "b12651" / "llama-server"),
            "library_dirs": [str(tmp_path / "b12651" / "lib"), str(tmp_path / "cuda" / "lib64")],
            "pinned_build_id": "b12651",
            "served_model": "inkling-gsq-rco-q2kxl",
            "ctx_size": 32768,
            "temperature": 1.0,
            "top_p": 1.0,
            "top_k": 0,
            "min_p": 0.0,
            "reasoning_effort_analysis": "medium",
            "reasoning_effort_final": "medium",
        },
        {
            "id": "gemma",
            "label": "Gemma",
            "runtime": "llama_cpp",
            "qualification": "qualified",
            "model_path": str(tmp_path / "models" / "gemma.gguf"),
            "model_sha256": "b" * 64,
        },
        {
            "id": "inkling-sq10",
            "label": "Inkling SQ-10",
            "runtime": "strata",
            "qualification": "qualified",
            "unit": "inkling.service",
            "port": 8080,
            "served_model": "inkling-2-mini-sq10",
        },
    ]


# -----------------------------------------------------------------------------
# Acceptance Criterion 1: Registry validation for per-entry runtime overrides
# -----------------------------------------------------------------------------


def test_registry_accepts_valid_llamacpp_runtime_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = _base_entries(tmp_path)
    entries[0]["pinned_build_id"] = "  b12651  "
    entries[0]["served_model"] = "  inkling-gsq-rco-q2kxl  "
    _setup_registry(tmp_path, monkeypatch, entries)

    models, present = read_registry()
    assert present is True
    assert len(models) == 3

    q2kxl, gemma, sq10 = models
    assert q2kxl.binary_path == str(tmp_path / "b12651" / "llama-server")
    assert q2kxl.library_dirs == (
        str(tmp_path / "b12651" / "lib"),
        str(tmp_path / "cuda" / "lib64"),
    )
    assert q2kxl.pinned_build_id == "b12651"
    assert q2kxl.served_model == "inkling-gsq-rco-q2kxl"

    assert gemma.binary_path is None
    assert gemma.library_dirs is None
    assert gemma.pinned_build_id is None
    assert gemma.served_model is None

    assert sq10.binary_path is None
    assert sq10.library_dirs is None
    assert sq10.pinned_build_id is None


def test_registry_accepts_empty_library_dirs_and_explicit_nulls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = _base_entries(tmp_path)
    entries[0]["library_dirs"] = []
    entries[1]["binary_path"] = None
    entries[1]["library_dirs"] = None
    entries[1]["pinned_build_id"] = None
    entries[1]["served_model"] = None
    entries[2]["binary_path"] = None
    entries[2]["library_dirs"] = None
    entries[2]["pinned_build_id"] = None
    _setup_registry(tmp_path, monkeypatch, entries)

    models, present = read_registry()
    assert present is True
    assert models[0].library_dirs == ()
    assert models[1].binary_path is None
    assert models[2].binary_path is None


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        # binary_path: non-empty absolute path string without NUL/CR/LF
        ("binary_path", ""),
        ("binary_path", "   "),
        ("binary_path", "relative/llama-server"),
        ("binary_path", "./llama-server"),
        ("binary_path", 123),
        ("binary_path", ["/usr/bin/llama-server"]),
        ("binary_path", "/usr/bin/llama\x00server"),
        ("binary_path", "/usr/bin/llama\nserver"),
        ("binary_path", "/usr/bin/llama\rserver"),
        ("binary_path", "/usr/bin/llama\tserver"),
        ("binary_path", "/usr/bin/llama\x1bserver"),
        ("binary_path", "/usr/bin/llama\x7fserver"),
        # library_dirs: list of non-empty absolute path strings without NUL/CR/LF
        ("library_dirs", "/usr/lib"),
        ("library_dirs", 42),
        ("library_dirs", {"dir": "/usr/lib"}),
        ("library_dirs", [""]),
        ("library_dirs", ["   "]),
        ("library_dirs", ["relative/lib"]),
        ("library_dirs", ["/usr/lib", "relative/lib"]),
        ("library_dirs", [123]),
        ("library_dirs", ["/usr/lib\x00"]),
        ("library_dirs", ["/usr/lib\n"]),
        ("library_dirs", ["/usr/lib\r"]),
        ("library_dirs", ["/usr/lib\t"]),
        ("library_dirs", ["/usr/lib\x1b"]),
        ("library_dirs", ["/usr/lib:."]),
        # pinned_build_id: non-empty str (<=128, no /, \, \r, \n, \x00)
        ("pinned_build_id", ""),
        ("pinned_build_id", "   "),
        ("pinned_build_id", 12651),
        ("pinned_build_id", True),
        ("pinned_build_id", "b" * 129),
        ("pinned_build_id", "dir/b12651"),
        ("pinned_build_id", "dir\\b12651"),
        ("pinned_build_id", "b12651\n"),
        ("pinned_build_id", "b12651\r"),
        ("pinned_build_id", "b12651\x00"),
        ("pinned_build_id", "b12651\t"),
        ("pinned_build_id", "b12651\x1b"),
        # served_model on llama_cpp: non-empty str (<=128, no /, \, \r, \n, \x00)
        ("served_model", ""),
        ("served_model", "   "),
        ("served_model", 123),
        ("served_model", False),
        ("served_model", "m" * 129),
        ("served_model", "org/model"),
        ("served_model", "org\\model"),
        ("served_model", "model\n"),
        ("served_model", "model\r"),
        ("served_model", "model\x00"),
        ("served_model", "model\t"),
        ("served_model", "model\x1b"),
    ],
)
def test_registry_rejects_invalid_llamacpp_runtime_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, bad_value: Any
) -> None:
    entries = _base_entries(tmp_path)
    entries[0][field] = bad_value
    _setup_registry(tmp_path, monkeypatch, entries)

    with pytest.raises(HTTPException) as exc:
        read_registry()
    assert exc.value.status_code == 503


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("binary_path", "/opt/llama/llama-server"),
        ("binary_path", ""),
        ("library_dirs", ["/opt/llama/lib"]),
        ("library_dirs", []),
        ("pinned_build_id", "b12651"),
        ("pinned_build_id", ""),
    ],
)
@pytest.mark.parametrize("host_startable", [True, False])
def test_registry_rejects_llamacpp_fields_on_strata_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: Any,
    host_startable: bool,
) -> None:
    entries = _base_entries(tmp_path)
    if not host_startable:
        entries[2] = {
            "id": "strata-file-only",
            "label": "Strata File Only",
            "runtime": "strata",
            "qualification": "under_qualification",
            "model_path": str(tmp_path / "models" / "strata.gguf"),
            "model_sha256": "c" * 64,
        }
    entries[2][field] = value
    _setup_registry(tmp_path, monkeypatch, entries)

    with pytest.raises(HTTPException) as exc:
        read_registry()
    assert exc.value.status_code == 503


# -----------------------------------------------------------------------------
# Acceptance Criterion 2: config_for_entry isolation and backward compatibility
# -----------------------------------------------------------------------------


def test_config_for_entry_isolation_between_q2kxl_and_gemma(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = LlamaCppRuntimeConfig(
        binary_path="/shared/bin/llama-server",
        model_path="/shared/models/shared.gguf",
        model_sha256="f" * 64,
        model_id="shared-default-alias",
        library_dirs=("/shared/lib",),
        pinned_build_id="b10000",
        ctx_size=8192,
        n_gpu_layers=99,
        extra_args=("--flash-attn", "on"),
        thinking="default",
    )
    monkeypatch.setattr(model_registry, "llama_cpp_runtime_config", lambda: shared)

    entries = _base_entries(tmp_path)
    _setup_registry(tmp_path, monkeypatch, entries)
    models, _ = read_registry()
    q2kxl, gemma, _ = models

    q2kxl_cfg = config_for_entry(q2kxl)
    assert q2kxl_cfg.binary_path == str(tmp_path / "b12651" / "llama-server")
    assert q2kxl_cfg.library_dirs == (
        str(tmp_path / "b12651" / "lib"),
        str(tmp_path / "cuda" / "lib64"),
    )
    assert q2kxl_cfg.pinned_build_id == "b12651"
    assert q2kxl_cfg.model_id == "inkling-gsq-rco-q2kxl"
    assert q2kxl_cfg.model_path == str(tmp_path / "models" / "q2kxl.gguf")
    assert q2kxl_cfg.ctx_size == 32768

    # Gemma has no per-entry binary/library/build/served_model overrides; it inherits llama_cpp.json.
    gemma_cfg = config_for_entry(gemma)
    assert gemma_cfg.binary_path == "/shared/bin/llama-server"
    assert gemma_cfg.library_dirs == ("/shared/lib",)
    assert gemma_cfg.pinned_build_id == "b10000"
    assert gemma_cfg.model_id == "gemma"
    assert gemma_cfg.model_path == str(tmp_path / "models" / "gemma.gguf")
    assert gemma_cfg.ctx_size == 8192

    # A default entry without served_model retains shared.model_id (backward compatibility).
    legacy_default = ModelEntry(
        id="legacy-default",
        label="Legacy Default",
        runtime="llama_cpp",
        qualification="default",
        model_path="/shared/models/legacy.gguf",
        model_sha256="d" * 64,
    )
    legacy_cfg = config_for_entry(legacy_default)
    assert legacy_cfg.model_id == "shared-default-alias"
    assert legacy_cfg.binary_path == "/shared/bin/llama-server"
    assert legacy_cfg.library_dirs == ("/shared/lib",)
    assert legacy_cfg.pinned_build_id == "b10000"

    # A qualified entry with served_model prefers served_model over entry.id.
    qualified_aliased = ModelEntry(
        id="candidate-id",
        label="Candidate",
        runtime="llama_cpp",
        qualification="qualified",
        model_path="/shared/models/candidate.gguf",
        model_sha256="e" * 64,
        served_model="candidate-alias",
    )
    assert config_for_entry(qualified_aliased).model_id == "candidate-alias"


# -----------------------------------------------------------------------------
# Acceptance Criterion 3: activate_model switching & Strata stop-first guard
# -----------------------------------------------------------------------------


class _FakeProcess:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.returncode = -9


class _FakeStrataController:
    def __init__(self) -> None:
        self.running = False
        self.stop_fails = False
        self.events: list[tuple[str, str]] = []

    def probe(self, host: str, port: int, served_model: str) -> bool:
        return self.running

    def is_port_silent(self, host: str, port: int) -> bool:
        return not self.running

    def get_state(
        self, model_id: str, host: str, port: int, served_model: str
    ) -> StrataModelState:
        return StrataModelState(state="ready" if self.running else "stopped")

    def start(
        self, model_id: str, unit: str, host: str, port: int, served_model: str, **_kwargs: Any
    ) -> StrataModelState:
        self.events.append(("strata_start", model_id))
        self.running = True
        return StrataModelState(state="ready")

    def stop(
        self, model_id: str, unit: str, host: str, port: int, served_model: str, **_kwargs: Any
    ) -> StrataModelState:
        self.events.append(("strata_stop", model_id))
        if self.stop_fails:
            return StrataModelState(state="failed", reason="Did not stop")
        self.running = False
        return StrataModelState(state="stopped")


def test_activate_model_switches_between_q2kxl_gemma_and_strata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = _base_entries(tmp_path)
    _setup_registry(tmp_path, monkeypatch, entries)

    # Create dummy binaries and GGUF files on disk.
    for path in (
        tmp_path / "models" / "q2kxl.gguf",
        tmp_path / "models" / "gemma.gguf",
        tmp_path / "b12651" / "llama-server",
        tmp_path / "shared" / "llama-server",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")

    shared = LlamaCppRuntimeConfig(
        binary_path=str(tmp_path / "shared" / "llama-server"),
        model_path=str(tmp_path / "models" / "gemma.gguf"),
        model_sha256="b" * 64,
        model_id="shared-default",
        library_dirs=(str(tmp_path / "shared" / "lib"),),
        pinned_build_id="b10000",
        startup_wait_s=0.0,
        manage=True,
    )

    spawns: list[tuple[list[str], dict[str, str]]] = []
    timeline: list[tuple[str, str]] = []
    strata_ctrl = _FakeStrataController()
    pid_counter = {"n": 200}

    def fake_popen(args: list[str], **kwargs: Any) -> _FakeProcess:
        pid_counter["n"] += 1
        env = kwargs.get("env", {})
        spawns.append((list(args), dict(env)))
        timeline.append(("llama_start", args[0]))
        return _FakeProcess(pid_counter["n"])

    def fake_kill_group(pid: int, sig: int) -> None:
        timeline.append(("llama_stop", str(pid)))

    orig_strata_start = strata_ctrl.start
    orig_strata_stop = strata_ctrl.stop

    def wrapped_strata_start(*args: Any, **kwargs: Any) -> StrataModelState:
        timeline.append(("strata_start", args[0]))
        return orig_strata_start(*args, **kwargs)

    def wrapped_strata_stop(*args: Any, **kwargs: Any) -> StrataModelState:
        timeline.append(("strata_stop", args[0]))
        return orig_strata_stop(*args, **kwargs)

    strata_ctrl.start = wrapped_strata_start  # type: ignore[method-assign]
    strata_ctrl.stop = wrapped_strata_stop  # type: ignore[method-assign]

    monkeypatch.setenv("LD_LIBRARY_PATH", "/system/existing/lib")
    monkeypatch.setattr(model_registry, "llama_cpp_runtime_config", lambda: shared)
    monkeypatch.setattr(host_start, "get_spool_path", lambda: tmp_path / "spool")
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: strata_ctrl)

    q2kxl_entry = read_registry()[0][0]
    owner = LlamaCppRuntimeOwner(
        config_for_entry(q2kxl_entry),
        popen=fake_popen,
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(503)), **kwargs
        ),
        kill_group=fake_kill_group,
    )
    owner.active_model_id = "inkling-q2kxl"
    owner.default_model_id = "inkling-q2kxl"
    monkeypatch.setattr(model_registry, "get_llama_cpp_runtime_owner", lambda: owner)

    # 1. Start default Q2_K_XL: uses b12651 binary, b12651+cuda LD_LIBRARY_PATH, and --alias from served_model.
    owner.start()
    assert len(spawns) == 1
    args0, env0 = spawns[0]
    assert args0[0] == str(tmp_path / "b12651" / "llama-server")
    assert args0[args0.index("--alias") + 1] == "inkling-gsq-rco-q2kxl"
    assert env0["LD_LIBRARY_PATH"].startswith(
        f"{tmp_path / 'b12651' / 'lib'}:{tmp_path / 'cuda' / 'lib64'}:"
    )
    assert env0["LD_LIBRARY_PATH"].endswith("/system/existing/lib")
    assert owner.status()["build_id"] == "b12651"

    # 2. Switch to Gemma: stop-first, then shared binary + shared LD_LIBRARY_PATH + --alias gemma.
    activate_model("gemma")
    assert timeline == [
        ("llama_start", str(tmp_path / "b12651" / "llama-server")),
        ("llama_stop", "201"),
        ("llama_start", str(tmp_path / "shared" / "llama-server")),
    ]
    assert len(spawns) == 2
    args1, env1 = spawns[1]
    assert args1[0] == str(tmp_path / "shared" / "llama-server")
    assert args1[args1.index("--alias") + 1] == "gemma"
    assert env1["LD_LIBRARY_PATH"] == f"{tmp_path / 'shared' / 'lib'}:/system/existing/lib"
    assert owner.status()["build_id"] == "b10000"

    # 3. Switch to Strata SQ-10: stops Gemma llama-server first, then starts Strata.
    activate_model("inkling-sq10")
    assert timeline[-2:] == [
        ("llama_stop", "202"),
        ("strata_start", "inkling-sq10"),
    ]
    assert strata_ctrl.running is True
    assert owner.active_model_id == "inkling-sq10"

    # 4. While Strata SQ-10 is active/answering, LlamaCppRuntimeOwner.start() refuses to spawn llama-server.
    strata_owner_check = LlamaCppRuntimeOwner(
        config_for_entry(q2kxl_entry),
        popen=lambda *_, **__: pytest.fail("must not spawn llama-server while Strata answers"),
        client_factory=lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(503)), **kwargs
        ),
    )
    refused_active = strata_owner_check.start()
    assert refused_active["backend"] == "strata"

    # Even if the active entry is llama_cpp, _any_strata_answering() blocks start() with STRATA_ACTIVE.
    owner.active_model_id = "inkling-q2kxl"
    refused_probe = strata_owner_check.start()
    assert refused_probe["reason_code"] == "STRATA_ACTIVE"
    owner.active_model_id = "inkling-sq10"

    # 5. If Strata fails to stop, switching back to Q2_K_XL refuses with 409 without spawning.
    strata_ctrl.stop_fails = True
    with pytest.raises(HTTPException) as exc:
        restore_default()
    assert exc.value.status_code == 409
    assert len(spawns) == 2

    # 6. Once Strata stops cleanly, restore_default() stops Strata first, then spawns Q2_K_XL.
    strata_ctrl.stop_fails = False
    restore_default()
    assert timeline[-2:] == [
        ("strata_stop", "inkling-sq10"),
        ("llama_start", str(tmp_path / "b12651" / "llama-server")),
    ]
    assert len(spawns) == 3
    args2, env2 = spawns[2]
    assert args2[0] == str(tmp_path / "b12651" / "llama-server")
    assert args2[args2.index("--alias") + 1] == "inkling-gsq-rco-q2kxl"
    assert env2["LD_LIBRARY_PATH"].startswith(
        f"{tmp_path / 'b12651' / 'lib'}:{tmp_path / 'cuda' / 'lib64'}:"
    )
    assert owner.active_model_id == "inkling-q2kxl"


# -----------------------------------------------------------------------------
# Acceptance Criterion 4: list_models() path-free boundary
# -----------------------------------------------------------------------------


def test_list_models_never_exposes_binary_path_library_dirs_or_model_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = _base_entries(tmp_path)
    _setup_registry(tmp_path, monkeypatch, entries)
    (tmp_path / "models").mkdir(parents=True, exist_ok=True)
    (tmp_path / "models" / "q2kxl.gguf").write_bytes(b"q2kxl")
    (tmp_path / "models" / "gemma.gguf").write_bytes(b"gemma")

    strata_ctrl = _FakeStrataController()
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: strata_ctrl)
    monkeypatch.setattr(
        model_registry,
        "get_llama_cpp_runtime_owner",
        lambda: SimpleNamespace(
            active_model_id="inkling-q2kxl",
            status=lambda: {"model_loaded": True, "runtime_reachable": True},
        ),
    )

    payload = list_models()
    assert payload["registry_present"] is True
    assert payload["active_id"] == "inkling-q2kxl"
    for row in payload["models"]:
        assert "binary_path" not in row
        assert "library_dirs" not in row
        assert "model_path" not in row
        assert "pinned_build_id" not in row
    serialized = json.dumps(payload)
    assert str(tmp_path) not in serialized
    assert "llama-server" not in serialized
    assert "b12651" not in serialized
    assert "cuda" not in serialized


def test_cold_start_get_owner_and_start_configured_model_uses_default_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = _base_entries(tmp_path)
    _setup_registry(tmp_path, monkeypatch, entries)

    for path in (
        tmp_path / "models" / "q2kxl.gguf",
        tmp_path / "b12651" / "llama-server",
        tmp_path / "shared" / "llama-server",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")

    shared = LlamaCppRuntimeConfig(
        binary_path=str(tmp_path / "shared" / "llama-server"),
        model_path=str(tmp_path / "models" / "gemma.gguf"),
        model_sha256="b" * 64,
        model_id="shared-default",
        library_dirs=(str(tmp_path / "shared" / "lib"),),
        pinned_build_id="b10000",
        startup_wait_s=0.0,
        manage=True,
    )

    spawns: list[tuple[list[str], dict[str, str]]] = []

    def fake_popen(args: list[str], **kwargs: Any) -> _FakeProcess:
        spawns.append((list(args), dict(kwargs.get("env", {}))))
        return _FakeProcess(301)

    strata_ctrl = _FakeStrataController()
    monkeypatch.setenv("LD_LIBRARY_PATH", "/system/existing/lib")
    monkeypatch.setattr(llama_cpp, "_OWNER", None)
    monkeypatch.setattr(model_registry, "llama_cpp_runtime_config", lambda: shared)
    monkeypatch.setattr(llama_cpp, "llama_cpp_runtime_config", lambda: shared)
    monkeypatch.setattr(host_start, "get_strata_controller", lambda: strata_ctrl)

    owner = llama_cpp.get_llama_cpp_runtime_owner()
    owner._popen = fake_popen
    owner._client_factory = lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(503)), **kwargs
    )
    assert owner.active_model_id == "inkling-q2kxl"
    assert owner.default_model_id == "inkling-q2kxl"
    assert owner.config.binary_path == str(tmp_path / "b12651" / "llama-server")
    assert owner.config.pinned_build_id == "b12651"
    assert owner.config.model_id == "inkling-gsq-rco-q2kxl"

    model_registry.start_configured_model()
    assert len(spawns) == 1
    args0, env0 = spawns[0]
    assert args0[0] == str(tmp_path / "b12651" / "llama-server")
    assert args0[args0.index("--alias") + 1] == "inkling-gsq-rco-q2kxl"
    assert env0["LD_LIBRARY_PATH"].startswith(
        f"{tmp_path / 'b12651' / 'lib'}:{tmp_path / 'cuda' / 'lib64'}:"
    )
    assert owner.status()["build_id"] == "b12651"
    monkeypatch.setattr(llama_cpp, "_OWNER", None)
