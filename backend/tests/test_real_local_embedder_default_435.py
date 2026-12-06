"""Offline unit tests for Spec 435: Real local FastEmbed embedder discovery and diagnostics."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.modules.ai import retrieval_index
from app.modules.ai.context_builder import canonical_digest
from app.modules.ai.jarvis_context_models import SourceRef
from app.modules.ai.retrieval_contracts import IndexDocument
from app.modules.ai.retrieval_index import (
    HashingEmbedder,
    SQLiteIndexStore,
    default_embedder,
    default_reranker,
    resolve_fastembed_cache_dir,
)
from app.modules.ai.retrieval_query import query_context


def _seed_hf_model(cache_dir: Path, model_name: str) -> None:
    hf_dir = cache_dir / f"models--{model_name.replace('/', '--')}"
    hf_dir.mkdir(parents=True, exist_ok=True)
    (hf_dir / "model.onnx").write_bytes(b"offline-fixture")


def test_resolve_fastembed_cache_dir_explicit_env_no_fallthrough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = "BAAI/bge-small-en-v1.5"
    data_root = tmp_path / "data"
    home_dir = tmp_path / "home"
    _seed_hf_model(data_root / "models" / "fastembed", model)
    _seed_hf_model(home_dir / ".cache" / "fastembed", model)

    explicit_empty = tmp_path / "explicit_empty"
    explicit_empty.mkdir()
    monkeypatch.setenv("JARVISOS_FASTEMBED_CACHE_DIR", str(explicit_empty))
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) is None

    explicit_full = tmp_path / "explicit_full"
    _seed_hf_model(explicit_full, model)
    monkeypatch.setenv("JARVISOS_FASTEMBED_CACHE_DIR", str(explicit_full))
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) == explicit_full


def test_resolve_fastembed_cache_dir_precedence_and_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JARVISOS_FASTEMBED_CACHE_DIR", raising=False)
    model = "BAAI/bge-small-en-v1.5"
    data_root = tmp_path / "data"
    home_dir = tmp_path / "home"

    # Empty everywhere -> None
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) is None

    # Populate HF hub cache -> discovered when data_root and ~/.cache/fastembed are empty
    hf_hub = home_dir / ".cache" / "huggingface" / "hub"
    _seed_hf_model(hf_hub, model)
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) == hf_hub

    # Populate ~/.cache/fastembed -> preferred over ~/.cache/huggingface/hub
    user_fastembed = home_dir / ".cache" / "fastembed"
    _seed_hf_model(user_fastembed, model)
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) == user_fastembed

    # Populate data_root/models/fastembed -> preferred over user caches
    data_fastembed = data_root / "models" / "fastembed"
    _seed_hf_model(data_fastembed, model)
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) == data_fastembed

    # Empty JARVISOS_FASTEMBED_CACHE_DIR="" does not block discovery
    monkeypatch.setenv("JARVISOS_FASTEMBED_CACHE_DIR", "")
    assert resolve_fastembed_cache_dir(model, data_root=data_root, home_dir=home_dir) == data_fastembed


def test_default_embedder_and_reranker_auto_discovery_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_root = tmp_path / "empty_data_root"
    data_root.mkdir()
    home_dir = tmp_path / "home"
    user_cache = home_dir / ".cache" / "fastembed"
    _seed_hf_model(user_cache, "BAAI/bge-small-en-v1.5")
    _seed_hf_model(user_cache, "Xenova/ms-marco-MiniLM-L-6-v2")

    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.delenv("JARVISOS_FASTEMBED_CACHE_DIR", raising=False)
    monkeypatch.setenv("JARVISOS_RETRIEVAL_EMBEDDER", "auto")
    monkeypatch.setenv("JARVISOS_RETRIEVAL_RERANKER", "auto")
    get_settings.cache_clear()

    monkeypatch.setitem(sys.modules, "fastembed", types.ModuleType("fastembed"))

    calls: list[tuple[str, Path | str | None, bool]] = []

    class FakeFastEmbedEmbedder:
        def __init__(
            self,
            model_name: str = "BAAI/bge-small-en-v1.5",
            *,
            cache_dir: Path | str | None = None,
            local_files_only: bool = True,
        ) -> None:
            calls.append(("embedder", cache_dir, local_files_only))
            self.identity = f"fastembed:{model_name}"
            self.cache_dir = Path(cache_dir) if cache_dir is not None else None
            self.local_files_only = local_files_only

    class FakeFastEmbedReranker:
        def __init__(
            self,
            model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2",
            *,
            cache_dir: Path | str | None = None,
            local_files_only: bool = True,
        ) -> None:
            calls.append(("reranker", cache_dir, local_files_only))
            self.identity = f"fastembed-reranker:{model_name}"
            self.cache_dir = Path(cache_dir) if cache_dir is not None else None
            self.local_files_only = local_files_only

    monkeypatch.setattr(retrieval_index, "FastEmbedEmbedder", FakeFastEmbedEmbedder)
    monkeypatch.setattr(retrieval_index, "FastEmbedReranker", FakeFastEmbedReranker)

    embedder = default_embedder()
    reranker = default_reranker()
    assert isinstance(embedder, FakeFastEmbedEmbedder)
    assert isinstance(reranker, FakeFastEmbedReranker)
    assert calls == [
        ("embedder", user_cache, True),
        ("reranker", user_cache, True),
    ]

    # When explicit cache dir has no models, falls back without using user_cache
    empty_explicit = tmp_path / "missing_models"
    empty_explicit.mkdir()
    monkeypatch.setenv("JARVISOS_FASTEMBED_CACHE_DIR", str(empty_explicit))
    assert isinstance(default_embedder(), HashingEmbedder)
    assert default_reranker() is None

    # Explicit hashing override stays HashingEmbedder even when cache is present
    monkeypatch.delenv("JARVISOS_FASTEMBED_CACHE_DIR", raising=False)
    monkeypatch.setenv("JARVISOS_RETRIEVAL_EMBEDDER", "hashing")
    assert isinstance(default_embedder(), HashingEmbedder)


def test_query_context_reports_identities_only_on_local_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()

    text = "Local pump boundary specification"
    doc = IndexDocument(
        source_ref=SourceRef(
            authority_owner="decision_fixture",
            object_type="record",
            object_id="dec-1",
            workspace_id="w1",
            revision="1",
            content_digest=canonical_digest(text),
        ),
        text=text,
    )

    class _StubReranker:
        identity = "fastembed-reranker:Xenova/ms-marco-MiniLM-L-6-v2"

        def score(self, query: str, passages: list[str]) -> list[float]:
            return [1.0 for _ in passages]

    store_with_reranker = SQLiteIndexStore(
        embedder=HashingEmbedder(),
        reranker=_StubReranker(),
        documents=lambda: [doc],
        resolver=lambda ref: doc if ref.object_id == "dec-1" else None,
    )
    store_with_reranker.rebuild()

    local_res = query_context("pump", workspace_id="w1", store=store_with_reranker, is_local=True)
    assert local_res["embedder_identity"] == "hashing-v1:128"
    assert local_res["reranker_identity"] == "fastembed-reranker:Xenova/ms-marco-MiniLM-L-6-v2"

    non_local_res = query_context("pump", workspace_id="w1", store=store_with_reranker, is_local=False)
    assert "embedder_identity" not in non_local_res
    assert "reranker_identity" not in non_local_res

    store_no_reranker = SQLiteIndexStore(
        embedder=HashingEmbedder(),
        reranker=None,
        documents=lambda: [doc],
        resolver=lambda ref: doc if ref.object_id == "dec-1" else None,
    )
    store_no_reranker.rebuild()
    # Explicitly clear reranker in case default_reranker() returned one
    store_no_reranker.reranker = None

    local_no_reranker = query_context("pump", workspace_id="w1", store=store_no_reranker)
    assert local_no_reranker["embedder_identity"] == "hashing-v1:128"
    assert local_no_reranker["reranker_identity"] is None
