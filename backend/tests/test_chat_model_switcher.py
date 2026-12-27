from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.modules.local_ai.runtime import model_registry


def test_list_models_exposes_safe_engine_and_spec_metadata_without_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gguf = tmp_path / "model-a.gguf"
    gguf.write_bytes(b"weights")
    binary = tmp_path / "llama-server"
    binary.write_bytes(b"bin")
    registry = tmp_path / "local_models.json"
    registry.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "qwen4-35b-a3b-stq",
                        "label": "Qwen4 35B-A3B (Basalt)",
                        "engine": "Basalt v0.11.0",
                        "runtime": "strata",
                        "qualification": "default",
                        "unit": "jarvisos-strata-qwen4.service",
                        "port": 18084,
                        "served_model": "Qwen4-35B-A3B-STQ-2.750bpw-12GB",
                        "ctx_size": 131072,
                        "vision": True,
                        "thinking": "on",
                        "native_tools": False,
                    },
                    {
                        "id": "nano-siphon",
                        "label": "Mistral 5 Nano 95B (NemoChonk)",
                        "runtime": "strata",
                        "qualification": "qualified",
                        "unit": "jarvisos-strata-nano.service",
                        "port": 18085,
                        "served_model": "nemochonk-nano-95b-a7b-siphon-5090",
                        "ctx_size": 65536,
                        "vision": False,
                        "thinking": "on",
                        "native_tools": True,
                    },
                    {
                        "id": "muse-glimmer-1.5-30b",
                        "label": "Muse Glimmer 1.5 30B (llama.cpp b13580)",
                        "runtime": "llama_cpp",
                        "qualification": "qualified",
                        "model_path": str(gguf),
                        "model_sha256": "a" * 64,
                        "binary_path": str(binary),
                        "pinned_build_id": "b13580",
                        "served_model": "muse-glimmer-1.5-30b",
                        "ctx_size": 65536,
                        "vision": False,
                        "thinking": "on",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(model_registry, "build_paths", lambda: SimpleNamespace(local_models_file=registry))
    monkeypatch.setattr(
        model_registry,
        "get_llama_cpp_runtime_owner",
        lambda: SimpleNamespace(active_model_id="qwen4-35b-a3b-stq"),
    )

    result = model_registry.list_models()
    assert str(tmp_path) not in str(result)
    by_id = {row["id"]: row for row in result["models"]}

    assert by_id["qwen4-35b-a3b-stq"]["engine"] == "Basalt v0.11.0"
    assert by_id["qwen4-35b-a3b-stq"]["ctx_size"] == 131072
    assert by_id["qwen4-35b-a3b-stq"]["vision"] is True
    assert by_id["qwen4-35b-a3b-stq"]["served_model"] == "Qwen4-35B-A3B-STQ-2.750bpw-12GB"

    assert by_id["nano-siphon"]["engine"] == "NemoChonk"
    assert by_id["nano-siphon"]["native_tools"] is True
    assert by_id["nano-siphon"]["vision"] is False
    assert by_id["nano-siphon"]["port"] == 18085

    assert by_id["muse-glimmer-1.5-30b"]["engine"] == "llama.cpp b13580"
    assert by_id["muse-glimmer-1.5-30b"]["model_file"] == "model-a.gguf"
    assert by_id["muse-glimmer-1.5-30b"]["pinned_build_id"] == "b13580"
    assert by_id["muse-glimmer-1.5-30b"]["ctx_size"] == 65536


def test_registry_rejects_path_in_engine_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = tmp_path / "local_models.json"
    registry.write_text(
        json.dumps(
            {
                "models": [
                    {
                        "id": "m",
                        "label": "M",
                        "engine": "/usr/bin/bad",
                        "runtime": "strata",
                        "qualification": "default",
                        "unit": "jarvisos-strata-m.service",
                        "port": 18084,
                        "served_model": "m",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(model_registry, "build_paths", lambda: SimpleNamespace(local_models_file=registry))
    with pytest.raises(HTTPException) as exc:
        model_registry.read_registry()
    assert exc.value.status_code == 503
