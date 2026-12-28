"""BLUECAD GeometrySpec transforms and child candidate derivation."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app.core.database import open_sqlite_connection
from app.modules.bluecad.candidate_build import build_geometry_candidate
from app.modules.bluecad.ledger import (
    brief_digest,
    get_candidate,
    park_candidate,
)
from app.modules.bluecad.models import BluecadCandidateRead
from app.modules.bluecad.sketch_render import load_sketch_metadata, render_sketch
from app.modules.bluecad.spec import canonical_json, canonicalize_geometry_spec
from app.modules.events.service import utc_now
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    CadSketchOutcome,
    CadSketchPartSummary,
    ChangeLine,
    CreateDraftAction,
    RenderSketchAction,
)

_LENGTH_PARAMS = frozenset(
    {
        "outer_d",
        "wall_t",
        "length",
        "bend_radius",
        "socket_len",
        "outer_d_main",
        "out_d",
        "out_wall_t",
        "spacing",
        "main_outer_d",
        "main_wall_t",
        "branch_outer_d",
        "branch_wall_t",
        "branch_gap",
        "end_gap",
        "cap_thickness",
        "branch_stub_length",
        "base_w",
        "base_l",
        "base_t",
        "eye_d",
        "pad_d",
        "height",
        "port_d",
        "size_x",
        "size_y",
        "size_z",
        "diameter",
    }
)
_INTEGER_PARAMS = frozenset({"n_out", "n_mounts", "branch_count"})
_ANGLE_PARAMS = frozenset({"angle"})


def _base_spec(workspace_id: str, candidate_id: str) -> dict:
    candidate = get_candidate(workspace_id, candidate_id)
    if candidate is None or candidate.status != "valid" or not candidate.spec_artifact_id:
        raise ValueError("A valid base candidate with a GeometrySpec artifact is required.")
    with open_sqlite_connection() as connection:
        artifact = connection.execute(
            "SELECT stored_path FROM artifacts WHERE id=? AND workspace_id=? AND status='registered'",
            (candidate.spec_artifact_id, workspace_id),
        ).fetchone()
    if artifact is None:
        raise ValueError("Base candidate GeometrySpec artifact is unavailable.")
    return canonicalize_geometry_spec(json.loads(Path(artifact["stored_path"]).read_text(encoding="utf-8")))


def _part(spec: dict, part_id: str) -> dict:
    result = next((part for part in spec["parts"] if part["part_id"] == part_id), None)
    if result is None:
        raise ValueError(f"Unknown part {part_id!r} in the base candidate.")
    return result


def _unit(value: float, unit: str) -> float:
    return value * {"mm": 1.0, "cm": 10.0, "m": 1000.0}.get(unit, 1.0)


def _outer_extent(params: dict) -> float:
    for key in ("outer_d", "outer_d_main", "main_outer_d", "base_w", "eye_d"):
        if key in params:
            return float(params[key])
    return max((float(value) for key, value in params.items() if key in {"base_l", "length", "height"}), default=0.0)


def _transform(spec: dict, request: ActionRequest) -> tuple[dict, list[ChangeLine]]:
    result = json.loads(canonical_json(spec))
    lines: list[ChangeLine] = []
    for action in request.actions:
        if action.op not in {"duplicate_part", "set_part_param", "move_part", "delete_part", "replace_part"}:
            raise ValueError("Process actions cannot execute on the BLUECAD surface.")
        part = _part(result, action.part)
        params = part["params"]
        if action.op == "duplicate_part":
            suffix = 2
            while any(item["part_id"] == f"{part['part_id']}_{suffix}" for item in result["parts"]):
                suffix += 1
            clone = json.loads(canonical_json(part))
            clone["part_id"] = f"{part['part_id']}_{suffix}"
            frame = clone.setdefault("frame", {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]})
            origin = frame.get("origin", [0.0, 0.0, 0.0])
            direction = frame.get("direction", [1.0, 0.0, 0.0])
            extent = _outer_extent(params)
            length = float(params.get("length", extent))
            gap = action.gap_mm if action.gap_mm is not None else extent * 0.5 if action.placement == "beside" else 0.0
            if action.placement == "above":
                offset = [0.0, 0.0, extent + gap]
            elif action.placement == "along":
                norm = math.sqrt(sum(float(x) ** 2 for x in direction)) or 1.0
                offset = [float(x) / norm * (length + gap) for x in direction]
            else:
                hx, hy = float(direction[0]), float(direction[1])
                norm = math.hypot(hx, hy)
                perp = [0.0, 1.0] if norm == 0 else [-hy / norm, hx / norm]
                offset = [perp[0] * (extent + gap), perp[1] * (extent + gap), 0.0]
            frame["origin"] = [float(origin[i]) + offset[i] for i in range(3)]
            result["parts"].append(clone)
            wall = params.get("wall_t")
            description = f"Ø{extent:g}×{length:g} mm" + (f", wall {float(wall):g} mm" if wall is not None else "")
            lines.append(ChangeLine(label=f"{clone['part_id']} — new {clone['kind']}", after=description))
        elif action.op == "set_part_param":
            if action.param not in params or not isinstance(params[action.param], (int, float)):
                raise ValueError(f"{part['kind']} supports parameters: {', '.join(sorted(params))}.")
            before = params[action.param]
            value = float(action.value)
            if action.param in _LENGTH_PARAMS:
                if action.unit not in {"mm", "cm", "m"}:
                    raise ValueError(f"Parameter {action.param!r} requires mm, cm, or m.")
                value = _unit(value, action.unit)
            elif action.param in _ANGLE_PARAMS:
                if action.unit != "deg":
                    raise ValueError(f"Parameter {action.param!r} requires deg.")
            elif action.param in _INTEGER_PARAMS:
                if action.unit != "unitless" or not value.is_integer():
                    raise ValueError(f"Parameter {action.param!r} requires a whole unitless value.")
                value = int(value)
            elif action.unit != "unitless":
                raise ValueError(f"Parameter {action.param!r} requires unitless.")
            params[action.param] = value
            unit = "deg" if action.param in _ANGLE_PARAMS else "mm" if action.param in _LENGTH_PARAMS else "unitless"
            lines.append(
                ChangeLine(
                    label=f"{part['part_id']} {action.param}", before=f"{before:g} {unit}", after=f"{value:g} {unit}"
                )
            )
        elif action.op == "move_part":
            frame = part.setdefault("frame", {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]})
            origin = frame.get("origin", [0.0, 0.0, 0.0])
            delta = [_unit(action.dx, action.unit), _unit(action.dy, action.unit), _unit(action.dz, action.unit)]
            frame["origin"] = [float(origin[i]) + delta[i] for i in range(3)]
            lines.append(ChangeLine(label=f"{part['part_id']} position", after=f"{frame['origin']} mm"))
        elif action.op == "delete_part":
            if len(result["parts"]) <= 1:
                raise ValueError("The last part cannot be deleted.")
            result["parts"] = [item for item in result["parts"] if item["part_id"] != action.part]
            result["connections"] = [
                item
                for item in result.get("connections", [])
                if not any(str(item.get(end, "")).startswith(action.part + ".") for end in ("from", "to"))
            ]
            lines.append(ChangeLine(label=f"{action.part} — delete {part['kind']}", before="present", after="deleted"))
        elif action.op == "replace_part":
            if part["kind"] != "draft_body":
                raise ValueError(f"replace_part only replaces draft_body placeholders, not {part['kind']!r}.")
            if action.kind == "draft_body":
                raise ValueError("replace_part must replace a draft_body with a typed CAD part kind.")
            old_label = part.get("label") or part["part_id"]
            part.pop("label", None)
            part["kind"] = action.kind
            part["params"] = dict(action.params)
            lines.append(
                ChangeLine(
                    label=f"{part['part_id']} — replace {old_label}",
                    before="draft_body",
                    after=action.kind,
                )
            )
    return canonicalize_geometry_spec(result), lines


def _normalize_frame_for_compare(frame: dict | None) -> dict:
    if frame is None:
        return {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]}
    return {
        "origin": [float(v) for v in frame.get("origin", [0.0, 0.0, 0.0])],
        "direction": [float(v) for v in frame.get("direction", [1.0, 0.0, 0.0])],
    }


def _normalize_params_for_compare(params: dict) -> dict:
    out: dict = {}
    for k, v in sorted(params.items()):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = float(v)
        else:
            out[k] = v
    return out


def _format_part_dimensions(kind: str, params: dict) -> str:
    if kind == "draft_body":
        shape = params.get("shape")
        if shape == "box":
            return f"box {float(params['size_x']):g}×{float(params['size_y']):g}×{float(params['size_z']):g} mm"
        if shape == "cylinder":
            return f"cylinder Ø{float(params['diameter']):g}×{float(params['length']):g} mm"
        if shape == "sphere":
            return f"sphere Ø{float(params['diameter']):g} mm"
    parts = [f"{k}={float(v):g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else f"{k}={v}" for k, v in sorted(params.items())]
    return ", ".join(parts)


def _verify_and_build_draft_spec(workspace_id: str, action: RenderSketchAction | CreateDraftAction) -> tuple[dict, dict[str, dict], list[CadSketchPartSummary]]:
    if len(action.parts) > 60:
        raise ValueError("A CAD sketch or draft may contain at most 60 parts.")
    spec_cache: dict[str, dict] = {}
    sources_map: dict[str, dict] = {}
    part_summaries: list[CadSketchPartSummary] = []
    raw_parts: list[dict] = []

    for part in action.parts:
        source_dict = part.source.model_dump(mode="json", exclude_none=True)
        if part.source.stored is not None:
            cid = part.source.stored.candidate_id
            pid = part.source.stored.part_id
            if cid not in spec_cache:
                spec_cache[cid] = _base_spec(workspace_id, cid)
            stored_spec = spec_cache[cid]
            stored_part = next((item for item in stored_spec["parts"] if item["part_id"] == pid), None)
            if stored_part is None:
                raise ValueError(f"Stored source part {pid!r} not found in candidate {cid!r}.")
            if stored_part["kind"] != part.kind:
                raise ValueError(f"Stored source kind mismatch for {part.part_id!r}: expected {stored_part['kind']!r}, got {part.kind!r}.")
            if _normalize_params_for_compare(stored_part["params"]) != _normalize_params_for_compare(part.params):
                raise ValueError(f"Stored source params mismatch for {part.part_id!r}.")
            if _normalize_frame_for_compare(stored_part.get("frame")) != _normalize_frame_for_compare(part.frame):
                raise ValueError(f"Stored source frame mismatch for {part.part_id!r}.")

        sources_map[part.part_id] = source_dict
        part_dict: dict = {
            "part_id": part.part_id,
            "kind": part.kind,
            "params": dict(part.params),
        }
        if part.label is not None:
            part_dict["label"] = part.label
        if part.frame is not None:
            part_dict["frame"] = dict(part.frame)
        raw_parts.append(part_dict)
        part_summaries.append(
            CadSketchPartSummary(
                part_id=part.part_id,
                kind=part.kind,
                label=part.label,
                dimensions=_format_part_dimensions(part.kind, part.params),
                source=source_dict,
            )
        )

    canonical = canonicalize_geometry_spec(
        {
            "spec_version": "bluecad_geometry_spec_v0_1",
            "name": action.name,
            "draft": {"note": action.draft_note},
            "parts": raw_parts,
            "connections": list(action.connections),
        }
    )
    return canonical, sources_map, part_summaries


def apply_bluecad_request(
    workspace_id: str, request: ActionRequest, origin: ActionOrigin, digest: str
) -> ActionOutcome:
    first = request.actions[0]
    if isinstance(first, RenderSketchAction):
        canonical, sources_map, part_summaries = _verify_and_build_draft_spec(workspace_id, first)
        rendered = render_sketch(
            workspace_id,
            canonical,
            mode=first.mode,
            view=first.view,
            sources=sources_map,
            draft_note=first.draft_note,
        )
        base_url = f"/workspaces/{workspace_id}/bluecad/sketches/{rendered.sketch_id}"
        now = utc_now()
        return ActionOutcome(
            action_id=str(uuid4()),
            workspace_id=workspace_id,
            surface="bluecad",
            state="applied",
            tier="immediate",
            summary=f"Rendered {first.mode.upper()} CAD sketch '{first.name}' ({len(part_summaries)} parts).",
            changes=[
                ChangeLine(
                    label=p.label or p.part_id,
                    after=f"{p.kind} ({p.dimensions})",
                )
                for p in part_summaries
            ],
            base_revision="new",
            candidate_id=None,
            origin=origin,
            request_digest=digest,
            request=request.model_dump(mode="json"),
            undo_available=False,
            sketch=CadSketchOutcome(
                sketch_id=rendered.sketch_id,
                mode=rendered.mode,
                view=rendered.view,
                preview_url=f"{base_url}/preview.svg",
                stl_url=f"{base_url}/model.stl" if rendered.stl_path is not None else None,
                promote_url=f"{base_url}/promote-draft",
                draft_note=first.draft_note,
                parts=part_summaries,
            ),
            created_at=now,
            updated_at=now,
        )

    if isinstance(first, CreateDraftAction):
        canonical, _, part_summaries = _verify_and_build_draft_spec(workspace_id, first)
        tier: Literal["immediate", "confirm"] = (
            "confirm" if (origin.kind == "relay" or first.confirm_required) else "immediate"
        )
        now = utc_now()
        outcome = ActionOutcome(
            action_id=str(uuid4()),
            workspace_id=workspace_id,
            surface="bluecad",
            state="proposed" if tier == "confirm" else "applied",
            tier=tier,
            summary=f"Create CAD draft '{first.name}' ({len(part_summaries)} parts).",
            changes=[
                ChangeLine(
                    label=p.label or p.part_id,
                    after=f"{p.kind} ({p.dimensions})",
                )
                for p in part_summaries
            ],
            base_revision="new",
            candidate_id=None,
            origin=origin,
            request_digest=digest,
            request=request.model_dump(mode="json"),
            undo_available=tier == "immediate",
            created_at=now,
            updated_at=now,
        )
        if tier == "immediate":
            outcome.child_candidate_id = _create_candidate(workspace_id, None, canonical, origin, digest)
        return outcome

    spec = _base_spec(workspace_id, request.base_revision)
    transformed, lines = _transform(spec, request)
    summaries = []
    for action in request.actions:
        if action.op == "duplicate_part":
            part_kind = _part(spec, action.part)["kind"]
            description = f"Duplicate {part_kind} {action.placement} itself (new {part_kind} part"
            if action.gap_mm is not None:
                description += f", {action.gap_mm:g} mm gap"
            summaries.append(description + ")")
        elif action.op == "set_part_param":
            part_kind = _part(spec, action.part)["kind"]
            summaries.append(f"Set {part_kind} {action.param} to {action.value:g} {action.unit}")
        elif action.op == "move_part":
            part_kind = _part(spec, action.part)["kind"]
            summaries.append(f"Move {part_kind} by ({action.dx:g}, {action.dy:g}, {action.dz:g}) {action.unit}")
        elif action.op == "delete_part":
            summaries.append(f"Delete {_part(spec, action.part)['kind']} part")
        elif action.op == "replace_part":
            summaries.append(f"Replace {action.part} with {action.kind}")
    tier = "confirm" if origin.kind == "relay" else "immediate"
    now = utc_now()
    outcome = ActionOutcome(
        action_id=str(uuid4()),
        workspace_id=workspace_id,
        surface="bluecad",
        state="proposed" if tier == "confirm" else "applied",
        tier=tier,
        summary="; ".join(summaries)[:400] or "BLUECAD action",
        changes=lines,
        base_revision=request.base_revision,
        candidate_id=request.base_revision,
        origin=origin,
        request_digest=digest,
        request=request.model_dump(mode="json"),
        undo_available=tier == "immediate",
        created_at=now,
        updated_at=now,
    )
    if tier == "immediate":
        outcome.child_candidate_id = _create_candidate(workspace_id, request.base_revision, transformed, origin, digest)
    return outcome


def execute_bluecad(workspace_id: str, request: ActionRequest, origin: ActionOrigin, digest: str) -> str:
    first = request.actions[0]
    if isinstance(first, CreateDraftAction):
        canonical, _, _ = _verify_and_build_draft_spec(workspace_id, first)
        return _create_candidate(workspace_id, None, canonical, origin, digest)
    spec = _base_spec(workspace_id, request.base_revision)
    transformed, _ = _transform(spec, request)
    return _create_candidate(workspace_id, request.base_revision, transformed, origin, digest)


def create_draft_from_sketch(workspace_id: str, sketch_id: str,
                             confirmation: object | None = None) -> BluecadCandidateRead:
    metadata = load_sketch_metadata(workspace_id, sketch_id)
    if metadata.get("paper_revision"):
        from app.modules.ai.paper_sketch import SketchHandoff, handoff

        if confirmation is None:
            raise ValueError("Paper sketch promotion requires a confirmed revision-bound handoff")
        request = SketchHandoff.model_validate(confirmation)
        if request.destination != "cad":
            raise ValueError("Sketch promotion requires a CAD destination")
        result = handoff(workspace_id, metadata["paper_thread_id"], request, sketch_id=sketch_id)
        candidate = get_candidate(workspace_id, result["candidate_id"])
        if candidate is None:
            raise ValueError("Confirmed candidate could not be loaded")
        return candidate
    spec = dict(metadata["spec"])
    if "draft" not in spec:
        spec["draft"] = {"note": str(metadata.get("draft_note") or "Draft from sketch")[:400]}
    canonical = canonicalize_geometry_spec(spec)
    origin = ActionOrigin(kind="local", thread_id="sketch-promote", interaction_id=sketch_id)
    child_id = _create_candidate(workspace_id, None, canonical, origin, f"sketch:{sketch_id}")
    candidate = get_candidate(workspace_id, child_id)
    if candidate is None:
        raise ValueError("Created draft candidate could not be loaded.")
    return candidate


def create_draft_from_confirmed_paper(workspace_id: str, sketch_id: str, payload: object) -> BluecadCandidateRead:
    """Use only the server-stored dimension map of the confirmed paper revision."""
    from app.modules.ai.paper_sketch import PaperSketchInput

    if not isinstance(payload, PaperSketchInput):
        raise ValueError("A stored paper interpretation is required")
    metadata = load_sketch_metadata(workspace_id, sketch_id)
    if not metadata.get("paper_revision") or not payload.parts:
        raise ValueError("A typed paper CAD sketch is required")
    canonical = paper_cad_spec(payload)
    origin = ActionOrigin(kind="local", thread_id=metadata["paper_thread_id"],
                          interaction_id=metadata["paper_revision"])
    request_digest = f"paper:{metadata['paper_revision']}"
    child_id = _create_candidate(workspace_id, None, canonical, origin, request_digest)
    with open_sqlite_connection() as conn:
        conn.execute("UPDATE bluecad_candidates SET notes=? WHERE id=? AND workspace_id=?",
                     (json.dumps({"actor": origin.kind, "request_digest": request_digest,
                                  "paper_revision": metadata["paper_revision"],
                                  "dimensions": [d.model_dump(mode="json") for d in payload.dimensions]}),
                      child_id, workspace_id))
        conn.commit()
    candidate = get_candidate(workspace_id, child_id)
    if candidate is None:
        raise ValueError("Created draft candidate could not be loaded")
    return candidate


def paper_cad_spec(payload: object) -> dict:
    """Compile CAD parameters solely from typed, resolved sketch dimensions."""
    from app.modules.ai.paper_sketch import PaperSketchInput

    if not isinstance(payload, PaperSketchInput) or not payload.parts:
        raise ValueError("A typed paper CAD interpretation is required")
    dimensions = {item.key: item for item in payload.dimensions}
    parts = []
    for part in payload.parts:
        overlap = set(part.fixed) & set(part.dimensions)
        if overlap:
            raise ValueError(f"CAD part {part.part_id} defines duplicate parameter(s): {', '.join(sorted(overlap))}")
        params: dict[str, object] = dict(part.fixed)
        for param, key in part.dimensions.items():
            dim = dimensions.get(key)
            if dim is None or "cad" not in dim.required_for or dim.value is None or dim.unit is None:
                raise ValueError(f"CAD parameter {part.part_id}.{param} needs a confirmed typed dimension")
            if param in _LENGTH_PARAMS:
                if dim.unit not in {"mm", "cm", "m"}:
                    raise ValueError(f"Unsupported length unit for {key}")
                params[param] = _unit(dim.value, dim.unit)
            elif param in _ANGLE_PARAMS:
                if dim.unit not in {"deg", "°"}:
                    raise ValueError(f"Unsupported angle unit for {key}")
                params[param] = dim.value
            elif param in _INTEGER_PARAMS:
                if dim.unit not in {"count", "1"} or not dim.value.is_integer():
                    raise ValueError(f"Unsupported count unit for {key}")
                params[param] = int(dim.value)
            else:
                raise ValueError(f"Unsupported paper CAD parameter {param}")
        parts.append({"part_id": part.part_id, "kind": part.kind, "params": params,
                      **({"label": part.label} if part.label else {})})
    canonical = canonicalize_geometry_spec({
        "spec_version": "bluecad_geometry_spec_v0_1", "name": payload.name,
        "draft": {"note": payload.draft_note}, "parts": parts,
        "connections": [item.model_dump(by_alias=True) for item in payload.cad_connections],
    })
    return canonical


def use_draft_as_starting_point(workspace_id: str, candidate_id: str) -> BluecadCandidateRead:
    spec = _base_spec(workspace_id, candidate_id)
    if "draft" not in spec:
        existing = get_candidate(workspace_id, candidate_id)
        if existing is None:
            raise ValueError("Candidate not found.")
        return existing
    spec.pop("draft", None)
    canonical = canonicalize_geometry_spec(spec)
    origin = ActionOrigin(kind="local", thread_id="starting-point", interaction_id=candidate_id)
    child_id = _create_candidate(workspace_id, candidate_id, canonical, origin, f"starting_point:{candidate_id}")
    candidate = get_candidate(workspace_id, child_id)
    if candidate is None:
        raise ValueError("Created candidate could not be loaded.")
    return candidate


def replace_part_in_candidate(
    workspace_id: str, candidate_id: str, part: str, kind: str, params: dict
) -> BluecadCandidateRead:
    from app.modules.workspace_actions.models import ReplacePartAction

    req = ActionRequest(
        surface="bluecad",
        base_revision=candidate_id,
        actions=[ReplacePartAction(op="replace_part", part=part, kind=kind, params=params)],
    )
    origin = ActionOrigin(kind="local", thread_id="ui-replace-part", interaction_id=f"{candidate_id}:{part}")
    outcome = apply_bluecad_request(workspace_id, req, origin, f"ui_replace:{candidate_id}:{part}")
    candidate = get_candidate(workspace_id, outcome.child_candidate_id or "")
    if candidate is None:
        raise ValueError("Replaced candidate could not be loaded.")
    return candidate


def _create_candidate(workspace_id: str, parent_id: str | None, spec: dict, origin: ActionOrigin, digest: str) -> str:
    db_parent_id = None if parent_id in (None, "new") else parent_id
    child_id, attempt_id = str(uuid4()), str(uuid4())
    now = utc_now()
    brief = (
        f"Agent-derived BLUECAD draft; action request {digest}."
        if db_parent_id is None
        else f"Agent-derived BLUECAD child of {db_parent_id}; action request {digest}."
    )
    route_class = "agent:relay" if origin.kind == "relay" else "agent:local"
    with open_sqlite_connection() as connection:
        connection.execute(
            """INSERT INTO bluecad_candidates
            (id,workspace_id,brief_text,brief_digest,status,origin,parent_candidate_id,loop_config_json,created_at,updated_at,notes)
            VALUES(?,?,?,?, 'generating','agent_action',?,'{}',?,?,?)""",
            (
                child_id,
                workspace_id,
                brief,
                brief_digest(brief),
                db_parent_id,
                now,
                now,
                f"actor={origin.kind}; request_digest={digest}",
            ),
        )
        connection.execute(
            """INSERT INTO bluecad_attempts
            (id,candidate_id,attempt_no,route_class,proposal_outcome,started_at,error_detail_json)
            VALUES(?,?,1,?,'not_applicable',?,?)""",
            (attempt_id, child_id, route_class, now, json.dumps({"action_request_digest": digest})),
        )
        connection.commit()
    try:
        passed = build_geometry_candidate(
            workspace_id,
            child_id,
            attempt_id,
            spec,
            producer_notes="Generated by governed workspace action.",
            failure_reason="agent_action_failed",
        )
        if not passed:
            raise ValueError("Derived GeometrySpec failed deterministic validation.")
        return child_id
    except Exception:
        park_candidate(child_id, "agent_action_failed", notes="agent_action_build_failed")
        raise
