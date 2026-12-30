"""Spec 508: filled bodies in the Design feature history."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes.supervisor import HermesSupervisor, _cad_draft_tool, _workspace_action_tool
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.bluecad.cfd_pipe.domain import FluidDomainError, derive_fluid_domain
from app.modules.bluecad.feature_history import (
    FeatureHistoryError,
    compile_feature_sequence,
    synthesize_feature_sequence_from_spec,
)
from app.modules.bluecad.ledger import get_candidate
from app.modules.bluecad.mesh_adapter import mesh_analysis_spec
from app.modules.bluecad.spec import SpecValidationError, canonical_json, canonicalize_geometry_spec
from app.modules.workspace_actions.bluecad_actions import _base_spec
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, SurfaceRef
from app.modules.workspace_actions.service import _submit, apply, submit, surface_brief
from tests.test_216_component_reduced_models import _project


def _hollow_sequence() -> dict:
    return {
        "parameters": [{"name": "outer_d_mm", "value": 50.0}, {"name": "wall_t_mm", "value": 2.0}],
        "features": [
            {"feature_id": "tube", "kind": "tube_run", "params": {
                "outer_d_mm": {"$param": "outer_d_mm"}, "wall_t_mm": {"$param": "wall_t_mm"}, "length_mm": 1000},
             "frame": {"origin": [1, 2, 3], "direction": [1, 0, 1]}},
            {"feature_id": "curve", "kind": "bend", "params": {
                "outer_d_mm": 50, "wall_t_mm": 2, "bend_radius_mm": 60, "angle_deg": 90},
             "connect_to": {"from_port": "port_a", "to_feature_id": "tube", "to_port": "port_b"}},
            {"feature_id": "off", "kind": "tube_run", "enabled": False, "params": {}},
            {"feature_id": "header", "kind": "manifold", "params": {
                "outer_d_mm": 100, "wall_t_mm": 3, "length_mm": 1000, "branch_count": 2, "branch_outer_d_mm": 20}},
            {"feature_id": "loop", "kind": "serpentine", "params": {
                "outer_d_mm": 50, "wall_t_mm": 2, "segment_length_mm": 1000, "segment_count": 3,
                "bend_radius_mm": 60}},
        ],
    }


def test_sequence_without_filled_body_keeps_the_master_spec_and_digest() -> None:
    # Criterion 6: both literals were recorded by running the unmodified code at f005ccb2.
    _, spec, digest = compile_feature_sequence(_hollow_sequence())
    assert "sha256:" + hashlib.sha256(canonical_json(spec).encode()).hexdigest() == (
        "sha256:b9c7aa6e7bfccb80a4c983df807336193fe681e9e2d2a96b4977bdfd6f9f9892")
    assert digest == "sha256:3ac74f3304f3865edbbdca9d6e1a6eaca79a6524624d8597b97d9941cea15dd7"


SHAPES = {
    "box": {"size_x": 100, "size_y": 80, "size_z": 60},
    "cylinder": {"diameter": 10, "length": 300},
    "sphere": {"diameter": 40},
}


def _body(feature_id: str = "body_1", shape: str = "cylinder", *, label: str = "Body 1",
          origin=(0, 0, 0), direction=(1, 0, 0), created_by: str | None = "user", **dims) -> dict:
    feature = {"feature_id": feature_id, "kind": "filled_body",
               "params": {"label": label, "shape": shape, **SHAPES.get(shape, {}), **dims},
               "frame": {"origin": list(origin), "direction": list(direction)}}
    return {**feature, "created_by": created_by} if created_by else feature


def _sequence(*features: dict, **extra) -> dict:
    return {"features": list(features), **extra}


def _chat_spec(*parts: dict, **extra) -> dict:
    return {"spec_version": "bluecad_geometry_spec_v0_1", "name": "chat", "parts": list(parts), **extra}


def _chat_part(feature: dict) -> dict:
    params = dict(feature["params"])
    label = {"label": params.pop("label")} if "label" in params else {}
    return {"part_id": feature["feature_id"], "kind": "draft_body", "params": params, "frame": feature["frame"], **label}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_each_shape_compiles_to_the_same_draft_body_part(shape: str) -> None:
    feature = _body(shape=shape, label="column", origin=(5, -6, 7), direction=(1, 0, 1))
    _, spec, _ = compile_feature_sequence(_sequence(feature))
    (part,) = spec["parts"]
    assert part == _chat_part(feature)
    assert spec["connections"] == [] and "draft" not in spec


def test_two_bodies_param_references_and_draft_note() -> None:
    second = _body("body_2", "box", label="Body 2", created_by=None, size_x={"$param": "side"})
    sequence = _sequence(_body(), second, parameters=[{"name": "side", "value": 20.0}], draft_note="Chat sketch")
    canonical, spec, digest = compile_feature_sequence(sequence)
    assert [part["part_id"] for part in spec["parts"]] == ["body_1", "body_2"]
    assert spec["parts"][1]["params"]["size_x"] == 20.0
    assert spec["draft"] == {"note": "Chat sketch"} and canonical["draft_note"] == "Chat sketch"
    assert canonical["features"][0]["created_by"] == "user"
    assert "created_by" not in canonical["features"][1]
    assert compile_feature_sequence(canonical) == (canonical, spec, digest)
    plain = compile_feature_sequence(_sequence(_body(created_by=None)))[0]
    assert "draft_note" not in plain and "created_by" not in plain["features"][0]
    with pytest.raises(FeatureHistoryError, match="requires mm"):
        compile_feature_sequence(_sequence(second, parameters=[{"name": "side", "value": 20.0, "unit": "deg"}]))


def test_created_by_is_refused_on_hollow_kinds() -> None:
    sequence = _hollow_sequence()
    sequence["features"][0]["created_by"] = "user"
    with pytest.raises(FeatureHistoryError, match="only allowed on filled_body"):
        compile_feature_sequence(sequence)


def _without_label() -> dict:
    feature = _body()
    del feature["params"]["label"]
    return feature


@pytest.mark.parametrize("feature", [
    _body(diameter=0.05),
    _body(length=100001),
    _body(shape="cone", diameter=10),
    _without_label(),
    _body(label="x" * 61),
    _body(direction=(0, 0, 0)),
    _body(extra=1),
], ids=["too-small", "too-large", "shape", "no-label", "long-label", "zero-direction", "extra-key"])
def test_refusals_are_the_chat_path_refusals(feature: dict) -> None:
    with pytest.raises(SpecValidationError) as chat:
        canonicalize_geometry_spec(_chat_spec(_chat_part(feature)))
    with pytest.raises(FeatureHistoryError) as error:
        compile_feature_sequence(_sequence(feature))
    assert error.value.code == "feature_geometry_invalid"
    assert error.value.message == str(chat.value)


def test_a_filled_body_cannot_be_connected() -> None:
    tube = {"feature_id": "tube", "kind": "tube_run", "params": {"outer_d_mm": 50, "wall_t_mm": 2, "length_mm": 100}}
    body = {**_body(), "connect_to": {"from_port": "port_a", "to_feature_id": "tube", "to_port": "port_b"}}
    tube_part = {"part_id": "tube", "kind": "tube_run", "params": {"outer_d": 50.0, "wall_t": 2.0, "length": 100.0}}
    with pytest.raises(SpecValidationError) as chat:
        canonicalize_geometry_spec(_chat_spec(tube_part, _chat_part(body),
                                              connections=[{"from": "tube.port_b", "to": "body_1.port_a"}]))
    with pytest.raises(FeatureHistoryError) as error:
        compile_feature_sequence(_sequence(tube, body))
    assert error.value.message == str(chat.value)


def test_synthesis_of_filled_bodies_recompiles_to_the_same_spec() -> None:
    parts = [_chat_part(_body("vessel", "box", label="vessel", direction=(0, 0, 1))),
             {"part_id": "probe", "kind": "draft_body", "label": "probe",
              "params": {"shape": "sphere", "diameter": 40.0}}]
    spec = canonicalize_geometry_spec(_chat_spec(*parts, draft={"note": "Chat sketch"}, connections=[]))
    sequence = synthesize_feature_sequence_from_spec(spec)
    assert [(item.feature_id, item.kind, item.created_by) for item in sequence.features] == [
        ("vessel", "filled_body", None), ("probe", "filled_body", None)]
    assert sequence.parameters == []
    _, compiled, _ = compile_feature_sequence(sequence)
    assert compiled["parts"] == spec["parts"]
    assert compiled["connections"] == spec["connections"] and compiled["draft"] == spec["draft"]


@pytest.mark.parametrize("spec", [
    _chat_spec(_chat_part(_body()), {"part_id": "t", "kind": "tube_run",
                                     "params": {"outer_d": 50.0, "wall_t": 2.0, "length": 100.0}}),
    _chat_spec(_chat_part(_body()), declared={"min_wall_t": 1.0}),
    _chat_spec(_chat_part(_body("not an id"))),
], ids=["mixed", "declared", "part-id"])
def test_specs_without_an_editable_list_are_not_synthesized(spec: dict) -> None:
    assert synthesize_feature_sequence_from_spec(canonicalize_geometry_spec(spec)) is None


# --- Routes ------------------------------------------------------------------------------------------------------

def _history(base: str, component: str) -> str:
    return f"{base}/{component}/geometry/feature-history"


def _revision(client: TestClient, base: str, component: str) -> int:
    return next(item for item in client.get(base).json() if item["id"] == component)["revision"]


def _put(client: TestClient, project: str, base: str, component: str, sequence: dict):
    return client.put(_history(base, component), json={
        "sequence": sequence, "expected_revision": _revision(client, base, component),
        "expected_active_version_id": project})


def _applied(client: TestClient, project: str, base: str, component: str, sequence: dict) -> dict:
    response = _put(client, project, base, component, sequence)
    assert response.status_code == 200, response.text
    return response.json()


def _listed(client: TestClient, base: str, component: str) -> dict:
    return client.get(_history(base, component)).json()


def _creators(data: dict) -> dict[str, str | None]:
    return {item["feature_id"]: item.get("created_by") for item in data["sequence"]["features"]}


def _chat_draft(project: str, *part_ids: str) -> str:
    """A candidate as the chat's create_draft makes it, through the real action path."""
    parts = [{**_chat_part(_body(part_id, label=part_id)), "source": {"assumed": "estimate"}} for part_id in part_ids]
    request = ActionRequest.model_validate({"surface": "bluecad", "base_revision": "new", "actions": [{
        "op": "create_draft", "name": "chat_draft", "draft_note": "Chat sketch", "mode": "3d",
        "confirm_required": True, "parts": parts}]})
    proposed = _submit(project, request, ActionOrigin(kind="local", thread_id="t", interaction_id=str(uuid4())))
    applied = apply(project, proposed.action_id)
    assert applied.state == "applied", applied.reason
    return applied.child_candidate_id


def _set_param(project: str, candidate_id: str, part: str, param: str, value: float) -> str:
    request = ActionRequest.model_validate({"surface": "bluecad", "base_revision": candidate_id, "actions": [
        {"op": "set_part_param", "part": part, "param": param, "value": value, "unit": "mm"}]})
    outcome = submit(project, request, ActionOrigin(kind="local", thread_id="t", interaction_id=str(uuid4())))
    assert outcome.state == "applied", outcome.reason
    return outcome.child_candidate_id


def _attach_candidate(client, base, project, component, candidate_id) -> None:
    response = client.put(f"{base}/{component}/geometry", json={
        "candidate_id": candidate_id, "expected_revision": _revision(client, base, component),
        "expected_active_version_id": project})
    assert response.status_code == 200, response.text


def test_direct_creation_history_events_parent_and_failed_build(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-direct")
        revision = _revision(client, base, component)
        first = _applied(client, project, base, component, _sequence(_body()))
        assert first["persisted"] and first["revision"] == 1 and first["updated_by"] == "local-user"
        assert _creators(first) == {"body_1": "user"}
        assert _revision(client, base, component) == revision + 1
        second = _applied(client, project, base, component, _sequence(_body(length=200, direction=(1, 0, 1))))
        assert second["revision"] == 2 and second["candidate_id"] != first["candidate_id"]
        with open_sqlite_connection() as connection:
            candidate = connection.execute(
                "SELECT status, origin, parent_candidate_id FROM bluecad_candidates WHERE id = ?",
                (second["candidate_id"],)).fetchone()
            events = connection.execute("SELECT COUNT(*) AS n FROM events WHERE event_type = "
                                        "'DesignComponentFeatureHistoryApplied'").fetchone()["n"]
        assert (candidate["status"], candidate["origin"]) == ("valid", "feature_history")
        assert candidate["parent_candidate_id"] == first["candidate_id"] and events == 2
        spec = _base_spec(project, second["candidate_id"])
        assert spec["parts"][0]["params"] == {"shape": "cylinder", "diameter": 10, "length": 200}
        assert spec["parts"][0]["frame"]["direction"] == [1.0, 0.0, 1.0] and "draft" not in spec

        from app.modules.bluecad import candidate_build
        from app.modules.bluecad.models import BluecadError, BuildResult
        from app.modules.bluecad.validate import write_validation_report

        def failed_build(spec, out_dir, *, timeout_s):
            report = write_validation_report(spec, out_dir, error=BluecadError("KERNEL_ERROR", {"message": "test"}))
            return BuildResult(spec["spec_id"], out_dir, None, out_dir / "validation_report.json", None,
                               report, "error", report["errors"])

        monkeypatch.setattr(candidate_build, "build_geometry_spec", failed_build)
        assert _put(client, project, base, component, _sequence(_body(length=150))).status_code == 409
        assert _listed(client, base, component) == second


def test_a_chat_draft_over_a_hollow_history_is_listed_and_keeps_its_mark_after_rebuild() -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-chat")
        tube = {"feature_id": "body_1", "kind": "tube_run",
                "params": {"outer_d_mm": 50, "wall_t_mm": 2, "length_mm": 100}}
        hollow = _applied(client, project, base, component, _sequence(tube))
        draft = _chat_draft(project, "body_1", "body_2")
        _attach_candidate(client, base, project, component, draft)
        listed = _listed(client, base, component)
        assert listed["persisted"] is False and listed["candidate_id"] == draft
        assert [item["kind"] for item in listed["sequence"]["features"]] == ["filled_body", "filled_body"]
        assert _creators(listed) == {"body_1": "assistant", "body_2": "assistant"}
        assert listed["sequence"]["draft_note"] == "Chat sketch"
        rebuilt = _applied(client, project, base, component, listed["sequence"])
        assert rebuilt["persisted"] and rebuilt["revision"] == hollow["revision"] + 1
        assert rebuilt["updated_by"] == "local-user" and _creators(rebuilt) == _creators(listed)
        assert _base_spec(project, rebuilt["candidate_id"])["draft"] == {"note": "Chat sketch"}

        # A hollow candidate attached over the filled history leaves the stored row on screen, marked stale.
        _attach_candidate(client, base, project, component, hollow["candidate_id"])
        stale = _listed(client, base, component)
        assert stale["persisted"] and stale["stale_against_attached_candidate"]
        assert stale["sequence"] == rebuilt["sequence"]


def test_creator_rules_follow_the_candidate_lineage() -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-lineage")
        # Rule 1: no feature_history anywhere in the chain, even through a UI button.
        draft = _chat_draft(project, "body_1")
        response = client.post(f"/workspaces/{project}/bluecad/candidates/{draft}/use-as-starting-point")
        assert response.status_code == 200, response.text
        _attach_candidate(client, base, project, component, response.json()["id"])
        listed = _listed(client, base, component)
        assert _creators(listed) == {"body_1": "assistant"} and "draft_note" not in listed["sequence"]

        # Rule 2: a UI button on a user-made lineage never turns the body into an assistant one.
        first = _applied(client, project, base, component, _sequence(_body(), draft_note="kept"))
        response = client.post(
            f"/workspaces/{project}/bluecad/candidates/{first['candidate_id']}/use-as-starting-point")
        assert response.status_code == 200, response.text
        _attach_candidate(client, base, project, component, response.json()["id"])
        listed = _listed(client, base, component)
        assert listed["persisted"] is False and _creators(listed) == {"body_1": "user"}

        # Rule 3: the row is not the nearest feature_history ancestor, so the reused id vouches for nothing.
        _attach_candidate(client, base, project, component, first["candidate_id"])
        _applied(client, project, base, component, _sequence(_body(length=200)))
        _attach_candidate(client, base, project, component, _set_param(project, first["candidate_id"],
                                                                      "body_1", "length", 120))
        listed = _listed(client, base, component)
        assert listed["persisted"] is False and _creators(listed) == {"body_1": None}

        # Rule 3 without any history row on the component.
        other = client.post(base, json={"name": "Other", "expected_active_version_id": project}).json()["id"]
        _attach_candidate(client, base, project, other, first["candidate_id"])
        assert _creators(_listed(client, base, other)) == {"body_1": None}


def test_a_disabled_body_vouches_for_no_assistant_made_part_with_its_id() -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-disabled")
        spare = {**_body("body_1_2", label="Spare"), "enabled": False}
        first = _applied(client, project, base, component, _sequence(_body(), spare))
        request = ActionRequest.model_validate({"surface": "bluecad", "base_revision": first["candidate_id"],
                                                "actions": [{"op": "duplicate_part", "part": "body_1"}]})
        outcome = submit(project, request, ActionOrigin(kind="local", thread_id="t", interaction_id=str(uuid4())))
        assert outcome.state == "applied", outcome.reason
        _attach_candidate(client, base, project, component, outcome.child_candidate_id)
        assert _creators(_listed(client, base, component)) == {"body_1": "user", "body_1_2": None}


def test_the_466_refusals_and_set_part_param_hold_for_a_user_made_body() -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-refusals")
        made = _applied(client, project, base, component, _sequence(_body(label="pipe")))["candidate_id"]
        spec = _base_spec(project, made)
        with pytest.raises(FluidDomainError, match="draft_body placeholders remain: pipe"):
            derive_fluid_domain(spec)
        with open_sqlite_connection() as connection:
            paths = {row["artifact_type"]: row for row in connection.execute(
                "SELECT id, artifact_type, stored_path FROM artifacts WHERE source_ref LIKE ?",
                (f"bluecad_candidate:{made}:%",)).fetchall()}
        with pytest.raises(ValueError, match="pipe"):
            mesh_analysis_spec(
                {"geometry": {"step_path": paths["bluecad_step"]["stored_path"],
                              "manifest_path": paths["bluecad_manifest"]["stored_path"]},
                 "mesh": {"target_size": 10.0}, "bcs": [], "loads": []},
                Path(paths["bluecad_spec"]["stored_path"]).parent / "mesh_out")
        promoted = client.post(f"/workspaces/{project}/bluecad/candidates/{made}/promote")
        assert promoted.status_code == 409
        assert "Cannot promote a CAD candidate containing draft_body placeholders: pipe." in promoted.text
        artifact = paths.get("bluecad_3mf") or paths["bluecad_stl"]
        sliced = client.post(f"/workspaces/{project}/bluecad/artifacts/{artifact['id']}/open-in-slicer")
        assert sliced.status_code == 409 and sliced.json()["detail"]["code"] == "DRAFT_REFUSED"
        child = _base_spec(project, _set_param(project, made, "body_1", "diameter", 12))
        assert child["parts"][0]["params"]["diameter"] == 12 and child["parts"][0]["label"] == "pipe"


def test_assistant_reads_and_edits_a_user_made_body_through_the_existing_tools() -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, "filled-parity")
        chat = _chat_draft(project, "body_1")
        made = _applied(client, project, base, component, _sequence(_body()))["candidate_id"]

        read, error = _cad_draft_tool(SimpleNamespace(tool_name="jarvis_cad_draft_read", arguments={}),
                                      project, None, "int-read", None)
        assert error is None
        newest = read["candidates"][0]
        assert newest["candidate_id"] == made and newest["draft"] is None
        chat_part = next(item for item in read["candidates"] if item["candidate_id"] == chat)["parts"][0]
        assert set(newest["parts"][0]) == set(chat_part) == {"part_id", "kind", "label", "params", "frame"}

        ref = SurfaceRef(route_id="design-bluecad", candidate_id=made)
        worker = HermesSupervisor(sys.executable)
        _install_surface_grants(worker, project, "thread-508", ref, surface_brief(project, ref))
        grant = next(item for item in worker.live_grants.values() if item.capability_id == "jarvis.bluecad_act")
        call = SimpleNamespace(capability_id=grant.capability_id, session_ref=None, arguments={
            "base_revision": made,
            "actions": [{"op": "set_part_param", "part": "body_1", "param": "diameter", "value": 14, "unit": "mm"}]})
        result, error = _workspace_action_tool(call, project, None, "int-act", grant.constraints)
        assert error is None and result["applied"], result
        child = get_candidate(project, result["child_candidate_id"])
        assert child.status == "valid" and child.parent_candidate_id == made
        assert _base_spec(project, child.id)["parts"][0]["params"]["diameter"] == 14


@pytest.mark.parametrize("bodies", [
    [_body()],
    [_body("body_1", "box", label="Body 1", size_x=100, size_y=100, size_z=100),
     _body("body_2", "box", label="Body 2", size_x=20, size_y=20, size_z=20)],
], ids=["one-cylinder", "enclosure-and-internal"])
def test_cfd_faces_read_the_filled_bodies(bodies: list[dict]) -> None:
    initialize_database()
    with TestClient(app) as client:
        project, base, component = _project(client, f"filled-faces-{len(bodies)}")
        _applied(client, project, base, component, _sequence(*bodies))
        response = client.get(f"{base}/{component}/cfd-mesh/faces")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["candidate_digest"].startswith("sha256:")
        assert [solid["part_id"] for solid in data["solids"]] == [item["feature_id"] for item in bodies]
        expected = {"cylinder": 3, "box": 6}
        assert [len(solid["faces"]) for solid in data["solids"]] == [expected[b["params"]["shape"]] for b in bodies]
