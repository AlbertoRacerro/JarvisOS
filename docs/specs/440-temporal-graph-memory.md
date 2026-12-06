# 440 — TEMPORAL-GRAPH-MEMORY-1

Status: ready
Depends on: 435, 437

## Goal

Add an opt-in, deterministic temporal graph memory retrieval layer (`JARVIS_TEMPORAL_GRAPH_MEMORY=1`, default `0`) over
the existing workspace lineage graph (`flowsheet`) and freshness state, so local `query_context` calls can augment
`FastEmbedEmbedder` + `FastEmbedReranker` hits with 1-hop typed provenance/dependency neighbors ranked by temporal
freshness and recency. Default remains OFF until paired benchmarks on `long_chain_cases_v1.json` prove it beats the
Spec 435 real-embedder + reranker baseline.

## Why

Maintainer directive `L20261205154007-9976` §3b ("Temporal graph memory layer — evaluated on long-chain memory cases
against the repaired baseline, kept only if it beats the real embedder + reranker") and §8 ("then the graph evaluation
and more test-time compute measured on them"). Multi-step engineering questions often query one entity (e.g., a
parameter, model spec, or simulation run) while the deciding constraint lives on a linked upstream requirement, decision,
or downstream artifact, and stale/superseded records must be ranked below fresh ones.

## Code facts checked at `ea9f33a2`

- `backend/app/modules/flowsheet/service.py::build_flowsheet_graph_from_connection` materializes the workspace lineage
  graph (`FlowsheetGraphRead`: `nodes: list[FlowsheetNodeRead]`, `edges: list[FlowsheetEdgeRead]`) across model specs,
  versions, simulation runs, runner jobs, artifacts, assumptions, parameters, decisions, requirements, AI jobs,
  BLUECAD candidates/attempts, and evidence.
- `backend/app/modules/flowsheet/models.py::FlowsheetNodeRead` exposes `ref`, `kind`, `id`, `label`, `status`,
  `origin`, `created_at`, and `metadata`; `FlowsheetEdgeRead` exposes `upstream_ref`, `downstream_ref`, `relation`,
  and `edge_class`.
- `backend/app/modules/flowsheet/freshness.py::get_resolved_node_stale_states_from_connection` returns the resolved
  `FreshnessState` (`"fresh"` | `"stale"`) for every node in the workspace graph.
- `backend/app/modules/ai/retrieval_query.py::query_context` executes `SQLiteIndexStore.build_bundle`, validates
  authoritative records, and returns the local evidence payload (`evidence`, `bundle`, `freshness`, `embedder_identity`,
  `reranker_identity`).
- `backend/app/core/database.py::open_sqlite_connection` provides the managed SQLite connection context manager.

## Scope

In scope:
1. **Temporal graph memory module (`backend/app/modules/ai/temporal_graph_memory.py`).**
   - `temporal_graph_memory_enabled(override: bool | None = None) -> bool`: reads `override` if not `None`, else
     `JARVIS_TEMPORAL_GRAPH_MEMORY` env var (`1`/`true`/`on`/`yes`, default `False`).
   - `expand_evidence_with_temporal_graph(connection, workspace_id, evidence, *, max_neighbors=4, stale_penalty=0.5) -> dict[str, Any]`:
     - Builds the workspace lineage graph via `build_flowsheet_graph_from_connection` and resolves node freshness via
       `get_resolved_node_stale_states_from_connection`.
     - Maps each returned `evidence` item's `source_ref` (`record_type`, `record_id`) to matching `FlowsheetNodeRead`
       `ref`s (`f"{kind}:{record_id}"` or matching `id`).
     - Collects 1-hop upstream (`upstream_ref -> downstream_ref`) and downstream neighbors not already in the seed set.
     - Computes a deterministic `temporal_score` per neighbor: base `1.0` if `freshness_state == "fresh"` else
       `stale_penalty` (`0.5`), multiplied by a bounded recency factor in `(0.5, 1.0]` derived from `created_at`
       (newest neighbor gets highest tie-break; missing timestamp gets `0.75`).
     - Sorts deterministically by `(-temporal_score, created_at desc, ref asc)` and caps at `max_neighbors`.
     - Returns `{"enabled": True, "seed_matches": int, "stale_seed_refs": list[str], "related_nodes": list[dict]}` where
       each related node has `{ref, kind, id, label, status, relation, direction, edge_class, freshness_state, created_at, temporal_score}`.
2. **Opt-in wiring in `backend/app/modules/ai/retrieval_query.py::query_context`.**
   - Add optional `temporal_graph: bool | None = None` keyword parameter.
   - When `is_local` is `True`, `workspace_id` is non-empty, and `temporal_graph_memory_enabled(temporal_graph)` is
     `True`, open a SQLite connection via `app.core.database.open_sqlite_connection()`, compute
     `expand_evidence_with_temporal_graph`, and attach `"temporal_graph": summary` to the returned dict (never on cloud
     routes; zero overhead when disabled).
3. **Offline tests (`backend/tests/test_temporal_graph_memory_440.py`).**
   - Env toggle parsing (`unset` -> `False`, `"1"`/`"true"`/`"on"` -> `True`, `"0"`/`"false"` -> `False`).
   - 1-hop upstream and downstream expansion from a seeded workspace lineage graph, preferring fresh/newer neighbors
     over stale/older neighbors (`temporal_score` ordering).
   - Stale seed detection (`stale_seed_refs` reports stale evidence nodes).
   - `query_context` leaves output unchanged when disabled (`"temporal_graph"` absent), attaches `"temporal_graph"` on
     local queries when enabled, and never attaches it when `is_local=False`.

Out of scope:
- Enabling `JARVIS_TEMPORAL_GRAPH_MEMORY` by default (decided only after paired `long_chain_cases_v1.json` evaluation
  against the Spec 435 baseline).
- Multi-hop graph walks (`max_hops > 1`), external graph databases, or SQLite schema migrations.

## Acceptance criteria

- `JARVIS_TEMPORAL_GRAPH_MEMORY` unset or `0` preserves exact `query_context` behavior with zero extra DB queries.
- With `JARVIS_TEMPORAL_GRAPH_MEMORY=1` (or `temporal_graph=True`) on a local workspace query, `query_context` attaches
  deterministic 1-hop lineage neighbors ranked by freshness and recency, plus stale-seed flags.
- Cloud/non-local queries never expose `temporal_graph`.
- `backend/tests/test_temporal_graph_memory_440.py` passes offline alongside existing retrieval tests.
