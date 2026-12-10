"""Spec 478: Design component mesh setup (face catalogue, schema, saved mapping with sources, stale)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings, MeshLimitError
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.workspaces import design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project

SPEC = {"spec_version": "bluecad_geometry_spec_v0_1", "parts": [
    {"part_id": "enclosure", "kind": "float", "params": {"outer_d": 1000, "length": 1000, "n_mounts": 1, "pad_d": 20}},
    {"part_id": "body", "kind": "harvest_module", "params": {"outer_d": 200, "height": 500, "wall_t": 10, "port_d": 50},
     "frame": {"origin": [250, 0, 0], "direction": [1, 0, 0]}},
]}


HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-01-01T00:00:00+00:00", "test meminfo", "test disk")


@pytest.fixture(autouse=True)
def host(monkeypatch):
    """Offline tests inject the host memory and disk readings that set the ceilings (spec 478)."""
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _changed() -> dict:
    body = {**SPEC["parts"][1], "params": {**SPEC["parts"][1]["params"], "outer_d": 210}}
    return {**SPEC, "parts": [SPEC["parts"][0], body]}


def _ready(client: TestClient, slug: str) -> tuple[str, str, str]:
    project_id, base, component_id = _project(client, slug)
    _add_candidate(project_id, "native-a", SPEC)
    _attach(client, base, project_id, component_id, "geometry", candidate_id="native-a")
    return project_id, base, component_id


def _mapping(faces: dict) -> dict:
    solids = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
    outer = solids["enclosure"]
    inlet = [face["id"] for face in outer if abs(face["center"][0]) < 1e-6]
    outlet = [face["id"] for face in outer if abs(face["center"][0] - 1000) < 1e-6]
    return {"candidate_digest": faces["candidate_digest"], "enclosure_id": "enclosure", "solid_id": "body",
            "inlet": {"name": "inlet", "faces": inlet}, "outlet": {"name": "outlet", "faces": outlet},
            "enclosure_wall": {"name": "wall", "faces": [face["id"] for face in outer
                                                         if face["id"] not in inlet + outlet]},
            "solid_wall": {"name": "body_wall", "faces": [face["id"] for face in solids["body"]]}}


def _put(client: TestClient, base: str, project_id: str, component_id: str, body: dict):
    revision = next(item for item in client.get(base).json() if item["id"] == component_id)["revision"]
    return client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
        **body, "expected_revision": revision, "expected_active_version_id": project_id})


def test_faces_schema_and_saved_setup_with_sources_then_stale_after_geometry_change() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-setup-ok")
        assert client.get(f"{base}/{component_id}/cfd-mesh/setup").json() is None
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        assert [solid["part_id"] for solid in faces["solids"]] == ["enclosure", "body"]
        assert all(face["id"].startswith(solid["part_id"] + ":face:") for solid in faces["solids"]
                   for face in solid["faces"])
        schema = client.get(f"{base}/{component_id}/cfd-mesh/schema").json()
        assert schema["settings"]["surfaceLevel"]["default"] == [2, 2]
        assert schema["settings"]["maxNonOrtho"]["domain"].endswith("180 disables")
        assert schema["limits"]["cell_limit"]["maximum"] == 50_000_000
        assert schema["host_ceilings"]["memory_bytes"] == 32 * GIB
        assert schema["bands"]["volume_relative"]["default"] == 0.01 and schema["locationInMesh"]["default"] is None

        revision = client.get(base).json()[0]["revision"]
        saved = _put(client, base, project_id, component_id, {
            "mapping": _mapping(faces),
            "settings": {"values": {"surfaceLevel": [3, 3], "maxNonOrtho": 180}, "sources": {
                "surfaceLevel": "user", "maxNonOrtho": "chat"}},
            "limits": {"values": {"wall_seconds": 600}, "sources": {"wall_seconds": "user"}},
            "bands": {"values": {"area_relative": 0.05}, "sources": {"area_relative": "user"}}})
        assert saved.status_code == 200, saved.text
        setup = saved.json()
        assert setup["stale"] is False and setup["source"] == "user"
        assert setup["settings"]["sources"]["surfaceLevel"] == "user"
        assert setup["settings"]["sources"]["maxNonOrtho"] == "chat"
        assert setup["settings"]["sources"]["nSolveIter"] == "default"
        assert set(setup["settings"]["disabled_checks"]) == {"maxNonOrtho", "minArea", "minTriangleTwist", "minEdgeLength"}
        assert setup["effective"]["settings"]["surfaceLevel"] == [3, 3]
        assert setup["effective"]["limits"]["wall_seconds"] == 600.0
        assert setup["region"]["fluid_volume_m3"] > 0
        assert setup["bands"]["sources"] == {"volume_relative": "default", "area_relative": "user"}
        assert setup["effective"]["bands"] == {"volume_relative": 0.01, "area_relative": 0.05}
        assert setup["location"] == {"point": None, "source": "default"}
        assert client.get(base).json()[0]["revision"] == revision + 1
        read = client.get(f"{base}/{component_id}/cfd-mesh/setup").json()
        assert read["setup_digest"] == setup["setup_digest"] and read["stale"] is False

        _add_candidate(project_id, "native-b", _changed())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="native-b")
        stale = client.get(f"{base}/{component_id}/cfd-mesh/setup").json()
        assert stale["stale"] is True and "changed" in stale["stale_reason"]
        assert stale["setup_digest"] == setup["setup_digest"]  # the saved setup itself is kept, not rewritten
        refused = _put(client, base, project_id, component_id, {"mapping": _mapping(faces)})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "source_mismatch"
    with open_sqlite_connection() as connection:
        (event,) = connection.execute(
            "SELECT actor, payload FROM events WHERE event_type = 'DesignComponentMeshSetupSet'").fetchall()
    assert event["actor"] == "local-user" and json.loads(event["payload"])["setup_digest"] == setup["setup_digest"]


def test_refusals_name_the_face_or_setting_and_record_nothing() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-setup-refused")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        mapping = _mapping(faces)
        missing = {**mapping, "solid_wall": {"name": "body_wall", "faces": mapping["solid_wall"]["faces"][1:]}}
        response = _put(client, base, project_id, component_id, {"mapping": missing})
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "missing_assignment"
        assert response.json()["detail"]["identities"] == [mapping["solid_wall"]["faces"][0]]
        bad = _put(client, base, project_id, component_id, {
            "mapping": mapping, "settings": {"values": {"includedAngle": 200}, "sources": {"includedAngle": "user"}}})
        assert bad.status_code == 422 and bad.json()["detail"]["field"] == "includedAngle"
        unsourced = _put(client, base, project_id, component_id, {
            "mapping": mapping, "limits": {"values": {"cell_limit": 1000}}})
        assert unsourced.status_code == 422 and unsourced.json()["detail"]["code"] == "LIMIT_SOURCE_INVALID"
        budget = _put(client, base, project_id, component_id, {
            "mapping": mapping, "limits": {"values": {"cell_limit": 1000}, "sources": {"cell_limit": "user"}}})
        assert budget.status_code == 422 and budget.json()["detail"]["code"] == "LIMIT_PRE_LAUNCH"
        assert "above the cell limit of 1000" in budget.json()["detail"]["message"]
        band = _put(client, base, project_id, component_id, {
            "mapping": mapping, "bands": {"values": {"volume_relative": 1}, "sources": {"volume_relative": "user"}}})
        assert band.status_code == 422 and band.json()["detail"]["field"] == "bands.volume_relative"
        outside = _put(client, base, project_id, component_id, {
            "mapping": mapping, "location": {"point": [5.0, 5.0, 5.0], "source": "user"}})
        assert outside.status_code == 422 and outside.json()["detail"]["code"].startswith("LOCATION")
        reserved = _put(client, base, project_id, component_id, {
            "mapping": {**mapping, "enclosure_wall": {**mapping["enclosure_wall"], "name": "background"}}})
        assert reserved.status_code == 422 and reserved.json()["detail"]["code"] == "PATCHES_INVALID"
        stray = _put(client, base, project_id, component_id, {
            "mapping": mapping, "limits": {"sources": {"not_a_limit": "user"}}})
        assert stray.status_code == 422 and stray.json()["detail"]["code"] == "LIMIT_UNKNOWN"
        old = client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
            "mapping": mapping, "expected_revision": 0, "expected_active_version_id": project_id})
        assert old.status_code == 409 and old.json()["detail"]["code"] == "revision_changed"
        assert client.get(f"{base}/{component_id}/cfd-mesh/setup").json() is None
        _, base2, bare = _project(client, "mesh-setup-bare")
        assert client.get(f"{base2}/{bare}/cfd-mesh/faces").status_code == 409
        assert client.get(f"{base}/missing/cfd-mesh/faces").status_code == 404


def test_unreadable_host_refuses_the_save_without_a_server_error(monkeypatch) -> None:
    initialize_database()

    def unreadable(_root):
        raise OSError("no such filesystem")

    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-setup-host")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        monkeypatch.setattr(design_mesh, "read_host", unreadable)
        response = _put(client, base, project_id, component_id, {"mapping": _mapping(faces)})
        assert response.status_code == 409 and response.json()["detail"]["code"] == "HOST_READING_UNAVAILABLE"


def _save(client: TestClient, base: str, project_id: str, component_id: str) -> dict:
    faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
    saved = _put(client, base, project_id, component_id, {
        "mapping": _mapping(faces), "settings": {"values": {"surfaceLevel": [3, 3]}, "sources": {"surfaceLevel": "user"}}})
    assert saved.status_code == 200, saved.text
    return saved.json()


def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    while time.time() < deadline:
        record = client.get(url).json()
        if record["state"] in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def test_mesh_run_pins_the_saved_setup_and_records_the_execution(monkeypatch) -> None:
    initialize_database()
    calls: list = []

    def fake_mesh(region, settings, limits, case_dir: Path, *, location_point, cancel, on_log, bands):
        calls.append((region.mapping.candidate_digest, settings.values["surfaceLevel"], settings.sources["surfaceLevel"],
                      location_point, bands))
        assert case_dir.is_dir() and not cancel.is_set()
        on_log("openfoam_snappyhexmesh", "Writing mesh to time 2")
        return SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=1234)

    monkeypatch.setattr(case_runs, "run_snappy_mesh", fake_mesh)
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-run-ok")
        setup = _save(client, base, project_id, component_id)
        started = client.post(f"{base}/{component_id}/cfd-mesh-runs")
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})
        assert record["state"] == "finished" and record["mesh"]["cells"] == 1234, record
        assert record["setup_digest"] == setup["setup_digest"] and record["source"] == "user"
        assert record["setup"]["settings"]["values"]["surfaceLevel"] == [3, 3]
        assert calls == [(setup["candidate_digest"], (3, 3), "user", None, {"volume_relative": 0.01, "area_relative": 0.02})]
        events = client.get(f"{base}/{component_id}/cfd-runs/{run_id}/events").json()["events"]
        assert events[0]["stream"] == "openfoam_snappyhexmesh"
        assert [row["run_id"] for row in client.get(f"{base}/{component_id}/cfd-mesh-runs").json()] == [run_id]
        assert client.get(f"{base}/{component_id}/cfd-runs").json() == []  # pipe runs list one kind only
        assert client.get(f"{base}/{component_id}/cfd-runs/{run_id}").status_code == 404


def test_mesh_run_refused_without_setup_or_when_geometry_changed_and_failure_is_recorded(monkeypatch) -> None:
    initialize_database()
    monkeypatch.setattr(case_runs, "run_snappy_mesh", lambda *args, **kwargs: SnappyMeshExecution(
        status="refused", reasons=("checkMesh: failed",), settings={"values": {}}, limits={"values": {}}))
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-run-refused")
        assert client.post(f"{base}/{component_id}/cfd-mesh-runs").status_code == 409
        _save(client, base, project_id, component_id)
        run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})
        assert record["state"] == "failed" and record["mesh"]["reasons"] == ["checkMesh: failed"]
        _add_candidate(project_id, "native-b", _changed())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="native-b")
        stale = client.post(f"{base}/{component_id}/cfd-mesh-runs")
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "mesh_setup_stale"
        runs = client.get(f"{base}/{component_id}/cfd-mesh-runs").json()
        assert len(runs) == 1 and runs[0]["stale"] and runs[0]["stale_reasons"] == ["geometry_changed"]
        assert client.get(f"{base}/{component_id}/cfd-mesh-runs/{run_id}").json()["stale_reasons"] == [
            "geometry_changed"]


def test_mesh_run_pins_a_checkable_setup_and_is_stale_after_a_new_save(monkeypatch) -> None:
    initialize_database()
    monkeypatch.setattr(case_runs, "run_snappy_mesh", lambda *args, **kwargs: SnappyMeshExecution(
        status="meshed", settings={"values": {}}, limits={"values": {}}, cells=10))
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-run-pinned")
        missing = client.post(f"{base}/{component_id}/cfd-mesh-runs")
        assert missing.status_code == 409 and missing.json()["detail"]["code"] == "mesh_setup_missing"
        _save(client, base, project_id, component_id)
        run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})
        assert record["stale"] is False and record["stale_reasons"] == []
        assert record["setup_file_digest"] == case_runs._json_digest(record["setup"])
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        assert _put(client, base, project_id, component_id, {"mapping": _mapping(faces)}).status_code == 200
        assert client.get(f"{base}/{component_id}/cfd-mesh-runs/{run_id}").json()["stale_reasons"] == ["setup_changed"]


def test_mesh_run_admission_refusal_is_recorded_with_its_stage(monkeypatch) -> None:
    initialize_database()

    def refuse(*_args):
        raise MeshLimitError("LIMIT_ABOVE_CEILING", "memory_limit_bytes", "is above the host ceiling")

    monkeypatch.setattr(case_runs, "admit_mesh_setup", refuse)
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-run-admission")
        _save(client, base, project_id, component_id)
        run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})
        assert record["state"] == "failed" and record["refused_at"] == "admission"
        assert "memory_limit_bytes" in record["message"]


def test_one_active_run_per_component_names_the_mesh_run_and_stop_ends_it(monkeypatch) -> None:
    initialize_database()
    entered = threading.Event()

    def slow_mesh(*_args, cancel, **_kwargs):
        entered.set()
        assert cancel.wait(10)
        return SnappyMeshExecution(status="refused", reasons=("cancelled",), settings={"values": {}},
                                   limits={"values": {}})

    monkeypatch.setattr(case_runs, "run_snappy_mesh", slow_mesh)
    with TestClient(app) as client:
        project_id, base, component_id = _ready(client, "mesh-run-stop")
        _save(client, base, project_id, component_id)
        run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        assert entered.wait(10)
        again = client.post(f"{base}/{component_id}/cfd-mesh-runs")
        assert again.status_code == 409 and again.json()["detail"]["code"] == "cfd_run_active"
        assert "mesh run" in again.json()["detail"]["message"] and run_id in again.json()["detail"]["message"]
        assert client.post(f"{base}/{component_id}/cfd-runs/{run_id}/stop").status_code < 300
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"stopped", "finished", "failed"})
        assert record["state"] == "stopped"
