"""Deterministic 1-hop temporal graph memory expansion over workspace flowsheet lineage.

Enabled by default; opt-out via ``JARVIS_TEMPORAL_GRAPH_MEMORY=0``.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.modules.flowsheet.freshness import get_resolved_node_stale_states_from_connection
from app.modules.flowsheet.models import FlowsheetEdgeRead, FlowsheetNodeRead
from app.modules.flowsheet.service import build_flowsheet_graph_from_connection

_TRUTHY_VALUES = frozenset({"1", "true", "on", "yes"})
_FALSY_VALUES = frozenset({"0", "false", "off", "no"})
_MISSING_RECENCY_FACTOR = 0.75
_MIN_RECENCY_FACTOR = 0.55
_MAX_RECENCY_FACTOR = 1.0


def temporal_graph_memory_enabled(override: bool | None = None) -> bool:
    """Return whether temporal graph memory expansion is enabled.

    Enabled by default, opt-out via ``JARVIS_TEMPORAL_GRAPH_MEMORY=0`` (or
    ``false``, ``off``, ``no``). Unset, empty, truthy, or unrecognized values
    default to ``True``.
    """
    if override is not None:
        return bool(override)
    raw = os.environ.get("JARVIS_TEMPORAL_GRAPH_MEMORY", "").strip().lower()
    if raw in _FALSY_VALUES:
        return False
    if not raw or raw in _TRUTHY_VALUES:
        return True
    return True


def _extract_source_ref_fields(item: Any) -> tuple[str | None, str | None]:
    if not isinstance(item, dict):
        source_ref = getattr(item, "source_ref", None)
    else:
        source_ref = item.get("source_ref")
    if source_ref is None:
        return None, None
    if isinstance(source_ref, dict):
        record_type = source_ref.get("record_type") or source_ref.get("object_type")
        record_id = source_ref.get("record_id") or source_ref.get("object_id")
    else:
        record_type = getattr(source_ref, "record_type", None) or getattr(source_ref, "object_type", None)
        record_id = getattr(source_ref, "record_id", None) or getattr(source_ref, "object_id", None)
    norm_type = str(record_type).strip() if record_type is not None and str(record_type).strip() else None
    norm_id = str(record_id).strip() if record_id is not None and str(record_id).strip() else None
    return norm_type, norm_id


def _resolve_seed_refs(
    evidence: list[dict[str, Any]],
    nodes: list[FlowsheetNodeRead],
) -> list[str]:
    nodes_by_ref = {node.ref: node for node in nodes}
    nodes_by_id: dict[str, list[FlowsheetNodeRead]] = {}
    for node in nodes:
        nodes_by_id.setdefault(node.id, []).append(node)

    seen: set[str] = set()
    seed_refs: list[str] = []

    def _add(ref: str) -> None:
        if ref not in seen:
            seen.add(ref)
            seed_refs.append(ref)

    for item in evidence:
        record_type, record_id = _extract_source_ref_fields(item)
        if record_id is None:
            continue
        if record_type is not None:
            candidate_ref = f"{record_type}:{record_id}"
            if candidate_ref in nodes_by_ref:
                _add(candidate_ref)
                continue
        if record_id in nodes_by_ref:
            _add(record_id)
            continue
        for node in nodes_by_id.get(record_id, ()):
            _add(node.ref)
    return seed_refs


def _parse_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    normalized = value.strip()
    if not normalized:
        return None
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _compute_recency_factors(
    neighbor_nodes: list[FlowsheetNodeRead],
) -> dict[str, float]:
    parsed: dict[str, float] = {}
    for node in neighbor_nodes:
        ts = _parse_timestamp(node.created_at)
        if ts is not None:
            parsed[node.ref] = ts

    if not parsed:
        return {node.ref: _MISSING_RECENCY_FACTOR for node in neighbor_nodes}

    min_ts = min(parsed.values())
    max_ts = max(parsed.values())
    span = max_ts - min_ts

    factors: dict[str, float] = {}
    for node in neighbor_nodes:
        ts = parsed.get(node.ref)
        if ts is None:
            factors[node.ref] = _MISSING_RECENCY_FACTOR
        elif span <= 0.0:
            factors[node.ref] = _MAX_RECENCY_FACTOR
        else:
            norm = (ts - min_ts) / span
            factors[node.ref] = _MIN_RECENCY_FACTOR + (_MAX_RECENCY_FACTOR - _MIN_RECENCY_FACTOR) * norm
    return factors


def expand_evidence_with_temporal_graph(
    connection: sqlite3.Connection,
    workspace_id: str,
    evidence: list[dict[str, Any]],
    *,
    max_neighbors: int = 4,
    stale_penalty: float = 0.5,
) -> dict[str, Any]:
    """Expand retrieval evidence with 1-hop flowsheet neighbors ranked by freshness and recency."""
    graph = build_flowsheet_graph_from_connection(connection, workspace_id)
    nodes_by_ref = {node.ref: node for node in graph.nodes}
    stale_states = get_resolved_node_stale_states_from_connection(
        connection,
        workspace_id,
        list(nodes_by_ref.keys()),
    )

    seed_refs = _resolve_seed_refs(evidence, graph.nodes)
    seed_ref_set = set(seed_refs)
    stale_seed_refs = sorted(ref for ref in seed_refs if stale_states.get(ref, False))

    neighbor_edges: dict[str, tuple[str, FlowsheetEdgeRead]] = {}
    for edge in graph.edges:
        if edge.upstream_ref in seed_ref_set and edge.downstream_ref not in seed_ref_set:
            if edge.downstream_ref in nodes_by_ref:
                neighbor_edges.setdefault(edge.downstream_ref, ("downstream", edge))
        elif edge.downstream_ref in seed_ref_set and edge.upstream_ref not in seed_ref_set:
            if edge.upstream_ref in nodes_by_ref:
                neighbor_edges.setdefault(edge.upstream_ref, ("upstream", edge))

    neighbor_nodes = [nodes_by_ref[ref] for ref in neighbor_edges]
    recency_factors = _compute_recency_factors(neighbor_nodes)

    related_nodes: list[dict[str, Any]] = []
    for ref, (direction, edge) in neighbor_edges.items():
        node = nodes_by_ref[ref]
        is_stale = stale_states.get(ref, False)
        freshness_state = "stale" if is_stale else "fresh"
        base_score = stale_penalty if is_stale else 1.0
        temporal_score = round(base_score * recency_factors[ref], 6)
        related_nodes.append({
            "ref": node.ref,
            "kind": node.kind,
            "id": node.id,
            "label": node.label,
            "status": node.status,
            "relation": edge.relation,
            "direction": direction,
            "edge_class": edge.edge_class,
            "freshness_state": freshness_state,
            "created_at": node.created_at,
            "temporal_score": temporal_score,
        })

    # Sort deterministically by (-temporal_score, created_at desc, ref asc).
    related_nodes.sort(key=lambda item: item["ref"])
    related_nodes.sort(key=lambda item: item["created_at"] or "", reverse=True)
    related_nodes.sort(key=lambda item: -item["temporal_score"])

    cap = max(0, max_neighbors)
    return {
        "enabled": True,
        "seed_matches": len(seed_refs),
        "stale_seed_refs": stale_seed_refs,
        "related_nodes": related_nodes[:cap],
    }
