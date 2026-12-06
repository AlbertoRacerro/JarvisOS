# 435 — Real local FastEmbed embedder discovery and diagnostics

Status: ready
Depends on: —

## Goal

Ensure Jarvis's local Second Brain retrieval index uses the real local open-source FastEmbed embedder (`BAAI/bge-small-en-v1.5`) and reranker (`Xenova/ms-marco-MiniLM-L-6-v2`) whenever cached locally—including in isolated proof/eval temporary data roots—and expose the active embedder/reranker identity in local retrieval diagnostics so silent fallback to `HashingEmbedder` is immediately visible.

## Code facts checked at `1b7d4697`

- `backend/app/modules/ai/retrieval_index.py::FastEmbedEmbedder` and `backend/app/modules/ai/retrieval_index.py::FastEmbedReranker` already implement offline (`local_files_only=True`) CPU-only embedding (`BAAI/bge-small-en-v1.5`, 384-dim) and cross-encoder reranking (`Xenova/ms-marco-MiniLM-L-6-v2`) via `fastembed 0.9.1` and `onnxruntime 1.32.0`.
- `backend/app/modules/ai/retrieval_index.py::default_embedder` and `backend/app/modules/ai/retrieval_index.py::default_reranker` only check `JARVISOS_FASTEMBED_CACHE_DIR` or `build_paths().data_root / "models" / "fastembed"`, silently falling back to `backend/app/modules/ai/retrieval_index.py::HashingEmbedder` when a temporary data root or user cache lacks models under `data_root/models/fastembed`.
- `backend/app/modules/ai/retrieval_index.py::SQLiteIndexStore.search_hybrid` already gives `FastEmbedEmbedder` full vector weight (`1.0`) while down-weighting `HashingEmbedder` to `0.05`.
- `backend/app/modules/ai/retrieval_query.py::query_context` does not currently report `embedder_identity` or `reranker_identity` on local responses.

## Scope

1. **Deterministic local cache discovery (`resolve_fastembed_cache_dir`).** Add a pure helper in `retrieval_index.py` used by both `default_embedder()` and `default_reranker()` in `auto` mode. Check in order:
   - explicit `JARVISOS_FASTEMBED_CACHE_DIR` env var (if set, use it exclusively without falling through);
   - `build_paths().data_root / "models" / "fastembed"` (if the requested model is cached there);
   - read-only standard user cache locations (`Path.home() / ".cache" / "fastembed"`, `Path.home() / ".cache" / "huggingface" / "hub"`) when the requested model is already cached there.
   Keep `local_files_only=True` strict (zero silent network downloads). Keep `HashingEmbedder` as the offline test/unprovisioned fallback when no local cache holds the model or `JARVISOS_RETRIEVAL_EMBEDDER=hashing` is set.
2. **Surface active embedder and reranker identity.** Include `embedder_identity` (`index.embedder.identity`) and `reranker_identity` (`index.reranker.identity if index.reranker is not None else None`) in local `query_context(...)` results (never exposed on non-local/external responses where freshness/bundle are withheld).
3. **Offline unit tests.** Add focused tests in `backend/tests/test_real_local_embedder_default_435.py` proving:
   - `resolve_fastembed_cache_dir` respects explicit `JARVISOS_FASTEMBED_CACHE_DIR` without fallthrough, prefers `data_root/models/fastembed`, and discovers standard user cache dirs when `data_root` is an empty temp dir;
   - `default_embedder()` and `default_reranker()` return `FastEmbedEmbedder`/`FastEmbedReranker` when a cached model directory is found, and fall back to `HashingEmbedder`/`None` when absent;
   - `query_context(...)` includes `embedder_identity` and `reranker_identity` on local calls and omits them on non-local calls.

## Boundaries

- Zero silent network downloads; tests stay 100% offline.
- No schema migration, no new dependency, no modification of the maintainer's live data root, no change to egress or workspace-isolation rules.
- Temporal graph memory evaluation (`9976` §3b) is a separate later spec measured on long-chain memory cases.

## Acceptance

- Focused offline tests pass with zero network calls and no regression in `test_retrieval_embedder_reranker_365.py` or `test_retrieval_query*.py`.
- Lint (`ruff`), `gen_modules.py`, `check_spec_status.py`, `check_architecture_enforcement.py`, and exact-head CI pass. Low/Medium risk: coordinator diff review before merge.
