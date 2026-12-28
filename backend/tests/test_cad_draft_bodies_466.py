"""Spec 466 — CAD-DRAFT-BODIES-1 offline backend tests."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes.broker_mcp import _TOOLS
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    HermesSupervisor,
    _cad_draft_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.bluecad.assembly import _frame_placement, assemble_parts
from app.modules.bluecad.builders import build_part
from app.modules.bluecad.cfd_pipe.domain import FluidDomainError, derive_fluid_domain
from app.modules.bluecad.ledger import get_candidate, list_candidates
from app.modules.bluecad.mesh_adapter import mesh_analysis_spec
from app.modules.bluecad.sketch_render import render_sketch
from app.modules.bluecad.spec import SpecValidationError, canonicalize_geometry_spec
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, SurfaceBrief, SurfaceRef
from app.modules.workspace_actions.service import apply, submit, undo

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schemas" / "bluecad_geometry_spec_v0_1.schema.json"


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    data_root = tmp_path / "data"
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    get_settings.cache_clear()
    initialize_database()
    ws_id = f"ws-{uuid4().hex[:8]}"
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO workspaces (id, name, slug, created_at, updated_at) VALUES (?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (ws_id, "Test Workspace", ws_id),
        )
        conn.commit()
    try:
        yield ws_id
    finally:
        get_settings.cache_clear()


def _create_valid_tube_candidate(ws_id: str) -> str:
    from app.modules.workspace_actions.bluecad_actions import _create_candidate

    spec = canonicalize_geometry_spec(
        {
            "spec_version": "bluecad_geometry_spec_v0_1",
            "name": "base_tube",
            "parts": [
                {
                    "part_id": "t1",
                    "kind": "tube_run",
                    "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 300.0},
                    "frame": {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]},
                }
            ],
            "connections": [],
        }
    )
    return _create_candidate(
        ws_id,
        None,
        spec,
        ActionOrigin(kind="local", thread_id="seed", interaction_id="seed-1"),
        "seed-digest",
    )


def test_draft_body_schema_and_runtime_validation() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert "draft" in schema["properties"]
    assert "draftMeta" in schema["$defs"]
    assert "draftBodyParams" in schema["$defs"]
    assert any(
        variant.get("properties", {}).get("kind", {}).get("const") == "draft_body"
        for variant in schema["$defs"]["part"]["oneOf"]
    )
    valid_spec = {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "draft_mix",
        "draft": {"note": "Preliminary layout"},
        "parts": [
            {
                "part_id": "box1",
                "kind": "draft_body",
                "label": "vasca",
                "params": {"shape": "box", "size_x": 400.0, "size_y": 200.0, "size_z": 150.0},
                "frame": {"origin": [0.0, 0.0, 0.0], "direction": [0.0, 0.0, 1.0]},
            },
            {
                "part_id": "cyl1",
                "kind": "draft_body",
                "label": "serbatoio",
                "params": {"shape": "cylinder", "diameter": 120.0, "length": 300.0},
            },
            {
                "part_id": "sph1",
                "kind": "draft_body",
                "label": "galleggiante",
                "params": {"shape": "sphere", "diameter": 90.0},
            },
        ],
        "connections": [],
    }
    canonical = canonicalize_geometry_spec(valid_spec)
    assert canonical["draft"]["note"] == "Preliminary layout"

    # Label on non-placeholder refused
    bad_label_on_tube = {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "parts": [
            {
                "part_id": "t1",
                "kind": "tube_run",
                "label": "nope",
                "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 100.0},
            }
        ],
    }
    with pytest.raises(SpecValidationError) as exc_info:
        canonicalize_geometry_spec(bad_label_on_tube)
    assert "label" in exc_info.value.detail["path"]

    # Bounds and unknown shape refused
    for bad_params in (
        {"shape": "cone", "diameter": 10.0},
        {"shape": "box", "size_x": 0.05, "size_y": 10.0, "size_z": 10.0},
        {"shape": "sphere", "diameter": 100001.0},
        {"shape": "sphere", "diameter": 50.0, "extra": 1.0},
    ):
        bad_spec = {
            "spec_version": "bluecad_geometry_spec_v0_1",
            "parts": [{"part_id": "b1", "kind": "draft_body", "label": "ok", "params": bad_params}],
        }
        with pytest.raises(SpecValidationError):
            canonicalize_geometry_spec(bad_spec)

    # Connections naming a placeholder refused
    bad_conn = {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "parts": [
            {"part_id": "b1", "kind": "draft_body", "label": "vasca", "params": {"shape": "sphere", "diameter": 50.0}},
            {"part_id": "t1", "kind": "tube_run", "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 100.0}},
        ],
        "connections": [{"from": "b1.port_a", "to": "t1.port_a"}],
    }
    with pytest.raises(SpecValidationError) as conn_exc:
        canonicalize_geometry_spec(bad_conn)
    assert "connections[0].from" in conn_exc.value.detail["path"]


def test_3d_frame_orientation_and_manifest_label() -> None:
    # 2D Z-rotation preserved when direction[2] == 0
    rot_2d, origin_2d = _frame_placement({"origin": [10.0, 20.0, 30.0], "direction": [0.0, 1.0, 0.0]})
    assert isinstance(rot_2d, float)
    assert math.isclose(rot_2d, math.pi / 2.0)
    assert origin_2d == (10.0, 20.0, 30.0)

    # 3D vertical orientation: direction = (0, 0, 1) -> local z = global y (0, 1, 0)
    part_dict = {
        "part_id": "b_vert",
        "kind": "draft_body",
        "label": "colonna",
        "params": {"shape": "box", "size_x": 100.0, "size_y": 40.0, "size_z": 20.0},
        "frame": {"origin": [10.0, 20.0, 30.0], "direction": [0.0, 0.0, 1.0]},
    }
    built = build_part(part_dict)
    assert built.manifest_entry()["label"] == "colonna"

    placed = assemble_parts({"spec_version": "bluecad_geometry_spec_v0_1", "parts": [part_dict]})["b_vert"]
    bmin, bmax = placed.bbox_mm
    # size_x=100 along Z -> [-50, 50] + 30 -> [-20, 80]
    assert math.isclose(bmin[2], -20.0, abs_tol=1e-6)
    assert math.isclose(bmax[2], 80.0, abs_tol=1e-6)
    # size_z=20 along global Y -> [-10, 10] + 20 -> [10, 30]
    assert math.isclose(bmin[1], 10.0, abs_tol=1e-6)
    assert math.isclose(bmax[1], 30.0, abs_tol=1e-6)


def test_render_sketch_2d_3d_routes_and_pruning(isolated_env: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws_id = isolated_env
    spec = {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "tank_sketch",
        "parts": [
            {"part_id": "b1", "kind": "draft_body", "label": "vasca", "params": {"shape": "box", "size_x": 200.0, "size_y": 100.0, "size_z": 80.0}},
            {"part_id": "s1", "kind": "draft_body", "label": "sonda", "params": {"shape": "sphere", "diameter": 40.0}, "frame": {"origin": [160.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]}},
        ],
    }

    r2d = render_sketch(ws_id, spec, mode="2d", view="top", draft_note="Vista dall'alto")
    assert r2d.svg_path.is_file()
    assert "<svg" in r2d.svg_path.read_text(encoding="utf-8")
    assert r2d.stl_path is None
    assert list_candidates(ws_id) == []

    r3d = render_sketch(ws_id, spec, mode="3d", draft_note="Vista 3D")
    assert r3d.svg_path.is_file()
    assert r3d.stl_path is not None and r3d.stl_path.stat().st_size > 80
    assert list_candidates(ws_id) == []

    client = TestClient(app)
    res_svg = client.get(f"/workspaces/{ws_id}/bluecad/sketches/{r2d.sketch_id}/preview.svg")
    assert res_svg.status_code == 200
    assert res_svg.headers["content-type"].startswith("image/svg+xml")
    assert res_svg.headers["content-security-policy"] == "sandbox"
    assert res_svg.headers["x-content-type-options"] == "nosniff"

    # 2D sketch has no STL -> 404
    assert client.get(f"/workspaces/{ws_id}/bluecad/sketches/{r2d.sketch_id}/model.stl").status_code == 404

    # 3D sketch serves STL
    res_stl = client.get(f"/workspaces/{ws_id}/bluecad/sketches/{r3d.sketch_id}/model.stl")
    assert res_stl.status_code == 200
    assert res_stl.headers["content-type"].startswith("model/stl")
    assert len(res_stl.content) > 80

    # Invalid sketch_id rejected
    assert client.get(f"/workspaces/{ws_id}/bluecad/sketches/not-a-uuid/preview.svg").status_code == 404

    # Promote sketch to Design -> CAD draft
    res_promote = client.post(f"/workspaces/{ws_id}/bluecad/sketches/{r3d.sketch_id}/promote-draft")
    assert res_promote.status_code == 201
    promoted = res_promote.json()
    assert promoted["status"] == "valid"
    assert promoted["parent_candidate_id"] is None


def test_stored_source_verification_and_dedup(isolated_env: str) -> None:
    ws_id = isolated_env
    cid = _create_valid_tube_candidate(ws_id)
    origin = ActionOrigin(kind="local", thread_id="t1", interaction_id="int-1")

    # Valid stored source + assumed placeholder
    req = ActionRequest.model_validate(
        {
            "surface": "bluecad",
            "base_revision": "new",
            "actions": [
                {
                    "op": "render_sketch",
                    "name": "combo",
                    "draft_note": "Tubo esistente + vasca ipotizzata",
                    "mode": "2d",
                    "parts": [
                        {
                            "part_id": "t1",
                            "kind": "tube_run",
                            "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 300.0},
                            "frame": {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]},
                            "source": {"stored": {"candidate_id": cid, "part_id": "t1"}},
                        },
                        {
                            "part_id": "b1",
                            "kind": "draft_body",
                            "label": "vasca",
                            "params": {"shape": "box", "size_x": 200.0, "size_y": 150.0, "size_z": 100.0},
                            "source": {"assumed": "stima iniziale"},
                        },
                    ],
                }
            ],
        }
    )
    out1 = submit(ws_id, req, origin)
    assert out1.state == "applied"
    assert out1.tier == "immediate"
    assert out1.undo_available is False
    assert out1.sketch is not None
    assert out1.sketch.mode == "2d"

    # Dedup in same interaction
    out2 = submit(ws_id, req, origin)
    assert out2.action_id == out1.action_id

    # Mismatched stored source params refused
    bad_req = ActionRequest.model_validate(
        {
            "surface": "bluecad",
            "base_revision": "new",
            "actions": [
                {
                    "op": "render_sketch",
                    "name": "bad",
                    "draft_note": "mismatch",
                    "mode": "2d",
                    "parts": [
                        {
                            "part_id": "t1",
                            "kind": "tube_run",
                            "params": {"outer_d": 99.0, "wall_t": 4.0, "length": 300.0},
                            "source": {"stored": {"candidate_id": cid, "part_id": "t1"}},
                        }
                    ],
                }
            ],
        }
    )
    bad_out = submit(ws_id, bad_req, ActionOrigin(kind="local", thread_id="t1", interaction_id="int-2"))
    assert bad_out.state == "refused"


def test_create_draft_undo_replace_starting_point_and_refusals(isolated_env: str) -> None:
    ws_id = isolated_env
    # 1. Off-route create_draft is proposed until Apply
    req_prop = ActionRequest.model_validate(
        {
            "surface": "bluecad",
            "base_revision": "new",
            "actions": [
                {
                    "op": "create_draft",
                    "name": "my_draft",
                    "draft_note": "Bozza su richiesta",
                    "mode": "3d",
                    "confirm_required": True,
                    "parts": [
                        {
                            "part_id": "b1",
                            "kind": "draft_body",
                            "label": "vasca_principale",
                            "params": {"shape": "box", "size_x": 300.0, "size_y": 200.0, "size_z": 100.0},
                            "frame": {"origin": [10.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]},
                            "source": {"assumed": "dimensione stimata"},
                        }
                    ],
                }
            ],
        }
    )
    proposed = submit(ws_id, req_prop, ActionOrigin(kind="local", thread_id="t1", interaction_id="int-p"))
    assert proposed.state == "proposed"
    assert proposed.child_candidate_id is None

    applied = apply(ws_id, proposed.action_id)
    assert applied.state == "applied"
    draft_id = applied.child_candidate_id
    assert draft_id is not None
    draft_cand = get_candidate(ws_id, draft_id)
    assert draft_cand is not None and draft_cand.status == "valid"

    # 2. All 4 safety refusals on draft with draft_body
    from app.modules.workspace_actions.bluecad_actions import _base_spec

    draft_spec = _base_spec(ws_id, draft_id)
    with pytest.raises(FluidDomainError) as cfd_exc:
        derive_fluid_domain(draft_spec)
    assert "vasca_principale" in str(cfd_exc.value)

    # mesh_analysis_spec refuses draft_body via manifest
    with open_sqlite_connection() as conn:
        rows = conn.execute(
            "SELECT artifact_type, stored_path FROM artifacts WHERE workspace_id = ? AND source_ref LIKE ?",
            (ws_id, f"bluecad_candidate:{draft_id}:%"),
        ).fetchall()
    by_type = {r["artifact_type"]: r["stored_path"] for r in rows}
    manifest_file = Path(by_type["bluecad_manifest"])
    step_file = Path(by_type["bluecad_step"])
    with pytest.raises(ValueError, match="vasca_principale"):
        mesh_analysis_spec(
            {
                "geometry": {"step_path": str(step_file), "manifest_path": str(manifest_file)},
                "mesh": {"target_size": 10.0},
                "bcs": [],
                "loads": [],
            },
            Path(by_type["bluecad_spec"]).parent / "mesh_out",
        )

    client = TestClient(app)
    prom_res = client.post(f"/workspaces/{ws_id}/bluecad/candidates/{draft_id}/promote")
    assert prom_res.status_code == 409
    assert "vasca_principale" in prom_res.text

    # open-in-slicer refuses BEFORE _check_gates()
    stl_row = None
    with open_sqlite_connection() as conn:
        stl_row = conn.execute(
            "SELECT id FROM artifacts WHERE workspace_id = ? AND artifact_type = 'bluecad_3mf' AND source_ref LIKE ?",
            (ws_id, f"bluecad_candidate:{draft_id}:%"),
        ).fetchone()
    if stl_row is None:
        with open_sqlite_connection() as conn:
            stl_row = conn.execute(
                "SELECT id FROM artifacts WHERE workspace_id = ? AND artifact_type = 'bluecad_stl' AND source_ref LIKE ?",
                (ws_id, f"bluecad_candidate:{draft_id}:%"),
            ).fetchone()
    assert stl_row is not None
    slicer_res = client.post(f"/workspaces/{ws_id}/bluecad/artifacts/{stl_row['id']}/open-in-slicer")
    assert slicer_res.status_code == 409
    assert slicer_res.json()["detail"]["code"] == "DRAFT_REFUSED"

    # 3. set_part_param on draft_body preserves draft
    edit_out = submit(
        ws_id,
        ActionRequest.model_validate(
            {
                "surface": "bluecad",
                "base_revision": draft_id,
                "actions": [{"op": "set_part_param", "part": "b1", "param": "size_x", "value": 35.0, "unit": "cm"}],
            }
        ),
        ActionOrigin(kind="local", thread_id="t1", interaction_id="int-edit"),
    )
    assert edit_out.state == "applied"
    edited_spec = _base_spec(ws_id, edit_out.child_candidate_id)
    assert edited_spec["draft"]["note"] == "Bozza su richiesta"
    assert edited_spec["parts"][0]["params"]["size_x"] == 350.0

    # 4. replace_part replaces the only draft_body keeping part_id and frame, and preserves draft
    rep_out = submit(
        ws_id,
        ActionRequest.model_validate(
            {
                "surface": "bluecad",
                "base_revision": edit_out.child_candidate_id,
                "actions": [
                    {
                        "op": "replace_part",
                        "part": "b1",
                        "kind": "tube_run",
                        "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 300.0},
                    }
                ],
            }
        ),
        ActionOrigin(kind="local", thread_id="t1", interaction_id="int-rep"),
    )
    assert rep_out.state == "applied"
    rep_spec = _base_spec(ws_id, rep_out.child_candidate_id)
    assert rep_spec["parts"][0]["part_id"] == "b1"
    assert rep_spec["parts"][0]["kind"] == "tube_run"
    assert rep_spec["parts"][0]["frame"]["origin"] == [10.0, 0.0, 0.0]
    assert "draft" in rep_spec

    # 5. Use as starting point removes draft (idempotent on repeat)
    sp1 = client.post(f"/workspaces/{ws_id}/bluecad/candidates/{rep_out.child_candidate_id}/use-as-starting-point")
    assert sp1.status_code == 200
    sp1_id = sp1.json()["id"]
    assert "draft" not in _base_spec(ws_id, sp1_id)

    sp2 = client.post(f"/workspaces/{ws_id}/bluecad/candidates/{sp1_id}/use-as-starting-point")
    assert sp2.status_code == 200
    assert sp2.json()["id"] == sp1_id

    # 6. Undo archives the draft candidate
    undone = undo(ws_id, applied.action_id)
    assert undone.state == "undone"
    assert get_candidate(ws_id, draft_id).status == "archived"


def test_hermes_tools_and_grants_wired(isolated_env: str) -> None:
    ws_id = isolated_env
    tool_names = {t["name"] for t in _TOOLS}
    assert "jarvis_cad_draft_read" in tool_names
    assert "jarvis_cad_draft" in tool_names
    assert "mcp__jarvis__jarvis_cad_draft_read" in HERMES_TOOL_ALLOWLIST
    assert "mcp__jarvis__jarvis_cad_draft" in HERMES_TOOL_ALLOWLIST
    assert "mcp__jarvis__jarvis_cad_draft_read" in ADMITTED_TOOLS
    assert "mcp__jarvis__jarvis_cad_draft" in ADMITTED_TOOLS
    assert _TOOL_CAPABILITIES["jarvis_cad_draft_read"] == "jarvis.bluecad_draft"
    assert _TOOL_CAPABILITIES["jarvis_cad_draft"] == "jarvis.bluecad_draft"
    assert "jarvis_cad_draft_read" in TOOL_AREAS["cad_fem"]["tools"]
    assert "jarvis_cad_draft" in TOOL_AREAS["cad_fem"]["tools"]

    supervisor = HermesSupervisor(sys.executable)
    brief = SurfaceBrief(
        surface="none",
        route_id="home",
        workspace_id=ws_id,
        summary="Home",
        text="",
        digest="sha256:" + "0" * 64,
    )
    block = _install_surface_grants(supervisor, ws_id, "thread-1", SurfaceRef(route_id="home"), brief, compact=True)
    assert "jarvis_cad_draft_read" in block
    assert "jarvis_cad_draft" in block
    draft_grants = [g for g in supervisor.live_grants.values() if g.capability_id == "jarvis.bluecad_draft"]
    assert len(draft_grants) == 1

    # Dispatch jarvis_cad_draft_read and jarvis_cad_draft on surface='none'
    cid = _create_valid_tube_candidate(ws_id)
    read_call = SimpleNamespace(
        capability_id="jarvis.bluecad_draft",
        grant_id=draft_grants[0].grant_id,
        arguments={"grant_id": draft_grants[0].grant_id},
        session_ref=None,
    )
    read_res, read_err = _cad_draft_tool(read_call, ws_id, None, "int-h1", draft_grants[0].constraints,
                                          tool_name="jarvis_cad_draft_read")
    assert read_err is None
    assert read_res is not None
    assert any(c["candidate_id"] == cid for c in read_res["candidates"])

    sketch_call = SimpleNamespace(
        capability_id="jarvis.bluecad_draft",
        grant_id=draft_grants[0].grant_id,
        session_ref=None,
        arguments={
            "grant_id": draft_grants[0].grant_id,
            "base_revision": "new",
            "op": "render_sketch",
            "name": "hermes_sketch",
            "draft_note": "Schizzo da chat",
            "mode": "3d",
            "parts": [
                {
                    "part_id": "t1",
                    "kind": "tube_run",
                    "params": {"outer_d": 50.0, "wall_t": 4.0, "length": 300.0},
                    "frame": {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]},
                    "source": {"stored": {"candidate_id": cid, "part_id": "t1"}},
                }
            ],
        },
    )
    sketch_res, sketch_err = _cad_draft_tool(sketch_call, ws_id, None, "int-h2", draft_grants[0].constraints,
                                          tool_name="jarvis_cad_draft")
    assert sketch_err is None
    assert sketch_res is not None
    assert sketch_res["state"] == "applied"
    assert sketch_res["sketch"]["stl_url"] is not None
