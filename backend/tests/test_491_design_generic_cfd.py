"""Spec 491 Slice 2: Design generic CFD SQLite CRUD, Undo, staleness, run store & simulation_reports."""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import GenericFlowExecution
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.residuals import IterationResiduals
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.coding import simulation_reports
from app.modules.workspaces import design_generic_cfd, design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _changed, _mapping

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-20T00:00:00+00:00", "test meminfo", "test disk")


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    record: dict = {}
    while time.time() < deadline:
        record = client.get(url).json()
        if record.get("state") in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def _setup_component_with_mesh(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
) -> tuple[str, str, str, str]:
    project_id, base, component_id = _project(client, slug)
    _add_candidate(project_id, f"cand-{slug}", SPEC)
    _attach(client, base, project_id, component_id, "geometry", candidate_id=f"cand-{slug}")

    faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
    rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
    saved_mesh = client.put(
        f"{base}/{component_id}/cfd-mesh/setup",
        json={
            "mapping": _mapping(faces),
            "settings": {"values": {"surfaceLevel": [2, 3]}, "sources": {"surfaceLevel": "user"}},
            "expected_revision": rev,
            "expected_active_version_id": project_id,
        },
    )
    assert saved_mesh.status_code == 200, saved_mesh.text

    monkeypatch.setattr(
        case_runs,
        "run_snappy_mesh",
        lambda *_a, **_kw: SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=4200),
    )
    started = client.post(f"{base}/{component_id}/cfd-mesh-runs")
    assert started.status_code == 202, started.text
    mesh_run_id = started.json()["run_id"]
    finished = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{mesh_run_id}", {"finished", "failed"})
    assert finished["state"] == "finished"
    return project_id, base, component_id, mesh_run_id


def _put_generic_setup(
    client: TestClient,
    base: str,
    project_id: str,
    component_id: str,
    mesh_run_id: str,
    *,
    values: dict | None = None,
    sources: dict | None = None,
):
    rev = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
    return client.put(
        f"{base}/{component_id}/generic-cfd-setup",
        json={
            "mesh_run_id": mesh_run_id,
            "settings": {"values": values or {}, "sources": sources or {}},
            "expected_revision": rev,
            "expected_active_version_id": project_id,
        },
    )


def test_schema_crud_validation_conflicts_and_staleness(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-crud")

        schema = client.get(f"{base}/{component_id}/generic-cfd-schema")
        assert schema.status_code == 200
        schema_body = schema.json()
        assert schema_body["settings"]["solver_mode"]["default"] == "simpleFoam"
        assert "pimpleFoam" in schema_body["deferred_settings"]
        assert schema_body["host_ceilings"]["memory_mb"] > 0

        # Initially empty
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json() is None

        # Deferred setting refused fail-closed
        deferred = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"solver_mode": "pimpleFoam"}, sources={"solver_mode": "user"},
        )
        assert deferred.status_code == 422
        assert deferred.json()["detail"]["code"] == "SETTING_DEFERRED"

        # Revision conflict refused
        stale_rev = client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {}, "sources": {}},
                "expected_revision": 0,
                "expected_active_version_id": project_id,
            },
        )
        assert stale_rev.status_code == 409
        assert stale_rev.json()["detail"]["code"] == "revision_changed"

        # Missing mesh run refused
        missing_mesh = _put_generic_setup(client, base, project_id, component_id, "0" * 32)
        assert missing_mesh.status_code == 409
        assert missing_mesh.json()["detail"]["code"] == "mesh_run_missing"

        # Valid save persists, bumps revision, logs event
        rev_before = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        saved = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={
                "solver_mode": "buoyantBoussinesqSimpleFoam",
                "solid_wall_thermal_mode": "fixed_heat_flux",
                "solid_wall_heat_flux_w_m2": 20000.0,
            },
            sources={
                "solver_mode": "user",
                "solid_wall_thermal_mode": "user",
                "solid_wall_heat_flux_w_m2": "user",
            },
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["stale"] is False
        assert body["stale_reasons"] == []
        assert body["source"] == "user"
        assert body["settings"]["values"]["solver_mode"] == "buoyantBoussinesqSimpleFoam"
        assert body["settings"]["sources"]["solid_wall_heat_flux_w_m2"] == "user"
        assert body["settings"]["sources"]["relax_p"] == "default"
        assert body["revision"] == rev_before + 1

        read_back = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert read_back["setup_digest"] == body["setup_digest"]
        assert read_back["stale"] is False

        with open_sqlite_connection() as connection:
            events = connection.execute(
                "SELECT actor, payload FROM events WHERE event_type = 'DesignComponentGenericCfdSetupSet'"
            ).fetchall()
        assert len(events) == 1
        assert events[0]["actor"] == "local-user"
        assert json.loads(events[0]["payload"])["setup_digest"] == body["setup_digest"]

        # Changing saved mesh setup marks generic setup stale
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        rev_now = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        mesh_update = client.put(
            f"{base}/{component_id}/cfd-mesh/setup",
            json={
                "mapping": _mapping(faces),
                "settings": {"values": {"surfaceLevel": [3, 4]}, "sources": {"surfaceLevel": "user"}},
                "expected_revision": rev_now,
                "expected_active_version_id": project_id,
            },
        )
        assert mesh_update.status_code == 200
        stale_mesh = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert stale_mesh["stale"] is True
        assert "mesh_setup_changed" in stale_mesh["stale_reasons"]

        # Changing geometry also marks generic setup stale
        _add_candidate(project_id, "cand-changed", _changed())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-changed")
        stale_geom = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert stale_geom["stale"] is True
        assert "geometry_changed" in stale_geom["stale_reasons"]

        # Run start refused while stale
        refused_run = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert refused_run.status_code == 409
        assert refused_run.json()["detail"]["code"] == "generic_cfd_setup_stale"


def test_undo_first_write_deletes_and_second_write_restores_and_refuses_double_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-undo")

        # First write via helper with create_undo=True ("chat" write)
        rev0 = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        first = design_generic_cfd.record_generic_cfd_setup(
            project_id,
            project_id,
            component_id,
            design_generic_cfd.GenericCfdSetupSet(
                mesh_run_id=mesh_run_id,
                settings=design_generic_cfd.SourcedValues(
                    values={"endTime": 250},
                    sources={"endTime": "chat"},
                ),
                expected_revision=rev0,
                expected_active_version_id=project_id,
            ),
            actor="agent:local:job-1",
            create_undo=True,
        )
        token1 = first["undo_token"]
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json()["settings"]["values"]["endTime"] == 250

        # Undo first write -> deletes setup row
        u1 = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token1}")
        assert u1.status_code == 200, u1.text
        assert u1.json()["undone"] is True
        assert u1.json()["setup"] is None
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json() is None

        # Double undo refused (409)
        u1_again = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token1}")
        assert u1_again.status_code == 409
        assert u1_again.json()["detail"]["code"] == "undo_already_consumed"

        # Unknown token refused (404)
        u_missing = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/nonexistent")
        assert u_missing.status_code == 404

        # Save user setup, then overwrite via chat with create_undo=True -> undo restores user setup
        user_save = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"endTime": 400}, sources={"endTime": "user"},
        )
        assert user_save.status_code == 200
        rev_user = user_save.json()["revision"]

        second = design_generic_cfd.record_generic_cfd_setup(
            project_id,
            project_id,
            component_id,
            design_generic_cfd.GenericCfdSetupSet(
                mesh_run_id=mesh_run_id,
                settings=design_generic_cfd.SourcedValues(
                    values={"endTime": 800},
                    sources={"endTime": "chat"},
                ),
                expected_revision=rev_user,
                expected_active_version_id=project_id,
            ),
            actor="agent:local:job-2",
            create_undo=True,
        )
        token2 = second["undo_token"]
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json()["settings"]["values"]["endTime"] == 800

        u2 = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token2}")
        assert u2.status_code == 200, u2.text
        restored = u2.json()["setup"]
        assert restored["settings"]["values"]["endTime"] == 400
        assert restored["settings"]["sources"]["endTime"] == "user"
        assert restored["source"] == "user"
        assert restored["setup_digest"] == user_save.json()["setup_digest"]


def test_generic_flow_run_execution_events_simulation_reports_and_staleness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-run")
        # Refused when no setup exists
        assert client.post(f"{base}/{component_id}/generic-cfd-runs").status_code == 409

        saved = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_temperature"},
            sources={"solver_mode": "user", "solid_wall_thermal_mode": "user"},
        )
        assert saved.status_code == 200
        setup_body = saved.json()

        def fake_execute(admission, **kwargs):
            on_log = kwargs.get("on_log")
            on_residual = kwargs.get("on_residual")
            if on_log:
                on_log("openfoam_buoyantboussinesqsimplefoam", "Time = 1")
            if on_residual:
                on_residual(
                    IterationResiduals(
                        iteration=1,
                        initial={"Ux": 0.1, "Uy": 0.1, "Uz": 0.1, "p_rgh": 0.2, "T": 0.05},
                        final={"Ux": 1e-5, "Uy": 1e-5, "Uz": 1e-5, "p_rgh": 1e-5, "T": 1e-5},
                    )
                )
            return GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                patches={"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "wall", "solid_wall": "body_wall"},
                tool_versions={"openfoam_buoyantboussinesqsimplefoam": "v2412"},
                tool_runs=({"tool": "openfoam_buoyantboussinesqsimplefoam", "returncode": 0},),
                files={"system/controlDict": "abc"},
                iterations=[
                    IterationResiduals(
                        iteration=1,
                        initial={"Ux": 0.1, "Uy": 0.1, "Uz": 0.1, "p_rgh": 0.2, "T": 0.05},
                        final={"Ux": 1e-5, "Uy": 1e-5, "Uz": 1e-5, "p_rgh": 1e-5, "T": 1e-5},
                    )
                ],
                residual_converged=True,
                final_time="1",
                observables={"pressure_drop_pa": 12.5, "mass_imbalance_rel": 0.001, "solid_heat_rate_w": 150.0},
                observable_errors=(),
                coverage={"state": "known", "entries": []},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", fake_execute)

        started = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished", "failed"})
        assert done["state"] == "finished", done
        assert done["status"] == "finished"
        assert done["kind"] == "generic_flow"
        assert done["residual_converged"] is True
        assert done["observables"]["pressure_drop_pa"] == 12.5
        assert done["setup_digest"] == setup_body["setup_digest"]
        assert done["mesh_run_id"] == mesh_run_id
        assert done["stale"] is False

        # Events streamed
        ev = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/events").json()
        kinds = [item["kind"] for item in ev["events"]]
        assert "log" in kinds and "residual" in kinds

        # Kind isolation: does not appear in pipe or mesh lists
        assert client.get(f"{base}/{component_id}/cfd-runs").json() == []
        assert client.get(f"{base}/{component_id}/cfd-runs/{run_id}").status_code == 404
        assert [r["run_id"] for r in client.get(f"{base}/{component_id}/generic-cfd-runs").json()] == [run_id]

        # Registered in simulation_reports
        reports = simulation_reports.list_reports(project_id)
        assert any(item.kind == "cfd_generic_flow" and item.run_id == run_id for item in reports.items)
        detail = simulation_reports.get_report(project_id, "cfd_generic_flow", run_id)
        assert detail.state == "finished"
        assert detail.outputs_status == "available"
        assert detail.outputs["pressure_drop_pa"] == 12.5
        assert detail.cause_class == "result"

        # Editing generic setup marks existing run stale
        updated = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"endTime": 1200}, sources={"endTime": "user"},
        )
        assert updated.status_code == 200
        runs_after = client.get(f"{base}/{component_id}/generic-cfd-runs").json()
        assert runs_after[0]["stale"] is True
        assert "setup_changed" in runs_after[0]["stale_reasons"]


def test_stop_and_restart_recovery_for_generic_flow_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    entered = threading.Event()
    release = threading.Event()

    def slow_execute(admission, **kwargs):
        cancel: threading.Event = kwargs["cancel"]
        entered.set()
        release.wait(timeout=5)
        cancel.wait(timeout=5)
        return GenericFlowExecution(
            status="refused",
            reasons=("CANCELLED",),
            solver_mode=admission.values["solver_mode"],
            setup_digest=admission.setup_digest,
            mesh_run_id=kwargs["mesh_run_id"],
            candidate_digest=kwargs["current_candidate_digest"],
            mesh_setup_digest=kwargs["current_mesh_setup_digest"],
        )

    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-stop")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200

        monkeypatch.setattr(case_runs, "execute_generic_flow", slow_execute)
        started = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        assert entered.wait(timeout=5)

        stop_resp = client.post(f"{base}/{component_id}/generic-cfd-runs/{run_id}/stop")
        assert stop_resp.status_code == 200
        assert stop_resp.json()["stop"] == "requested"
        release.set()

        stopped = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"stopped", "failed"})
        assert stopped["state"] == "stopped"

        # Simulate backend restart leaving an active generic_flow run on disk
        orphan_id = "f" * 32
        orphan_dir = case_runs._component_dir(project_id, component_id) / orphan_id
        orphan_dir.mkdir(parents=True)
        (orphan_dir / "run.lock").touch()  # demonstrably free lock on supported host
        (orphan_dir / "run.json").write_text(
            json.dumps({
                "run_id": orphan_id,
                "component_id": component_id,
                "kind": "generic_flow",
                "state": "running",
                "queued_at": "2026-12-20T00:00:00Z",
            }),
            encoding="utf-8",
        )
        assert case_runs.recover_interrupted() >= 1
        recovered = client.get(f"{base}/{component_id}/generic-cfd-runs/{orphan_id}").json()
        assert recovered["state"] == "interrupted"
        assert "stopped" in recovered["message"].lower()


def test_undo_refused_when_superseded_by_later_edit_or_inactive_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-undo-guard")

        rev0 = next(c for c in client.get(base).json() if c["id"] == component_id)["revision"]
        chat_write = design_generic_cfd.record_generic_cfd_setup(
            project_id,
            project_id,
            component_id,
            design_generic_cfd.GenericCfdSetupSet(
                mesh_run_id=mesh_run_id,
                settings=design_generic_cfd.SourcedValues(
                    values={"endTime": 250},
                    sources={"endTime": "chat"},
                ),
                expected_revision=rev0,
                expected_active_version_id=project_id,
            ),
            actor="agent:local:job-superseded",
            create_undo=True,
        )
        token = chat_write["undo_token"]

        # Later user edit supersedes the undo token
        user_edit = _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"endTime": 900}, sources={"endTime": "user"},
        )
        assert user_edit.status_code == 200
        user_digest = user_edit.json()["setup_digest"]

        superseded = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token}")
        assert superseded.status_code == 409
        assert superseded.json()["detail"]["code"] == "undo_superseded"

        # Later user edit is preserved intact and undo token remains unconsumed
        current = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert current["settings"]["values"]["endTime"] == 900
        assert current["setup_digest"] == user_digest
        with open_sqlite_connection() as connection:
            undo_row = connection.execute(
                "SELECT consumed_at FROM design_component_generic_cfd_undo WHERE undo_token = ?",
                (token,),
            ).fetchone()
        assert undo_row is not None and undo_row["consumed_at"] is None

        # Create & activate a second version so the original version becomes inactive -> undo refused (409)
        v2 = client.post(
            f"/workspaces/{project_id}/design-versions",
            json={"label": "v2", "mode": "empty", "expected_active_version_id": project_id},
        )
        assert v2.status_code == 201, v2.text
        v2_id = next(v["id"] for v in v2.json()["versions"] if v["id"] != project_id)
        act = client.post(
            f"/workspaces/{project_id}/design-versions/activate",
            json={"version_id": v2_id, "expected_active_version_id": project_id},
        )
        assert act.status_code == 200, act.text

        inactive_undo = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token}")
        assert inactive_undo.status_code == 409


def test_missing_mesh_setup_json_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-mesh-miss")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200

        setup_json = case_runs._component_dir(project_id, component_id) / mesh_run_id / "setup.json"
        setup_json.unlink()

        resp = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "mesh_setup_file_missing"


def test_run_admission_stale_data_race_fails_closed_without_executing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-race")
        assert _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"endTime": 300}, sources={"endTime": "user"},
        ).status_code == 200

        executed = False

        def fail_if_called(*_a, **_kw):
            nonlocal executed
            executed = True
            raise AssertionError("execute_generic_flow must not run after setup drifted")

        monkeypatch.setattr(case_runs, "execute_generic_flow", fail_if_called)

        orig_submit = case_runs._executor.submit

        def mutate_then_submit(fn, *args, **kwargs):
            with open_sqlite_connection() as connection:
                connection.execute(
                    "UPDATE design_component_generic_cfd_setups SET setup_digest = 'sha256:drifted' "
                    "WHERE component_id = ?",
                    (component_id,),
                )
                connection.commit()
            return orig_submit(fn, *args, **kwargs)

        monkeypatch.setattr(case_runs._executor, "submit", mutate_then_submit)

        started = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"failed", "finished"})
        assert done["state"] == "failed"
        assert done["status"] == "refused"
        assert done["reasons"] == ["SETUP_CHANGED_BEFORE_START"]
        assert executed is False

        # Also verify deactivating the version before worker start fails closed
        with open_sqlite_connection() as connection:
            connection.execute(
                "UPDATE design_component_generic_cfd_setups SET setup_digest = ? WHERE component_id = ?",
                (client.get(f"{base}/{component_id}/generic-cfd-setup").json()["setup_digest"], component_id),
            )
            connection.commit()

        # Re-save fresh setup and deactivate version between admission and worker start
        assert _put_generic_setup(
            client, base, project_id, component_id, mesh_run_id,
            values={"endTime": 310}, sources={"endTime": "user"},
        ).status_code == 200

        def deactivate_then_submit(fn, *args, **kwargs):
            with open_sqlite_connection() as connection:
                connection.execute(
                    "UPDATE design_project_versions SET active = 0 WHERE project_id = ? AND id = ?",
                    (project_id, project_id),
                )
                connection.commit()
            return orig_submit(fn, *args, **kwargs)

        monkeypatch.setattr(case_runs._executor, "submit", deactivate_then_submit)
        started2 = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert started2.status_code == 202, started2.text
        run_id2 = started2.json()["run_id"]
        done2 = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id2}", {"failed", "finished"})
        assert done2["state"] == "failed"
        assert done2["status"] == "refused"
        assert done2["reasons"] == ["SETUP_CHANGED_BEFORE_START"]
        assert "version_inactive_before_start" in done2["message"]
        assert executed is False


def test_events_log_redacts_paths_and_secrets_while_preserving_solver_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    # Direct _Events.log unit check
    emitter = case_runs._Events(tmp_path)
    emitter.log(
        "solver",
        "Reading /home/alice/case /tmp/run1 /usr/bin/simpleFoam /var/log/a.log /secret C:\\Users\\alice\\mesh",
    )
    emitter.log(
        "solver",
        'Auth Bearer tok_super_secret sk-test-secret-1234abcd token="alpha beta" password=\'my secret\' api_key=API_KEY_PLACEHOLDER_12345',
    )
    emitter.log("solver", "Time = 1")
    emitter.log("solver", "SIMPLE solution converged in 42 iterations")
    emitter.log("solver", "ExecutionTime = 0.5 s (1.2 m/s)")

    rows = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "/home/alice" not in rows[0]["line"]
    assert "/tmp/run1" not in rows[0]["line"]
    assert "/usr/bin" not in rows[0]["line"]
    assert "/var/log" not in rows[0]["line"]
    assert "/secret" not in rows[0]["line"]
    assert "C:\\Users" not in rows[0]["line"]
    assert "<path>" in rows[0]["line"]

    for secret in ("tok_super_secret", "sk-test-secret-1234abcd", "alpha", "beta", "my secret", "API_KEY_PLACEHOLDER_12345"):
        assert secret not in rows[1]["line"]

    assert rows[2]["line"] == "Time = 1"
    assert rows[3]["line"] == "SIMPLE solution converged in 42 iterations"
    assert rows[4]["line"] == "ExecutionTime = 0.5 s (1.2 m/s)"

    # End-to-end via GET .../generic-cfd-runs/{run_id}/events
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-redact")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200

        def fake_execute(admission, **kwargs):
            on_log = kwargs["on_log"]
            on_log("openfoam_simplefoam", 'Case dir /home/secret/work /secret and C:\\Secret\\Case token="alpha beta" sk-test-secret-1234abcd')
            on_log("openfoam_simplefoam", "SIMPLE solution converged in 42 iterations")
            return GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                residual_converged=False,
                user_stopped_kept=True,
                observables={"pressure_drop_pa": 5.0},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", fake_execute)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished", "failed"})

        events = client.get(f"{base}/{component_id}/generic-cfd-runs/{run_id}/events").json()["events"]
        log_lines = [ev["line"] for ev in events if ev["kind"] == "log"]
        assert len(log_lines) == 2
        assert "/home/secret/work" not in log_lines[0]
        assert "/secret" not in log_lines[0]
        assert "C:\\Secret\\Case" not in log_lines[0]
        assert "alpha" not in log_lines[0]
        assert "beta" not in log_lines[0]
        assert "sk-test-secret-1234abcd" not in log_lines[0]
        assert "<path>" in log_lines[0]
        assert log_lines[1] == "SIMPLE solution converged in 42 iterations"


def test_generic_cfd_log_sanitizer_covers_dot_numeric_paths_and_escaped_quotes() -> None:
    from app.modules.bluecad.cfd_pipe.case_runs import _sanitize_log_line

    for raw in ("/.env", "/123", "/secret", "/home/secret/work"):
        assert raw not in _sanitize_log_line(f"reading {raw} now")
    for raw in ('token="alpha \\" beta"', "password='alpha \\' beta'", 'secret="alpha beta'):
        out = _sanitize_log_line(raw)
        assert "alpha" not in out and "beta" not in out, out
    assert _sanitize_log_line("Time = 1 U 1.2 m/s ratio 1/2") == "Time = 1 U 1.2 m/s ratio 1/2"


def test_generic_cfd_stop_keep_last_state_keeps_observables_and_marks_not_converged(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-keep")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200
        entered = threading.Event()

        def slow_execute(admission, **kwargs):
            cancel: threading.Event = kwargs["cancel"]
            keep_last: threading.Event = kwargs["keep_last"]
            entered.set()
            assert keep_last.wait(10)
            assert not cancel.is_set()
            return GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                residual_converged=False,
                user_stopped_kept=True,
                observables={"pressure_drop_pa": 5.0},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", slow_execute)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert entered.wait(10)
        stop_resp = client.post(
            f"{base}/{component_id}/generic-cfd-runs/{run_id}/stop",
            json={"keep_last_state": True},
        )
        assert stop_resp.status_code == 200
        assert stop_resp.json()["state"] == "stopping"
        assert stop_resp.json()["stop_mode"] == "keep_last_state"
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished"})
        assert done["state"] == "finished"
        assert done["residual_converged"] is False
        assert done["user_stopped_kept"] is True
        assert done["observables"]["pressure_drop_pa"] == 5.0


def test_generic_cfd_two_phase_rejects_keep_last_but_allows_hard_stop(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-2ph-stop")
        put_resp = _put_generic_setup(
            client,
            base,
            project_id,
            component_id,
            mesh_run_id,
            values={"solver_mode": "twoPhaseEulerFoam"},
            sources={"solver_mode": "user"},
        )
        assert put_resp.status_code == 200
        entered = threading.Event()
        cancelled = threading.Event()

        def slow_euler(admission, **kwargs):
            assert kwargs.get("keep_last") is None
            cancel: threading.Event = kwargs["cancel"]
            entered.set()
            assert cancel.wait(10)
            cancelled.set()
            return GenericFlowExecution(
                status="refused",
                reasons=("CANCELLED",),
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", slow_euler)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert entered.wait(10)

        keep_resp = client.post(
            f"{base}/{component_id}/generic-cfd-runs/{run_id}/stop",
            json={"keep_last_state": True},
        )
        assert keep_resp.status_code == 409
        assert keep_resp.json()["detail"]["code"] == "cfd_keep_last_unsupported"

        hard_resp = client.post(
            f"{base}/{component_id}/generic-cfd-runs/{run_id}/stop",
            json={"keep_last_state": False},
        )
        assert hard_resp.status_code == 200
        assert hard_resp.json()["stop"] == "requested"
        assert cancelled.wait(10)
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"stopped"})
        assert done["state"] == "stopped"


def test_generic_cfd_stop_accepted_in_gap_before_final_lock_is_not_lost(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-gap")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200
        in_gap = threading.Event()
        stop_done = threading.Event()

        def slow_execute(admission, **kwargs):
            in_gap.set()
            assert stop_done.wait(10)
            return GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                residual_converged=True,
                observables={"pressure_drop_pa": 5.0},
            )

        monkeypatch.setattr(case_runs, "execute_generic_flow", slow_execute)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        assert in_gap.wait(10)
        stop_resp = client.post(
            f"{base}/{component_id}/generic-cfd-runs/{run_id}/stop",
            json={"keep_last_state": False},
        )
        stop_done.set()
        assert stop_resp.status_code == 200
        assert stop_resp.json()["stop"] == "requested"
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"stopped"})
        assert done["state"] == "stopped"
        assert done["residual_converged"] is False
        assert done["user_stopped_kept"] is False


def test_generic_cfd_setup_get_exposes_active_undo_token_for_one_click_ui(
    isolated_data_root,
    monkeypatch,
) -> None:
    """GET generic-cfd-setup returns active_undo_token for unconsumed assistant writes and clears it after Undo."""
    from app.modules.workspaces.design_generic_cfd import GenericCfdSetupSet, record_generic_cfd_setup

    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "gcfd-undo-get")
        version_id = base.split("/design-versions/")[1].split("/")[0]
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200
        user_view = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert user_view["active_undo_token"] is None

        # Simulate assistant write with create_undo=True
        rev = next(c["revision"] for c in client.get(base).json() if c["id"] == component_id)
        written = record_generic_cfd_setup(
            project_id,
            version_id,
            component_id,
            GenericCfdSetupSet(
                expected_revision=rev,
                expected_active_version_id=project_id,
                mesh_run_id=mesh_run_id,
                settings={"values": {"inlet_velocity_m_s": 0.4}, "sources": {"inlet_velocity_m_s": "chat"}},
            ),
            actor="agent:local:hermes",
            create_undo=True,
        )
        token = written["undo_token"]
        assert isinstance(token, str) and token

        after_chat = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert after_chat["source"] == "agent"
        assert after_chat["active_undo_token"] == token

        undo_res = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{token}")
        assert undo_res.status_code == 200
        assert undo_res.json()["undone"] is True

        after_undo = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert after_undo["active_undo_token"] is None
