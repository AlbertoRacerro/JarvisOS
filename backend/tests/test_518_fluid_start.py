"""Spec 518: one start saves the setups, makes or reuses a checked mesh and starts one flow; Stop and retries."""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import GenericFlowExecution
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.workspaces import design_fluid_start, design_generic_cfd, design_mesh
from tests.cfd_backend_518 import kill, meshed, spawn, wait_for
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
        self.flows.append(admission.values["endTime"])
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
    wait_for(lambda: not case_runs._active, 15)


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


def fluid_backend() -> None:
    """The other process of the restart test: a start whose mesh never ends, then wait to be killed."""
    initialize_database()
    tools = _patch(setattr)
    tools.mesh_gate.clear()
    with TestClient(app) as client:
        part = Part(client, "fluid-killed")
        state = part.start(part.body("request-1", end_time=350))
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
        assert state["flow_run_id"] is None and state["failed_step"] == "mesh" and state["continue_possible"]
        mapping = client.get(f"{info['base']}/{info['component_id']}/cfd-mesh/setup").json()
        revision = next(c for c in client.get(info["base"]).json() if c["id"] == info["component_id"])["revision"]
        response = client.post(url, json={
            "request_id": "request-continue",
            "mesh_setup": {"mapping": mapping["mapping"], "settings": {
                "values": mapping["settings"]["values"], "sources": mapping["settings"]["sources"]}},
            "flow": state["requested"]["flow"], "expected_revision": revision,
            "expected_active_version_id": info["project_id"]})
        assert response.status_code == 202, response.text
        done = wait_for(lambda: not (now := client.get(f"{url}/latest").json())["active"] and now, 15)
        assert done["flow_state"] == "finished" and tools.flows == [350]
