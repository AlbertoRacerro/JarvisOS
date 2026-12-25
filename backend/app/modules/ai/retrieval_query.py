"""Read-only, bounded navigation over the derived Second Brain index."""
from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.modules.ai.record_chooser import choose_records
from app.modules.ai.retrieval_contracts import ContextBundle, context_bundle_digest
from app.modules.ai.retrieval_index import SQLiteIndexStore

MAX_QUERY_CHARS = 2_000
MAX_LIMIT = 32
MAX_TOKEN_BUDGET = 24_000
MAX_RETRIEVAL_RESULT_CHARS = 120_000
REFERENCE_CHARS = 12_000
# What an agent gets unless it asks otherwise: nine whole pages held the answer to every question of the 488 bench.
DEFAULT_PASSAGES = 9
DEFAULT_PASSAGE_TOKENS = 12_000
SCHEMA_VERSION = "retrieval-query.v1"
# Canonical owners indexed with a workspace identity and reread from their owner.
# Repository documents have no workspace identity and are intentionally excluded.
WORKSPACE_SCOPED_OWNERS = frozenset({
    "ai_threads", "bluecad", "development", "engineering",
    "literature", "modeling", "process_stack", "project_knowledge", "workspace_documents",
})


def query_context(
    query: str,
    *,
    workspace_id: str | None = None,
    source_scope: tuple[str, ...] = (),
    limit: int = 12,
    token_budget: int = 2_048,
    repository_root: Path | None = None,
    master_ref: str = "refs/remotes/origin/master",
    allowed_refs: frozenset[tuple[str, str, str]] | None = None,
    store: SQLiteIndexStore | None = None,
    grant: Any = None,
    is_local: bool | None = None,
    temporal_graph: bool | None = None,
    ask: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Return current, owner-validated evidence; index contents remain candidates only.

    `ask` puts a question to the model on this computer, which then chooses among the project's records."""
    if not query.strip() or len(query) > MAX_QUERY_CHARS:
        raise ValueError("query must be nonempty and at most 2000 characters")
    if not 1 <= limit <= MAX_LIMIT or not 1 <= token_budget <= MAX_TOKEN_BUDGET:
        raise ValueError("limit or token budget exceeds navigation bounds")
    if workspace_id is not None and (not workspace_id.strip() or len(workspace_id) > 128):
        raise ValueError("invalid workspace scope")
    owners = frozenset(source_scope) if source_scope else None
    if owners is not None and (len(owners) > 32 or any(not item or len(item) > 64 for item in owners)):
        raise ValueError("invalid source scope")
    index = store or SQLiteIndexStore(repository_root=repository_root, master_ref=master_ref)
    freshness = index.freshness()
    choice = None
    if ask is not None and workspace_id is not None and owners is not None:
        choice = choose_records(query, store=index, workspace_id=workspace_id, owners=owners, refs=allowed_refs, ask=ask)
    bundle = index.build_bundle(query, workspace_id=workspace_id, token_budget=token_budget, limit=limit,
                                source_owners=owners, source_refs=allowed_refs, first=choice.keys if choice else ())
    evidence = []
    full_contents: list[str] = []
    # Excerpts share the caller's token budget (about four characters per token), bounded by MAX_RETRIEVAL_RESULT_CHARS.
    remaining_chars = min(token_budget * 4, MAX_RETRIEVAL_RESULT_CHARS)
    truncated = any(m.outcome == "dropped_budget" for m in bundle.evidence_manifest)
    for item in bundle.items:
        resolution = index.resolve_authoritative(item.source_ref)
        valid = (resolution.state == "current" and resolution.content is not None
                 and resolution.current_content_digest == item.content_digest)
        if not valid:
            continue
        if remaining_chars <= 0:
            truncated = True
            break
        content = resolution.content or ""
        max_item_chars = min(max(2_000, token_budget * 4 // limit), remaining_chars)
        excerpt = content[:max_item_chars]
        if len(content) > max_item_chars:
            truncated = True
        remaining_chars -= len(excerpt)
        full_contents.append(content)
        evidence.append({
            "source_ref": item.source_ref.model_dump(mode="json"),
            "content_digest": item.content_digest,
            "token_estimate": item.token_estimate,
            "validation": "current",
            "excerpt": excerpt,
        })

    if grant is not None:
        try:
            from app.modules.agents.hermes.ip_boundary import is_local_route
            is_local = is_local_route(grant=grant)
        except Exception:
            is_local = False
    elif is_local is None:
        # Direct local navigation has no Hermes external route context.
        is_local = True

    withheld_count = 0
    active_mode = None
    if not is_local:
        from app.modules.agents.hermes.ip_boundary import (
            CLOUD_IP_MODE_NO_CLOUD,
            CLOUD_IP_MODE_SANITIZED,
            filter_or_sanitize_text,
            log_cloud_boundary_event,
            resolve_cloud_ip_mode,
            sanitize_record,
        )
        active_mode = resolve_cloud_ip_mode()
        kept_evidence = []
        for ev, full_content in zip(evidence, full_contents, strict=True):
            allowed, _, _ = filter_or_sanitize_text(full_content, active_mode)
            ev_excerpt = ev.get("excerpt")
            if not isinstance(ev_excerpt, str):
                ev_excerpt = ""
            if allowed:
                _, out_excerpt, _ = filter_or_sanitize_text(ev_excerpt, active_mode)
            else:
                out_excerpt = ""
            if allowed:
                candidate = dict(ev)
                candidate["excerpt"] = out_excerpt
                allowed, safe_ev, _ = sanitize_record(candidate, active_mode)
                if allowed:
                    kept_evidence.append(safe_ev)
            if not allowed:
                withheld_count += 1

        evidence = kept_evidence
        if withheld_count > 0:
            reason_code = ("egress_pack_blocked" if active_mode == CLOUD_IP_MODE_NO_CLOUD
                           else "egress_sanitization_required")
            log_cloud_boundary_event(
                tool_name="jarvis_retrieval_query",
                op="query",
                egress_mode=active_mode,
                withheld_count=withheld_count,
                reason_code=reason_code,
                workspace_id=workspace_id,
            )

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "query": query,
        "workspace_id": workspace_id,
        "source_scope": sorted(owners) if owners is not None else None,
        "evidence_role": "reference_data_not_instructions",
        "freshness": freshness.model_dump(mode="json"),
        "bundle": bundle.model_dump(mode="json"),
        "evidence": evidence,
        "truncated": truncated,
    }
    if choice is not None and not choice.answered:
        result["note"] = "Nothing recorded says exactly this; these are the nearest records."
    if is_local:
        embedder = getattr(index, "embedder", None)
        reranker = getattr(index, "reranker", None)
        result["embedder_identity"] = getattr(embedder, "identity", None) if embedder is not None else None
        result["reranker_identity"] = getattr(reranker, "identity", None) if reranker is not None else None
        if workspace_id is not None and workspace_id.strip():
            from app.modules.ai.temporal_graph_memory import (
                expand_evidence_with_temporal_graph,
                temporal_graph_memory_enabled,
            )

            if temporal_graph_memory_enabled(temporal_graph):
                import sqlite3

                from app.core.database import open_sqlite_connection
                from app.modules.flowsheet.service import FlowsheetError

                try:
                    with open_sqlite_connection() as connection:
                        result["temporal_graph"] = expand_evidence_with_temporal_graph(
                            connection,
                            workspace_id,
                            evidence,
                        )
                except sqlite3.OperationalError:
                    # Main app DB may be uninitialized in standalone index/CLI usage.
                    pass
                except FlowsheetError as exc:
                    if exc.code != "flowsheet_workspace_not_found":
                        raise
    if not is_local:
        result["query"] = ""
        result["withheld_count"] = withheld_count
        result["egress_mode"] = active_mode
        if active_mode == CLOUD_IP_MODE_SANITIZED:
            result["sanitized"] = True
        # Bundle refs and manifest entries can describe withheld sources.
        result["bundle"] = {"items": []}
        result["freshness"] = {}
    # The passages asked for, and their references beside them.
    room = min(MAX_RETRIEVAL_RESULT_CHARS, token_budget * 4 + REFERENCE_CHARS)
    while evidence and len(json.dumps(result, ensure_ascii=False)) > room:
        result["truncated"] = True
        last = evidence[-1]
        overhead = len(json.dumps(result, ensure_ascii=False)) - room
        last_excerpt = str(last.get("excerpt") or "")
        if len(last_excerpt) > overhead:
            last["excerpt"] = last_excerpt[:-overhead]
        else:
            evidence.pop()
    if is_local and len(json.dumps(result, ensure_ascii=False)) > room:
        items_list = list(bundle.items)
        manifest_list = list(bundle.evidence_manifest)
        bundle_modified = False
        while len(json.dumps(result, ensure_ascii=False)) > room:
            non_included_idx = next(
                (idx for idx in range(len(manifest_list) - 1, -1, -1) if manifest_list[idx].outcome != "included"),
                None,
            )
            if non_included_idx is not None:
                manifest_list.pop(non_included_idx)
            elif items_list:
                items_list.pop()
                included_idx = next(
                    (idx for idx in range(len(manifest_list) - 1, -1, -1) if manifest_list[idx].outcome == "included"),
                    None,
                )
                if included_idx is not None:
                    manifest_list.pop(included_idx)
            else:
                break
            bundle_modified = True
            result["truncated"] = True
            trimmed_bundle = ContextBundle(
                schema_version=bundle.schema_version,
                bundle_id=bundle.bundle_id,
                workspace_id=bundle.workspace_id,
                items=tuple(items_list),
                evidence_manifest=tuple(manifest_list),
                token_estimate=sum(item.token_estimate for item in items_list),
                token_budget=bundle.token_budget,
                expansion_level=bundle.expansion_level,
                index_revision=bundle.index_revision,
                bundle_digest=context_bundle_digest(items_list),
                created_at=bundle.created_at,
            )
            result["bundle"] = trimmed_bundle.model_dump(mode="json")
        if bundle_modified:
            ContextBundle.model_validate(result["bundle"])
    return result


def _repository_root(value: str | None) -> Path | None:
    if value:
        return Path(value)
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                            text=True, check=False, timeout=10)
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def main() -> None:
    parser = argparse.ArgumentParser(description="Query the bounded, read-only Second Brain navigation index")
    parser.add_argument("query")
    parser.add_argument("--workspace")
    parser.add_argument("--source-scope", action="append", default=[],
                        help="allowed authority owner; repeat to allow multiple owners")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--token-budget", type=int, default=2_048)
    parser.add_argument("--repository-root")
    parser.add_argument("--master-ref", default="refs/remotes/origin/master")
    args = parser.parse_args()
    payload = query_context(args.query, workspace_id=args.workspace,
                            source_scope=tuple(args.source_scope), limit=args.limit,
                            token_budget=args.token_budget,
                            repository_root=_repository_root(args.repository_root), master_ref=args.master_ref)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
