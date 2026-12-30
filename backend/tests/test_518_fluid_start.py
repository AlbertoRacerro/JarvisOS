"""Spec 518: one start saves the setups, makes or reuses a checked mesh and starts one flow; Stop and retries."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs, run_ownership
from app.modules.bluecad.cfd_pipe.generic_flow_execution import GenericFlowExecution
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.workspaces import design_fluid_start, design_generic_cfd, design_mesh
from tests.cfd_backend_518 import BACKEND, kill, meshed, spawn, wait_for
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _changed, _mapping

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-28T00:00:00+00:00", "test meminfo", "test disk")
ENDED = {"finished", "failed", "stopped", "interrupted"}


class Tools:
    """Fake mesher and solver; a cleared gate holds the worker inside its tool."""

    def __init__(self) -> None:
        self.mesh_gate, self.flow_gate = threading.Event(), threading.Event()
        self.mesh_gate.set()
        self.flow_gate.set()
        self.meshes: list[int] = []
        self.flows: list[float] = []
        self.mesh_status = "meshed"

    def mesh(self, *_args, cancel=None, **_kwargs):
        self.meshes.append(1)
        while not self.mesh_gate.wait(0.01) and not cancel.is_set():
            pass
        if self.mesh_status == "meshed":
            return meshed()
        return SnappyMeshExecution(status="refused", reasons=("checkMesh failed",), settings={}, limits={})

    def flow(self, admission, **kwargs):
        self.flows.append(admission.values.get("endTime", admission.values.get("end_time_s")))
        keep_last = kwargs["keep_last"]
        while not self.flow_gate.wait(0.01) and not kwargs["cancel"].is_set():
            if keep_last is not None and keep_last.is_set():
                break
        kept = bool(keep_last and keep_last.is_set())
        cancelled = kwargs["cancel"].is_set()
        return GenericFlowExecution(
            status="refused" if cancelled else "finished", reasons=("CANCELLED",) if cancelled else (),
            user_stopped_kept=kept, solver_mode=admission.values["solver_mode"], setup_digest=admission.setup_digest,
            settings={"values": dict(admission.values), "sources": dict(admission.sources)},
            postprocess_settings={"values": dict(kwargs["postprocess"].values),
                                  "sources": dict(kwargs["postprocess"].sources)},
            postprocess_setup_digest=kwargs["postprocess"].postprocess_setup_digest,
            mesh_run_id=kwargs["mesh_run_id"], candidate_digest=kwargs["current_candidate_digest"],
            mesh_setup_digest=kwargs["current_mesh_setup_digest"])


def _patch(set_attribute) -> Tools:
    tools = Tools()
    for module in (design_mesh, design_generic_cfd, case_runs):
        set_attribute(module, "read_host", lambda _root: HOST)
    set_attribute(case_runs, "run_snappy_mesh", tools.mesh)
    set_attribute(case_runs, "execute_generic_flow", tools.flow)
    return tools


class Part:
    def __init__(self, client: TestClient, slug: str) -> None:
        self.client = client
        self.project_id, self.base, self.component_id = _project(client, slug)
        _add_candidate(self.project_id, f"cand-{slug}", SPEC)
        _attach(client, self.base, self.project_id, self.component_id, "geometry", candidate_id=f"cand-{slug}")
        self.url = f"{self.base}/{self.component_id}"
        self.mapping = _mapping(client.get(f"{self.url}/cfd-mesh/faces").json())

    def body(self, request_id: str, *, end_time: float = 300, **fields) -> dict:
        revision = next(c for c in self.client.get(self.base).json() if c["id"] == self.component_id)["revision"]
        return {"request_id": request_id,
                "mesh_setup": {"mapping": self.mapping,
                               "settings": {"values": {"surfaceLevel": [2, 3]}, "sources": {"surfaceLevel": "user"}}},
                "flow": {"values": {"endTime": end_time}, "sources": {"endTime": "user"}},
                "expected_revision": revision, "expected_active_version_id": self.project_id, **fields}

    def start(self, body: dict) -> dict:
        response = self.client.post(f"{self.url}/fluid-starts", json=body)
        assert response.status_code == 202, response.text
        return response.json()

    def state(self, request_id: str | None = None) -> dict:
        params = {"request_id": request_id} if request_id else {}
        return self.client.get(f"{self.url}/fluid-starts/latest", params=params).json()

    def ended(self, request_id: str) -> dict:
        return wait_for(lambda: not (state := self.state(request_id))["active"] and state, 15)

    def stop(self, request_id: str, **body) -> dict:
        response = self.client.post(f"{self.url}/fluid-starts/{request_id}/stop", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def runs(self, kind: str) -> list[dict]:
        return self.client.get(f"{self.url}/{'cfd-mesh-runs' if kind == 'mesh' else 'generic-cfd-runs'}").json()


@pytest.fixture
def tools(monkeypatch) -> Tools:
    initialize_database()
    fake = _patch(monkeypatch.setattr)
    yield fake
    fake.mesh_gate.set()
    fake.flow_gate.set()
    wait_for(lambda: not case_runs._active and not case_runs._reserved, 15)


def _forget() -> None:
    """What a restart loses."""
    design_fluid_start._sequences.clear()
    design_fluid_start._latest.clear()


def test_one_start_one_mesh_one_flow_and_repeats_return_it(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-once")
        assert part.state() is None
        tools.mesh_gate.clear()
        body = part.body("request-1")
        first = part.start(body)
        assert first["active"] and first["step"] == "mesh" and first["flow_run_id"] is None
        assert first["requested"]["flow"] == body["flow"]
        # Double click, retry after a lost response, a remount with another identity: the active one.
        assert part.start(body)["mesh_run_id"] == first["mesh_run_id"]
        assert part.start(part.body("request-other", end_time=999))["request_id"] == "request-1"
        changed = client.post(f"{part.url}/fluid-starts", json=part.body("request-1", end_time=301))
        assert changed.status_code == 409 and changed.json()["detail"]["code"] == "fluid_request_mismatch"

        tools.mesh_gate.set()
        done = part.ended("request-1")
        assert done["flow_state"] == "finished" and done["failed_step"] is None and not done["continue_possible"]
        assert (tools.meshes, tools.flows) == ([1], [300])
        mesh, flow = part.runs("mesh")[0], part.runs("flow")[0]
        assert mesh["start_requests"][0]["flow"] == body["flow"]
        assert flow["request_id"] == "request-1" and flow["mesh_run_id"] == mesh["run_id"]
        assert flow["settings"]["sources"]["endTime"] == "user"

        # The same request again, also after a restart, is the ended runs; nothing new is started.
        assert part.start(body)["flow_run_id"] == done["flow_run_id"]
        _forget()
        assert part.start(body)["flow_run_id"] == done["flow_run_id"]
        assert part.state()["flow_run_id"] == done["flow_run_id"]
        assert (len(part.runs("mesh")), len(part.runs("flow"))) == (1, 1)

        # A deliberate rerun with a new identity is a new run, reusing the current mesh and its saved setup.
        saved_mesh = client.get(f"{part.url}/cfd-mesh/setup").json()
        rerun = part.start(part.body("request-2", source_run_id=done["flow_run_id"]))
        rerun = part.ended(rerun["request_id"])
        assert rerun["flow_run_id"] != done["flow_run_id"] and rerun["mesh_run_id"] == done["mesh_run_id"]
        assert client.get(f"{part.url}/cfd-mesh/setup").json()["updated_at"] == saved_mesh["updated_at"]
        records = {run["run_id"]: run for run in part.runs("flow")}
        assert records[rerun["flow_run_id"]]["started_from_run_id"] == done["flow_run_id"]
        assert records[rerun["flow_run_id"]]["setup_digest"] == records[done["flow_run_id"]]["setup_digest"]
        assert (len(part.runs("mesh")), len(tools.flows)) == (1, 2)


def test_the_origin_keeps_its_settings_and_post_process_edits_do_not_stale_the_solve(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-source")
        origin = part.start(part.body("request-1"))
        origin = part.ended(origin["request_id"])
        source = part.body("request-2", source_run_id=origin["flow_run_id"],
                           postprocess={"values": {"surfaces_enabled": False},
                                        "sources": {"surfaces_enabled": "user"}})
        post_only = part.ended(part.start(source)["request_id"])
        records = {run["run_id"]: run for run in part.runs("flow")}
        assert not records[origin["flow_run_id"]]["stale"]  # only the field export settings changed
        assert records[post_only["flow_run_id"]]["postprocess_settings"]["values"]["surfaces_enabled"] is False

        part.ended(part.start(part.body("request-3", end_time=400, source_run_id=origin["flow_run_id"]))["request_id"])
        records = {run["run_id"]: run for run in part.runs("flow")}
        assert records[origin["flow_run_id"]]["stale_reasons"] == ["setup_changed"]
        assert records[origin["flow_run_id"]]["settings"]["values"]["endTime"] == 300

        unknown = client.post(f"{part.url}/fluid-starts", json=part.body("request-4", source_run_id="0" * 32))
        assert unknown.status_code == 404


def test_refusals_name_the_failed_step_and_keep_the_evidence(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-refused")
        bad = part.body("request-setup")
        bad["mesh_setup"]["settings"] = {"values": {"surfaceLevel": [-1, 0]}, "sources": {"surfaceLevel": "user"}}
        refused = part.start(bad)
        assert refused["failed_step"] == "mesh_setup" and refused["reason"] and not refused["active"]
        assert part.runs("mesh") == []

        tools.mesh_status = "refused"
        failed = part.ended(part.start(part.body("request-mesh"))["request_id"])
        assert failed["failed_step"] == "mesh" and "checkMesh failed" in failed["reason"]
        assert failed["continue_possible"] and not failed["mesh_reusable"] and part.runs("flow") == []

        tools.mesh_status = "meshed"  # a failed mesh is not reused; an invalid flow value stops at its step
        invalid = part.ended(part.start(part.body("request-flow", end_time=-5))["request_id"])
        assert invalid["failed_step"] == "flow_setup" and invalid["mesh_state"] == "finished"
        assert len(tools.meshes) == 2 and part.runs("flow") == []

        _forget()  # after a restart: the values are shown, the flow has not started, one click continues
        after = part.state()
        assert after["request_id"] == "request-flow" and after["flow_run_id"] is None
        assert after["requested"]["flow"]["values"] == {"endTime": -5}
        assert after["continue_possible"] and after["mesh_reusable"]
        repaired = part.ended(part.start(part.body("request-repair"))["request_id"])
        assert repaired["flow_state"] == "finished" and repaired["mesh_run_id"] == invalid["mesh_run_id"]
        assert len(tools.meshes) == 2


def test_a_geometry_change_during_meshing_refuses_the_flow(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-stale")
        tools.mesh_gate.clear()
        part.start(part.body("request-1"))
        _add_candidate(part.project_id, "cand-changed", _changed())
        _attach(client, part.base, part.project_id, part.component_id, "geometry", candidate_id="cand-changed")
        tools.mesh_gate.set()
        state = part.ended("request-1")
        assert state["failed_step"] == "flow_setup" and state["code"] in {"mesh_setup_stale", "mesh_run_stale"}
        assert tools.flows == [] and not state["mesh_reusable"]


def test_user_edits_during_meshing_are_not_silently_overwritten(tools: Tools, monkeypatch) -> None:
    with TestClient(app) as client:
        # 1. Intervening post-process edit during meshing fails flow transition cleanly.
        part_pp = Part(client, "fluid-edit-pp")
        tools.mesh_gate.clear()
        part_pp.start(part_pp.body(
            "request-pp", end_time=300,
            postprocess={"values": {"surfaces_enabled": False}, "sources": {"surfaces_enabled": "user"}},
        ))
        wait_for(lambda: tools.meshes)
        rev = next(c for c in client.get(part_pp.base).json() if c["id"] == part_pp.component_id)["revision"]
        saved_pp = client.put(f"{part_pp.url}/generic-cfd-postprocess-setup", json={
            "settings": {"values": {"surfaces_enabled": True}, "sources": {"surfaces_enabled": "user"}},
            "expected_revision": rev,
            "expected_active_version_id": part_pp.project_id,
        })
        assert saved_pp.status_code == 200, saved_pp.text
        tools.mesh_gate.set()
        state_pp = part_pp.ended("request-pp")
        assert state_pp["failed_step"] == "flow_setup" and state_pp["code"] == "revision_changed"
        assert tools.flows == []
        current_pp = client.get(f"{part_pp.url}/generic-cfd-postprocess-setup").json()
        assert current_pp["settings"]["values"]["surfaces_enabled"] is True

        # 2. Intervening flow edit right after mesh completes (before flow transition writes) is preserved.
        part_flow = Part(client, "fluid-edit-flow")
        original_read = case_runs.read_mesh_run
        edit_done = False

        def _edit_before_transition(ws_id: str, comp_id: str, run_id: str) -> dict:
            nonlocal edit_done
            rec = original_read(ws_id, comp_id, run_id)
            if not edit_done and rec["state"] == "finished" and comp_id == part_flow.component_id:
                edit_done = True
                cur_rev = next(c for c in client.get(part_flow.base).json() if c["id"] == comp_id)["revision"]
                res = client.put(f"{part_flow.url}/generic-cfd-setup", json={
                    "mesh_run_id": run_id,
                    "settings": {"values": {"endTime": 555}, "sources": {"endTime": "user"}},
                    "expected_revision": cur_rev,
                    "expected_active_version_id": part_flow.project_id,
                })
                assert res.status_code == 200, res.text
            return rec

        monkeypatch.setattr(case_runs, "read_mesh_run", _edit_before_transition)
        state_flow = part_flow.ended(part_flow.start(part_flow.body("request-flow", end_time=300))["request_id"])
        assert edit_done
        assert state_flow["failed_step"] == "flow_setup" and state_flow["code"] == "revision_changed"
        assert tools.flows == []
        assert client.get(f"{part_flow.url}/generic-cfd-setup").json()["settings"]["values"]["endTime"] == 555

        # 3. Intervening post-process edit between flow save and post-process save is preserved.
        monkeypatch.setattr(case_runs, "read_mesh_run", original_read)
        part_mid = Part(client, "fluid-edit-mid")
        original_flow_save = design_generic_cfd.record_generic_cfd_setup
        mid_edit_done = False

        def _edit_after_flow_save(*args, **kwargs):
            nonlocal mid_edit_done
            res = original_flow_save(*args, **kwargs)
            if not mid_edit_done:
                mid_edit_done = True
                cur_rev = next(c for c in client.get(part_mid.base).json() if c["id"] == part_mid.component_id)["revision"]
                put_pp = client.put(f"{part_mid.url}/generic-cfd-postprocess-setup", json={
                    "settings": {"values": {"surfaces_enabled": True}, "sources": {"surfaces_enabled": "user"}},
                    "expected_revision": cur_rev,
                    "expected_active_version_id": part_mid.project_id,
                })
                assert put_pp.status_code == 200, put_pp.text
            return res

        monkeypatch.setattr(design_generic_cfd, "record_generic_cfd_setup", _edit_after_flow_save)
        state_mid = part_mid.ended(part_mid.start(part_mid.body(
            "request-mid", end_time=300,
            postprocess={"values": {"surfaces_enabled": False}, "sources": {"surfaces_enabled": "user"}},
        ))["request_id"])
        assert mid_edit_done
        assert state_mid["failed_step"] == "postprocess" and state_mid["code"] == "stale_component_revision"
        assert tools.flows == []
        assert client.get(f"{part_mid.url}/generic-cfd-postprocess-setup").json()["settings"]["values"]["surfaces_enabled"] is True


def test_older_current_checked_mesh_is_reused_after_twenty_newer_records(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-reuse-old")
        first = part.ended(part.start(part.body("request-1", end_time=300))["request_id"])
        good_mesh_id = first["mesh_run_id"]
        good_record = case_runs.read_mesh_run(part.project_id, part.component_id, good_mesh_id)
        assert len(tools.meshes) == 1

        # Add 25 newer failed, stopped, and stale mesh records so good_mesh_id falls past the UI cap of 20.
        comp_dir = case_runs._component_dir(part.project_id, part.component_id)
        for idx in range(25):
            run_id = f"{idx + 1:032x}"
            run_dir = comp_dir / run_id
            run_dir.mkdir(parents=True)
            queued_at = f"2099-01-{idx + 1:02d}T00:00:00Z"
            if idx % 3 == 0:
                rec = {"state": "failed", "mesh": {"status": "refused", "reasons": ["failed"]},
                       "setup_digest": good_record["setup_digest"], "candidate_digest": good_record["candidate_digest"]}
            elif idx % 3 == 1:
                rec = {"state": "stopped",
                       "setup_digest": good_record["setup_digest"], "candidate_digest": good_record["candidate_digest"]}
            else:
                rec = {"state": "finished", "mesh": {"status": "meshed"},
                       "setup_digest": "sha256:old", "candidate_digest": good_record["candidate_digest"]}
            case_runs._write(run_dir / "run.json", {
                "run_id": run_id, "component_id": part.component_id, "kind": "mesh",
                "queued_at": queued_at, **rec,
            })

        ui_runs = part.runs("mesh")
        assert len(ui_runs) == 20
        assert good_mesh_id not in {run["run_id"] for run in ui_runs}

        found = design_mesh.find_current_checked_mesh_run(part.project_id, part.project_id, part.component_id)
        assert found is not None and found["run_id"] == good_mesh_id

        second = part.ended(part.start(part.body("request-2", end_time=450))["request_id"])
        assert second["flow_state"] == "finished"
        assert second["mesh_run_id"] == good_mesh_id
        assert len(tools.meshes) == 1
        assert tools.flows == [300, 450]


@pytest.mark.parametrize("keep_last", [False, True])
def test_a_stop_during_meshing_prevents_the_flow(tools: Tools, keep_last: bool) -> None:
    with TestClient(app) as client:
        part = Part(client, f"fluid-stop-mesh-{int(keep_last)}")
        tools.mesh_gate.clear()
        part.start(part.body("request-1"))
        wait_for(lambda: tools.meshes)
        part.stop("request-1", keep_last_state=keep_last)  # a mesh has the hard stop only
        state = part.ended("request-1")
        assert state["mesh_state"] == "stopped" and state["stop_requested"] and state["failed_step"] is None
        assert tools.flows == [] and state["continue_possible"]
        assert part.runs("mesh")[0]["stop_mode"] == "discard"


def test_a_stop_at_the_moment_the_mesh_ends_prevents_the_flow(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-stop-between")
        tools.mesh_gate.clear()
        first = part.start(part.body("request-1"))
        with design_fluid_start._lock:  # the step to the flow waits here, the mesh being finished
            tools.mesh_gate.set()
            path = case_runs._run_dir(part.project_id, part.component_id, first["mesh_run_id"])
            wait_for(lambda: case_runs._read(path)["state"] == "finished")
            design_fluid_start.stop_component_fluid(part.project_id, part.project_id, part.component_id, "request-1")
        state = part.ended("request-1")
        time.sleep(0.2)
        assert state["mesh_state"] == "finished" and state["flow_run_id"] is None and state["stop_requested"]
        assert tools.flows == [] and state["mesh_reusable"]


def test_a_stop_sent_while_the_flow_starts_stops_that_flow(tools: Tools, monkeypatch) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-stop-step")
        stepping, release = threading.Event(), threading.Event()
        original = design_generic_cfd.start_saved_generic_cfd_run

        def held_start(*args, **kwargs):
            stepping.set()
            release.wait(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(design_generic_cfd, "start_saved_generic_cfd_run", held_start)
        tools.flow_gate.clear()
        part.start(part.body("request-1"))
        assert stepping.wait(10)
        stopped: list = []
        stopper = threading.Thread(target=lambda: stopped.append(design_fluid_start.stop_component_fluid(
            part.project_id, part.project_id, part.component_id, "request-1")))
        stopper.start()
        time.sleep(0.1)
        assert stopped == []  # serialised with the step
        release.set()
        stopper.join(10)
        state = part.ended("request-1")
        assert stopped and state["flow_state"] == "stopped" and state["failed_step"] is None


@pytest.mark.parametrize("keep_last", [False, True])
def test_a_stop_during_the_flow_keeps_today_s_choices(tools: Tools, keep_last: bool) -> None:
    with TestClient(app) as client:
        part = Part(client, f"fluid-stop-flow-{int(keep_last)}")
        tools.flow_gate.clear()
        part.start(part.body("request-1"))
        wait_for(lambda: tools.flows)
        part.stop("request-1", keep_last_state=keep_last)
        state = part.ended("request-1")
        record = part.runs("flow")[0]
        if keep_last:
            assert state["flow_state"] == "finished" and record["user_stopped_kept"]
            assert record["residual_converged"] is False
        else:
            assert state["flow_state"] == "stopped"
        assert part.stop("request-1")["flow_state"] == state["flow_state"]  # a late stop reports the outcome


def test_two_phase_keep_last_stop_is_refused_and_hard_stop_works(tools: Tools) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-tp-stop")
        tools.flow_gate.clear()
        body = part.body("request-tp-stop")
        body["flow"] = {"values": {"solver_mode": "twoPhaseEulerFoam"}, "sources": {"solver_mode": "user"}}
        started = part.start(body)
        assert started["active"], started
        wait_for(lambda: tools.flows, 10)
        refused = client.post(
            f"{part.url}/fluid-starts/request-tp-stop/stop",
            json={"keep_last_state": True},
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "cfd_keep_last_unsupported"
        part.stop("request-tp-stop", keep_last_state=False)
        state = part.ended("request-tp-stop")
        assert state["flow_state"] == "stopped"


def fluid_backend() -> None:
    """The other process of the restart test: a start whose mesh never ends, then wait to be killed."""
    initialize_database()
    tools = _patch(setattr)
    tools.mesh_gate.clear()
    with TestClient(app) as client:
        part = Part(client, "fluid-killed")
        state = part.start(part.body(
            "request-1", end_time=350,
            postprocess={"values": {"surfaces_enabled": False}, "sources": {"surfaces_enabled": "user"}},
        ))
        wait_for(lambda: tools.meshes)
        print(json.dumps({"project_id": part.project_id, "base": part.base, "component_id": part.component_id,
                          "mesh_run_id": state["mesh_run_id"]}), flush=True)
        time.sleep(120)


def test_a_backend_killed_during_meshing_keeps_the_values_for_continue(monkeypatch, tmp_path) -> None:
    other, info = spawn("fluid", tmp_path)
    kill(other)
    tools = _patch(monkeypatch.setattr)
    url = f"{info['base']}/{info['component_id']}/fluid-starts"
    with TestClient(app) as client:
        state = client.get(f"{url}/latest").json()
        assert state["mesh_run_id"] == info["mesh_run_id"] and state["mesh_state"] == "interrupted"
        assert state["requested"]["flow"]["values"] == {"endTime": 350}
        assert state["requested"]["postprocess"] == {
            "values": {"surfaces_enabled": False},
            "sources": {"surfaces_enabled": "user"},
        }
        assert state["flow_run_id"] is None and state["failed_step"] == "mesh" and state["continue_possible"]
        mapping = client.get(f"{info['base']}/{info['component_id']}/cfd-mesh/setup").json()
        revision = next(c for c in client.get(info["base"]).json() if c["id"] == info["component_id"])["revision"]
        response = client.post(url, json={
            "request_id": "request-continue",
            "mesh_setup": {"mapping": mapping["mapping"], "settings": {
                "values": mapping["settings"]["values"], "sources": mapping["settings"]["sources"]}},
            "flow": state["requested"]["flow"],
            "postprocess": state["requested"]["postprocess"],
            "expected_revision": revision,
            "expected_active_version_id": info["project_id"]})
        assert response.status_code == 202, response.text
        done = wait_for(lambda: not (now := client.get(f"{url}/latest").json())["active"] and now, 15)
        assert done["flow_state"] == "finished" and tools.flows == [350]
        saved_pp = client.get(f"{info['base']}/{info['component_id']}/generic-cfd-postprocess-setup").json()
        assert saved_pp["settings"]["values"]["surfaces_enabled"] is False


def _saved(part: Part) -> tuple:
    """Everything a start can write: the component revision, the three saved setups and the run files."""
    revision = next(c for c in part.client.get(part.base).json() if c["id"] == part.component_id)["revision"]
    setups = [part.client.get(f"{part.url}/{name}").json()
              for name in ("cfd-mesh/setup", "generic-cfd-setup", "generic-cfd-postprocess-setup")]
    root = case_runs._component_dir(part.project_id, part.component_id)
    files = {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    return revision, setups, files


def _edited(part: Part, request_id: str) -> dict:
    """A start that would change the mesh, flow and post-process setups if it were admitted."""
    body = part.body(request_id, end_time=777,
                     postprocess={"values": {"surfaces_enabled": False}, "sources": {"surfaces_enabled": "user"}})
    body["mesh_setup"]["settings"]["values"]["surfaceLevel"] = [3, 4]
    return body


def _refused(part: Part, body: dict, status: int, code: str) -> None:
    before = _saved(part)
    response = part.client.post(f"{part.url}/fluid-starts", json=body)
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text
    assert _saved(part) == before


@pytest.mark.parametrize("kind", ["mesh", "flow"])
def test_a_start_over_a_run_of_the_separate_routes_changes_nothing(tools: Tools, kind: str) -> None:
    with TestClient(app) as client:
        part, other = Part(client, f"fluid-over-{kind}"), Part(client, f"fluid-beside-{kind}")
        part.ended(part.start(part.body("request-1"))["request_id"])
        gate = tools.mesh_gate if kind == "mesh" else tools.flow_gate
        gate.clear()
        path = "cfd-mesh-runs" if kind == "mesh" else "generic-cfd-runs"
        running = client.post(f"{part.url}/{path}")
        assert running.status_code == 202, running.text
        wait_for(lambda: part.runs(kind)[0]["state"] == "running")
        _refused(part, _edited(part, "request-2"), 409, "cfd_run_active")
        _refused(other, _edited(other, "request-3"), 429, "cfd_run_capacity")
        assert part.state()["request_id"] == "request-1" and part.state("request-2") is None
        gate.set()
        wait_for(lambda: not case_runs._active)
        assert next(r for r in part.runs(kind) if r["run_id"] == running.json()["run_id"])["state"] == "finished"
        # the refused identity was not used up
        assert part.ended(part.start(_edited(part, "request-2"))["request_id"])["flow_state"] == "finished"


@pytest.mark.parametrize("mesh_first", [True, False])
def test_the_slot_is_kept_while_a_start_saves_and_steps_to_the_flow(
    tools: Tools, monkeypatch, mesh_first: bool
) -> None:
    with TestClient(app) as client:
        part = Part(client, f"fluid-slot-{int(mesh_first)}")
        part.ended(part.start(part.body("request-1"))["request_id"])
        other_route: list = []
        original = design_generic_cfd.record_generic_cfd_setup

        def intrude(*args, **kwargs):  # the mesh is there and finished, the flow not yet started
            thread = threading.Thread(target=lambda: other_route.extend(
                client.post(f"{part.url}/{path}") for path in ("cfd-mesh-runs", "generic-cfd-runs")))
            thread.start()
            thread.join(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(design_generic_cfd, "record_generic_cfd_setup", intrude)
        # a changed mesh steps to the flow on the worker; an unchanged one inside the request
        body = _edited(part, "request-2") if mesh_first else part.body("request-2", end_time=400)
        state = part.ended(part.start(body)["request_id"])
        assert state["failed_step"] is None and state["flow_state"] == "finished"
        # with a changed mesh the flow route already finds its saved setup stale; neither route gets a run
        refusals = ["cfd_run_active", "generic_cfd_setup_stale" if mesh_first else "cfd_run_active"]
        assert [(r.status_code, r.json()["detail"]["code"]) for r in other_route] == [(409, c) for c in refusals]
        assert (len(part.runs("mesh")), len(part.runs("flow"))) == (2 if mesh_first else 1, 2)


def test_a_route_start_while_the_mesh_setup_is_saved_is_refused(tools: Tools, monkeypatch) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-saving")
        part.ended(part.start(part.body("request-1"))["request_id"])
        original = design_mesh.record_mesh_setup
        other_route: list = []

        def intrude(*args, **kwargs):
            thread = threading.Thread(target=lambda: other_route.append(client.post(f"{part.url}/cfd-mesh-runs")))
            thread.start()
            thread.join(10)
            return original(*args, **kwargs)

        monkeypatch.setattr(design_mesh, "record_mesh_setup", intrude)
        assert part.ended(part.start(_edited(part, "request-2"))["request_id"])["flow_state"] == "finished"
        assert [r.status_code for r in other_route] == [409]


def test_a_mesh_that_cannot_be_closed_does_not_keep_the_reservation(tools: Tools, monkeypatch) -> None:
    with TestClient(app) as client:
        part = Part(client, "fluid-survivor")
        monkeypatch.setattr(case_runs.run_ownership, "stop", lambda _path: False)
        monkeypatch.setattr(case_runs.run_ownership, "is_held", lambda _path: True)
        monkeypatch.setattr(case_runs.run_ownership, "holders", lambda _path: [4242])
        part.start(part.body("request-1"))
        wait_for(lambda: not case_runs._active and not case_runs._reserved)
        state = part.state("request-1")
        assert state["active"] and state["holder_pids"] == [4242] and tools.flows == []
        other = Part(client, "fluid-survivor-beside")
        before = _saved(part)  # the sequence is still the active one; another component finds the slot taken
        assert part.start(_edited(part, "request-2"))["request_id"] == "request-1" and _saved(part) == before
        _refused(other, _edited(other, "request-3"), 429, "cfd_run_capacity")
        monkeypatch.setattr(case_runs.run_ownership, "is_held", lambda _path: False)
        state = part.ended("request-1")
        assert state["mesh_state"] == "interrupted" and state["failed_step"] == "mesh"


def fluid_contender() -> None:
    """One of several backends that send the same kind of start at once; holds its mesh until told to end."""
    initialize_database()
    tools = _patch(setattr)
    tools.mesh_gate.clear()
    target = json.loads(sys.stdin.readline())
    with TestClient(app) as client:
        print("ready", flush=True)
        sys.stdin.readline()
        response = client.post(f"{target['url']}/fluid-starts", json=target["body"])
        detail = response.json().get("detail") or {}
        print(json.dumps({"status": response.status_code, "code": detail.get("code")}), flush=True)
        sys.stdin.readline()
        tools.mesh_gate.set()
        wait_for(lambda: not case_runs._active and not case_runs._reserved, 120)


def _contender(tmp_path, target: dict) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, "-m", "tests.cfd_backend_518", "contend", str(tmp_path)], cwd=BACKEND,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                               env=os.environ.copy())
    _tell(process, json.dumps(target))
    return process


def _tell(process: subprocess.Popen, line: str = "") -> None:
    process.stdin.write(line + "\n")
    process.stdin.flush()


@pytest.mark.parametrize("owner", ["another_backend", "nobody_yet"])
def test_backends_that_start_at_once_admit_one_and_the_others_change_nothing(
    tools: Tools, tmp_path, owner: str
) -> None:
    with TestClient(app) as client:
        part = Part(client, f"fluid-contended-{owner.replace('_', '-')}")
        body = _edited(part, "request-1")
        before = _saved(part)
        if owner == "another_backend":  # this process holds the runs: every other backend is refused
            case_runs.require_owner()
        else:  # this process lets go of the runs, so that the contenders race for them
            os.close(run_ownership._owner[1])
            run_ownership._owner, case_runs._recovered_root = None, None
        others: list[subprocess.Popen] = []
        try:
            for index in range(3):  # one startup at a time: only the starts race, not the schema initialisation
                others.append(_contender(tmp_path, {"url": part.url, "body": {**body, "request_id": f"request-{index}"}}))
                assert others[-1].stdout.readline() == "ready\n"
            for process in others:
                _tell(process)
            answers = [json.loads(process.stdout.readline()) for process in others]
            admitted = [answer for answer in answers if answer["status"] == 202]
            assert len(admitted) == (1 if owner == "nobody_yet" else 0), answers
            assert all(a == {"status": 409, "code": "cfd_runs_owned_elsewhere"} for a in answers if a not in admitted)
            after = _saved(part)
            if admitted:  # one mesh setup save and one mesh run, from the admitted backend alone
                assert after[0] == before[0] + 1 and len(part.runs("mesh")) == 1
            else:
                assert after == before
            for process in others:
                _tell(process)
                assert process.wait(180) == 0  # the admitted one still runs its mesh and flow
        finally:
            for process in others:
                if process.poll() is None:
                    kill(process)
