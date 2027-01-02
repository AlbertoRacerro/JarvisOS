"""Hermes broker tools ``jarvis_queue_read`` and ``jarvis_queue_act`` for the supervisor queue."""

from __future__ import annotations

import importlib.util
import os
from collections import Counter
from pathlib import Path
from typing import Any

from app.modules.agents.hermes.ip_boundary import is_local_route, is_real_local_route, is_synthetic_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

_SCRIPT = Path(__file__).resolve().parents[5] / "scripts" / "commitments.py"


def _load_commitments() -> Any:
    spec = importlib.util.spec_from_file_location("commitments", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _control_dir() -> Path | None:
    raw = os.environ.get("JARVIS_CONTROL_DIR", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _outside(grant: CapabilityGrantRef | None) -> bool:
    return grant is not None and not is_local_route(grant=grant)


def _synthetic(grant: CapabilityGrantRef | None) -> bool:
    return is_synthetic_route(grant=grant) or (grant is not None and not is_real_local_route(grant=grant))


def dispatch_queue_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read the live supervisor execution queue with optional offset/limit continuation."""
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if _outside(grant):
        return None, "capability_denied"
    args = call.arguments if isinstance(call.arguments, dict) else {}
    raw_lane = args.get("lane")
    lane = raw_lane.strip() if isinstance(raw_lane, str) and raw_lane.strip() else None
    raw_query = args.get("query")
    query = raw_query.strip().lower() if isinstance(raw_query, str) and raw_query.strip() else ""
    include_paused = bool(args.get("include_paused", False))
    offset_raw = args.get("offset", 0)
    if isinstance(offset_raw, bool) or not isinstance(offset_raw, int) or offset_raw < 0:
        return None, "invalid_arguments"
    offset = offset_raw
    limit_raw = args.get("limit")
    if limit_raw is None:
        limit: int | None = None
    elif isinstance(limit_raw, bool) or not isinstance(limit_raw, int) or limit_raw < 1:
        return None, "invalid_arguments"
    else:
        limit = limit_raw

    control = _control_dir()
    if control is None:
        return {
            "available": False,
            "reason_code": "control_dir_unconfigured",
            "reason": "JARVIS_CONTROL_DIR is not configured; refusing to fall back to the default control directory.",
        }, error

    cm = _load_commitments()
    state, _ = cm.load_state(control)
    reqs = state["requirements"]
    by_lane_active: Counter[str] = Counter()
    paused_total = done_total = unverified_total = rule_total = 0
    for req in reqs.values():
        if req["kind"] == "rule":
            if req["status"] != "superseded":
                rule_total += 1
            continue
        if req["status"] == "done":
            done_total += 1
        elif req["status"] == "unverified":
            unverified_total += 1
        elif req["status"] == "open":
            if req.get("queue_state") == "paused":
                paused_total += 1
            else:
                by_lane_active[str(req.get("lane") or cm.DEFAULT_LANE)] += 1

    items, _ = cm.list_queue(control, lane=lane, include_paused=include_paused, limit=None)
    if query:
        items = [
            it for it in items
            if query in it["text"].lower()
            or query in it["id"].lower()
            or any(query in sp.lower() for sp in (it.get("specs") or []))
        ]
    total_matching = len(items)
    sliced = items[offset:] if limit is None else items[offset:offset + limit]
    next_offset = offset + len(sliced)
    has_more = next_offset < total_matching
    compact = [
        {
            "id": it["id"],
            "lane": it.get("lane"),
            "position": it.get("position"),
            "queue_state": it.get("queue_state", "active"),
            "queue_state_reason": it.get("queue_state_reason") or None,
            "specs": it.get("specs") or [],
            "text": it["text"],
        }
        for it in sliced
    ]
    return {
        "counts": {
            "active_open": sum(by_lane_active.values()),
            "paused": paused_total,
            "unverified": unverified_total,
            "done": done_total,
            "rules": rule_total,
            "by_lane": dict(sorted(by_lane_active.items())),
        },
        "total_matching": total_matching,
        "offset": offset,
        "has_more": has_more,
        "next_offset": next_offset if has_more else None,
        "truncated": has_more,
        "items": compact,
    }, error


def dispatch_queue_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Record verified human directives or reorder/pause immediately with Undo; propose add/close/supersede for confirmation."""
    if grant is None or grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if _outside(grant) or _synthetic(grant):
        return None, "capability_denied"
    args = call.arguments
    if not isinstance(args, dict):
        return None, "invalid_arguments"
    raw_actions = args.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        return None, "invalid_arguments"

    scoped: dict[str, Any] = {
        "surface": "queue",
        "base_revision": "current",
        "actions": raw_actions,
    }
    if "rationale" in args and args["rationale"] is not None:
        scoped["rationale"] = args["rationale"]
    try:
        request = ActionRequest.model_validate(scoped)
    except ValueError:
        return None, "invalid_arguments"

    ref = call.session_ref
    raw_route = grant.constraints.get("route_class")
    route_class = raw_route.strip() if isinstance(raw_route, str) and raw_route.strip() else None
    raw_role = grant.constraints.get("role_id")
    role_id = raw_role.strip() if isinstance(raw_role, str) and raw_role.strip() else None
    if role_id is None and ref is not None:
        profile_id = getattr(ref, "profile_id", None)
        role_id = profile_id.strip() if isinstance(profile_id, str) and profile_id.strip() else None
    outcome = wa_service.submit(
        workspace_id,
        request,
        ActionOrigin(
            kind="local",
            thread_id=ref.jarvis_thread_id if ref else "unknown",
            interaction_id=interaction_id,
            model="local-agent",
            ai_job_id=ai_job_id,
            route_class=route_class,
            role_id=role_id,
        ),
    )
    return {
        "action_id": outcome.action_id,
        "state": outcome.state,
        "tier": outcome.tier,
        "applied": outcome.state == "applied",
        "summary": outcome.summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
        "changes": [item.model_dump(mode="json") for item in outcome.changes],
        "undo_available": outcome.undo_available,
        "receipt": outcome.receipt,
    }, error
