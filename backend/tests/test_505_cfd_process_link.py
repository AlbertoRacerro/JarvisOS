"""Spec 505: a CFD pressure drop linked to a Process valve. Fixture runs only, no solver."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import GenericFlowExecution
from app.modules.process_stack import (
    cfd_binding,
    draft,
    draft_compiler,
    dynamic_engine,
    dynamic_jobs,
    editor,
    mixed,
    mixed_runtime,
)
from app.modules.process_stack.draft_models import PROPERTY_PACKAGES, PatchRequest
from app.modules.workspaces import design_generic_cfd
from tests.test_216_component_reduced_models import _project
from tests.test_491_design_generic_cfd import (
    _host,  # noqa: F401 - autouse host readings for the real mesh setup below
    _put_generic_setup,
    _setup_component_with_mesh,
    _wait,
)
from tests.test_process_draft_155 import _FakeDwsim
from tests.test_process_mixed_168 import _fake_light

MESH_RUN = "a" * 32
RUN = "b" * 32
NEWER = "c" * 32
# Computed by unmodified master at 8e1bff41768cda1437546c3b5fcde030e3279da6, before any spec 505 change.
LEGACY_FINGERPRINTS = {
    ("valve", "result"): "sha256:6e73044614148d10d438025c8d1f4feab00fcce6281a589f31b2b77f20f78f8d",
    ("valve", "mixed"): "sha256:6c9145f4b3b349ff1cb378386b5a86ed0c5af30fb170b074c662cbe1d12a0b5c",
    ("mixed", "result"): "sha256:26ae6148d2909f6a9072743474293ea6db4ee605a8bc085cd44f056b61bb2557",
    ("mixed", "mixed"): "sha256:a3f241c5e0fde242bb42d22dea4983d788978befd544b482f331678409201e67",
}


def q(value: float, unit: str) -> dict[str, Any]:
    return {"value": value, "unit": unit}


TRAIN: list[dict[str, Any]] = [
    {"op": "set_thermo", "compounds": ["Water"], "property_package": PROPERTY_PACKAGES[0]},
    {"op": "add_stream", "id": "feed", "tag": "Feed", "x": 0, "y": 0},
    {"op": "add_unit", "id": "v1", "type": "Valve", "tag": "V1", "x": 100, "y": 0},
    {"op": "add_stream", "id": "out", "tag": "Out", "x": 200, "y": 0},
    {"op": "connect", "stream": "feed", "unit": "v1", "end": "target", "port": 0},
    {"op": "connect", "stream": "out", "unit": "v1", "end": "source", "port": 0},
    {"op": "set_stream_spec", "stream": "feed", "temperature": q(25, "degC"), "pressure": q(3, "bar"),
     "mass_flow": q(3600, "kg/h"), "composition": {"Water": 1.0}},
    {"op": "set_unit_params", "unit": "v1", "mode": "pressure_drop"},
]
SEPARATOR: list[dict[str, Any]] = [
    {"op": "add_unit", "id": "sep", "type": "SpecifiedSeparator", "tag": "SEP1", "x": 300, "y": 0},
    {"op": "connect", "stream": "out", "unit": "sep", "end": "target", "port": 0},
]
MIXED_EXTRA: list[dict[str, Any]] = [
    *SEPARATOR,
    {"op": "set_stream_culture", "stream": "feed", "culture": {"biomass": q(1, "g/L"), "salinity": q(30, "g/kg")}},
    {"op": "add_stream", "id": "conc", "tag": "Conc", "x": 400, "y": 0},
    {"op": "add_stream", "id": "clar", "tag": "Clar", "x": 400, "y": 100},
    {"op": "connect", "stream": "conc", "unit": "sep", "end": "source", "port": 0},
    {"op": "connect", "stream": "clar", "unit": "sep", "end": "source", "port": 1},
]


def _fixture_run(component_id: str, run_id: str = RUN, **over: Any) -> dict[str, Any]:
    """The fields ``case_runs`` writes for a finished generic flow run."""
    record: dict[str, Any] = {
        "run_id": run_id, "component_id": component_id, "kind": "generic_flow", "state": "finished",
        "status": "finished", "solver_mode": "simpleFoam", "source": "user", "qualifies_publication": False,
        "settings": {
            "values": {"solver_mode": "simpleFoam", "inlet_spec": "volumetric_flow_rate",
                       "volumetric_flow_rate_m3_s": 0.001, "rho_ref": 1000.0, "nu": 1e-06, "endTime": 500},
            "sources": {"solver_mode": "default", "inlet_spec": "chat", "volumetric_flow_rate_m3_s": "user",
                        "rho_ref": "default", "nu": "local_model", "endTime": "user"},
        },
        "setup_digest": "setup-1", "mesh_run_id": MESH_RUN, "candidate_digest": "cand-1",
        "mesh_setup_digest": "mesh-1", "tool_versions": {"openfoam_simplefoam": "v2412"},
        "queued_at": "2026-01-01T10:00:00Z", "finished_at": "2026-01-01T10:05:00Z", "residual_converged": True,
        "final_time": "500", "events": 3, "events_truncated": False,
        "observables": {"pressure_drop_pa": 1234.5, "pressure_drop_kind": "static_delta_p",
                        "mass_imbalance_rel": 0.002, "mass_flow_in_kg_s": 1.0},
        "observable_errors": [],
        "coverage": {"state": "known", "entries": [
            {"id": "solved_domain", "status": "covered", "affected_outputs": []},
            {"id": "unmodelled.wall_roughness", "status": "skipped", "affected_outputs": ["pressure_drop_pa"]},
            {"id": "unmodelled.radiation", "status": "skipped", "affected_outputs": ["wall_heat_rate_w"]},
        ]},
    }
    for key, value in over.items():
        if isinstance(value, dict) and key in {"observables", "settings"}:
            record[key] = {**record[key], **value}
        else:
            record[key] = value
    return record


class Env:
    def __init__(self, client: TestClient, project_id: str, component_id: str, current: dict[str, Any]) -> None:
        self.client, self.project_id, self.component_id, self.current = client, project_id, component_id, current
        self.base = f"/workspaces/{project_id}/process/drafts"
        created = client.post(self.base, json={"name": "linked"}).json()
        self.draft_id, self.revision = created["draft_id"], created["revision"]

    def run_path(self, run_id: str = RUN) -> Path:
        return (build_paths().workspaces_dir / self.project_id / "design_cfd_runs" / self.component_id / run_id
                / "run.json")

    def write_run(self, run_id: str = RUN, **over: Any) -> None:
        path = self.run_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_fixture_run(self.component_id, run_id, **over)), encoding="utf-8")

    def get(self) -> dict[str, Any]:
        response = self.client.get(f"{self.base}/{self.draft_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        self.revision = body["revision"]
        return body

    def patch(self, *ops: dict[str, Any], status: int = 200) -> dict[str, Any]:
        response = self.client.post(f"{self.base}/{self.draft_id}/patch",
                                    json={"expected_revision": self.revision, "ops": list(ops)})
        assert response.status_code == status, response.text
        body = response.json()
        if status == 200:
            self.revision = body["revision"]
        return body

    def bind(self, status: int = 200, **over: Any) -> dict[str, Any]:
        response = self.client.post(f"{self.base}/{self.draft_id}/cfd-bindings", json={
            "expected_revision": self.revision, "unit_id": "v1", "param_key": "pressure_drop",
            "component_id": self.component_id, "run_id": RUN, **over})
        assert response.status_code == status, response.text
        body = response.json()
        if status == 200:
            self.revision = body["revision"]
        return body

    def refused(self, code: str, **over: Any) -> dict[str, Any]:
        """The bind is refused with exactly ``code`` and nothing is written."""
        before = self.document()
        response = self.client.post(f"{self.base}/{self.draft_id}/cfd-bindings", json={
            "expected_revision": self.revision, "unit_id": "v1", "param_key": "pressure_drop",
            "component_id": self.component_id, "run_id": RUN, **over})
        assert response.status_code >= 400, response.text
        assert response.json()["detail"]["code"] == code, response.text
        assert self.document() == before and self.get()["revision"] == before[0]
        return response.json()["detail"]

    def document(self) -> tuple[str, dict[str, Any]]:
        directory = draft.draft_dir(self.project_id, self.draft_id)
        head = draft._head(directory)
        return head["revision"], draft.load_revision(directory, head["revision"])["document"]

    def write_document(self, document: dict[str, Any]) -> None:
        directory = draft.draft_dir(self.project_id, self.draft_id)
        draft._write_revision(directory, document, parent=self.revision, actor="test", ops=[])
        self.get()

    def view(self) -> dict[str, Any]:
        (view,) = self.get()["cfd_bindings"]
        return view

    def codes(self) -> list[str]:
        return [reason["code"] for reason in self.view()["reasons"]]

    def fingerprints(self) -> tuple[str, str]:
        document = self.document()[1]
        return (mixed.fingerprint(document, mixed.partition(document), self.project_id),
                draft_compiler.result_fingerprint(document, dwsim_version="10.2.9", mcp_sha256="a" * 64,
                                                  workspace_id=self.project_id))

    def solve_code(self, monkeypatch: pytest.MonkeyPatch) -> str:
        monkeypatch.setattr(editor, "_client", lambda: pytest.fail("a refused solve must not reach DWSIM"))
        response = self.client.post(f"{self.base}/{self.draft_id}/revisions/{self.revision}/run")
        assert response.status_code == 409, response.text
        return response.json()["detail"]["code"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    initialize_database()
    current = {"candidate_digest": "cand-1", "geometry_error": None, "mesh_setup_digest": "mesh-1",
               "setup_digest": "setup-1", "mesh_run_id": MESH_RUN}
    real = design_generic_cfd._generic_run_context

    def fake(project_id: str, version_id: str, component_id: str) -> tuple[str, dict[str, Any]]:
        workspace_id, _ = real(project_id, version_id, component_id)  # keeps the real existence checks
        return workspace_id, dict(current)

    monkeypatch.setattr(design_generic_cfd, "_generic_run_context", fake)
    with TestClient(app) as client:
        project_id, _base, component_id = _project(client, "cfd-link")
        built = Env(client, project_id, component_id, current)
        built.patch(*TRAIN)
        built.write_run()
        yield built


def _solve(env: Env, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(editor, "_client", lambda: (_FakeDwsim(), "a" * 64, "10.2.9"))
    monkeypatch.setattr(draft_compiler, "_mass_balance", lambda *_args: (0.0, {"Feed": 1.0}))
    monkeypatch.setattr(mixed_runtime, "_light", _fake_light)  # DWSIM segments of a mixed solve
    monkeypatch.setattr(mixed_runtime, "_full", _fake_light)
    response = env.client.post(f"{env.base}/{env.draft_id}/revisions/{env.revision}/run")
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- criteria 1, 2, 8, 10


def test_round_trip_stores_exact_value_and_every_binding_field(env: Env) -> None:
    env.bind()
    revision, document = env.document()
    unit = document["objects"]["v1"]
    binding = unit["cfd_bindings"]["pressure_drop"]
    assert unit["params"]["pressure_drop"] == {
        "si": 1234.5, "value": 1234.5, "unit": "Pa",
        "source": {"kind": "result", "ref_id": binding["binding_id"], "label": "CFD result (unvalidated)"}}
    fixture = _fixture_run(env.component_id)
    expected = {
        "schema_version": "cfd_observable_binding_v1",
        "binding_id": cfd_binding._sha([env.component_id, RUN, "v1", "pressure_drop"]),
        "unit_id": "v1", "param_key": "pressure_drop", "observable": "pressure_drop_pa",
        "observable_kind": "static_delta_p", "value_si": 1234.5, "unit": "Pa", "project_id": env.project_id,
        "version_id": env.project_id, "component_id": env.component_id, "run_id": RUN, "mesh_run_id": MESH_RUN,
        "candidate_digest": "cand-1", "mesh_setup_digest": "mesh-1", "setup_digest": "setup-1",
        "solver_mode": "simpleFoam", "tool_versions": fixture["tool_versions"], "final_time": "500",
        "settings": fixture["settings"],
        "inlet": {"inlet_spec": "volumetric_flow_rate", "volumetric_flow_rate_m3_s": 0.001,
                  "mass_flow_in_kg_s": 1.0, "volumetric_flow_m3_s": 0.001},
        "rho_ref": 1000.0, "nu": 1e-06, "skipped_effects": [fixture["coverage"]["entries"][1]],
        "coverage_sha256": cfd_binding._sha(fixture["coverage"]), "events": {"count": 3, "truncated": False},
        "created_by": "user", "supersedes": None,
    }
    assert {key: binding[key] for key in expected} == expected
    assert set(binding) == set(expected) | {"gates", "created_at", "binding_digest"}
    assert all(gate["passed"] for gate in binding["gates"])
    assert {gate["gate"]: gate["value"] for gate in binding["gates"]} == {
        "run_state": "finished", "execution_status": "finished", "solver_mode": "simpleFoam",
        "pressure_drop_kind": "static_delta_p", "residual_converged": True, "observable_present": 1234.5,
        "observable_finite": 1234.5, "observable_errors": [], "mass_imbalance_rel": 0.002,
        "coverage_present": True, "non_negative": 1234.5}
    assert binding["binding_digest"] == cfd_binding._sha(
        {key: value for key, value in binding.items() if key != "binding_digest"})
    # No run manifest, coverage manifest or event stream is copied into the record.
    assert not {"coverage", "observables", "iterations", "files", "tool_runs"} & set(binding)
    assert len(json.dumps(binding)) < 6000
    assert env.document() == (revision, document)


def test_provenance_view_matches_the_run_and_is_labelled_unvalidated(env: Env) -> None:
    env.bind()
    view = env.view()
    fixture = _fixture_run(env.component_id)
    assert view["run_id"] == RUN and view["value_si"] == 1234.5 and view["unit_tag"] == "V1"
    assert view["settings"] == fixture["settings"]
    assert view["skipped_effects"] == [fixture["coverage"]["entries"][1]]
    assert view["gates"] == env.document()[1]["objects"]["v1"]["cfd_bindings"]["pressure_drop"]["gates"]
    assert view["run"]["coverage"] == fixture["coverage"] and view["run"]["observable_errors"] == []
    run_link = (f"/workspaces/{env.project_id}/design-versions/{env.project_id}/components/{env.component_id}"
                f"/generic-cfd-runs/{RUN}")
    assert view["links"] == {"run": run_link, "events": f"{run_link}/events"}
    assert env.client.get(view["links"]["run"]).json()["run_id"] == RUN
    assert env.client.get(view["links"]["events"]).status_code == 200
    assert (view["status"], view["label"], view["reasons"]) == ("current", "unvalidated", [])
    assert view["operating_point"]["status"] == "not_checked"


def test_projection_without_binding_has_no_binding_key(env: Env) -> None:
    assert "cfd_bindings" not in env.get()


@pytest.mark.parametrize(("flow", "status"), [(0.001, "within_range"), (0.00109, "within_range"),
                                             (0.0012, "mismatch"), (None, "not_checked")])
def test_operating_point_warns_above_ten_percent_and_never_guesses(env: Env, flow: float | None,
                                                                   status: str) -> None:
    env.bind()
    display = {} if flow is None else {"volumetric_flow": {"value": flow * 3600, "unit": "m3/h"}}
    draft.record_run(draft.draft_dir(env.project_id, env.draft_id), {
        "run_id": "d" * 32, "action": "run", "status": "completed", "draft_revision": env.revision,
        "started_at": "2026-01-02T00:00:00+00:00", "outcome": {"state": "converged"},
        "streams": {"Feed": {"display": display}}, "units": {}})
    body = env.get()
    point = body["cfd_bindings"][0]["operating_point"]
    assert point["status"] == status and point["cfd_volumetric_flow_m3_s"] == 0.001
    warnings = [item for item in body["findings"] if item["code"] == "CFD_BINDING_OPERATING_POINT_MISMATCH"]
    assert [item["severity"] for item in warnings] == (["warning"] if status == "mismatch" else [])
    if status == "mismatch":
        assert point["process_volumetric_flow_m3_s"] == pytest.approx(flow)
        assert "0.0012" in warnings[0]["message"] and "0.001 " in warnings[0]["message"]
        assert body["results"]["state"] == "current"  # non-blocking


# ---------------------------------------------------------------- criteria 3, 5


@pytest.mark.parametrize(("change", "reason"), [
    ({"candidate_digest": "cand-2"}, "geometry_changed"),
    ({"candidate_digest": None, "geometry_error": "geometry_missing"}, "geometry_missing"),
    ({"mesh_setup_digest": "mesh-2"}, "mesh_setup_changed"),
    ({"setup_digest": "setup-2"}, "setup_changed"),
    ({"mesh_run_id": "e" * 32}, "mesh_run_changed"),
])
def test_each_currency_change_stales_blocks_and_restores(env: Env, monkeypatch: pytest.MonkeyPatch,
                                                         change: dict[str, Any], reason: str) -> None:
    env.bind()
    stored, prints = env.document(), env.fingerprints()
    original = dict(env.current)
    job = {"identity": {"content_digest": draft.current_digest(env.project_id, env.draft_id)}}
    assert dynamic_jobs._current(env.project_id, env.draft_id, job) is True
    env.current.update(change)
    view = env.view()
    assert view["status"] == "stale" and view["stale_reasons"] == [reason] and view["value_si"] == 1234.5
    assert [item["code"] for item in view["reasons"]] == ["CFD_BINDING_STALE"]
    assert any(item["code"] == "CFD_BINDING_STALE" and item["severity"] == "blocker" for item in env.get()["findings"])
    assert env.solve_code(monkeypatch) == "CFD_BINDING_STALE"
    assert env.client.post(f"{env.base}/{env.draft_id}/solves",
                           json={"revision": env.revision}).json()["detail"]["code"] == "CFD_BINDING_STALE"
    with pytest.raises(dynamic_engine.DynamicError) as refused:
        dynamic_engine.prepare(env.project_id, env.draft_id, "any")
    assert refused.value.code == "CFD_BINDING_STALE"
    assert dynamic_jobs._current(env.project_id, env.draft_id, job) is False
    assert all(a != b for a, b in zip(env.fingerprints(), prints, strict=True))
    assert env.document() == stored
    assert "check_state" not in stored[1]["objects"]["v1"]["params"]["pressure_drop"]["source"]
    env.current.update(original)
    assert env.view()["status"] == "current" and env.fingerprints() == prints


@pytest.mark.parametrize("over", [
    None,
    {"state": "failed"},
    {"observables": {"pressure_drop_pa": 1235.0}},
    {"setup_digest": "setup-9"},
    {"settings": {"sources": {}}},
    {"tool_versions": {"openfoam_simplefoam": "v9"}},
])
def test_a_changed_or_missing_run_reports_run_changed(env: Env, monkeypatch: pytest.MonkeyPatch,
                                                      over: dict[str, Any] | None) -> None:
    env.bind()
    stored = env.document()
    if over is None:
        env.run_path().unlink()
    else:
        env.write_run(**over)
    assert env.codes()[0] == "CFD_BINDING_RUN_CHANGED"
    assert env.solve_code(monkeypatch) == "CFD_BINDING_RUN_CHANGED"
    assert env.document() == stored
    env.write_run()
    assert env.codes() == []


@pytest.mark.parametrize("over", [
    {"observables": []}, {"settings": []}, {"coverage": []}, {"coverage": {"entries": ["x"]}}, {"state": None},
    {"coverage": {"entries": [{"status": "skipped", "affected_outputs": None}]}}, b"\xff\xfe"])
def test_a_malformed_run_file_never_makes_the_draft_unreadable(env: Env, over: dict[str, Any] | bytes) -> None:
    env.bind()
    for run_id in (NEWER, RUN):  # as just another run of the component, then as the linked one
        env.run_path(run_id).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(over, bytes):
            env.run_path(run_id).write_bytes(over)
        else:
            path = env.run_path(run_id)
            path.write_text(json.dumps({**_fixture_run(env.component_id, run_id), **over}), encoding="utf-8")
        codes = env.codes()
        assert codes == ([] if run_id == NEWER else ["CFD_BINDING_RUN_CHANGED"])
        assert env.client.get(f"{env.base}/{env.draft_id}/cfd-bindings/eligible-runs").status_code == 200


@pytest.mark.parametrize("tamper", ["digest", "value", "param", "source", "copied_unit"])
def test_tampering_reports_digest_invalid(env: Env, monkeypatch: pytest.MonkeyPatch, tamper: str) -> None:
    env.bind()
    document = copy.deepcopy(env.document()[1])
    unit = document["objects"]["v1"]
    if tamper == "digest":
        unit["cfd_bindings"]["pressure_drop"]["binding_digest"] = "0" * 64
    elif tamper == "value":
        unit["cfd_bindings"]["pressure_drop"]["value_si"] = 1.0
    elif tamper == "param":
        unit["params"]["pressure_drop"]["si"] = 1.0
    elif tamper == "source":
        unit["params"]["pressure_drop"]["source"]["ref_id"] = "another-binding"
    else:
        unit["cfd_bindings"]["pressure_drop"]["unit_id"] = "v2"
    env.write_document(document)
    stored = env.document()
    assert env.codes() == ["CFD_BINDING_DIGEST_INVALID"]
    env.current["setup_digest"] = "setup-2"
    assert env.solve_code(monkeypatch) == "CFD_BINDING_DIGEST_INVALID"
    assert env.document() == stored


def test_run_changed_takes_precedence_over_stale(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.bind()
    env.current["setup_digest"] = "setup-2"
    env.write_run(observables={"pressure_drop_pa": 2.0})
    env.patch({"op": "set_unit_params", "unit": "v1", "mode": "outlet_pressure"})
    assert env.codes() == ["CFD_BINDING_RUN_CHANGED", "CFD_BINDING_STALE", "CFD_BINDING_INACTIVE_MODE"]
    assert env.solve_code(monkeypatch) == "CFD_BINDING_RUN_CHANGED"


@pytest.mark.parametrize("flowsheet", ["valve", "mixed"])
def test_results_go_stale_when_the_cfd_side_moves_at_the_same_revision(
    env: Env, monkeypatch: pytest.MonkeyPatch, flowsheet: str,
) -> None:
    if flowsheet == "mixed":
        env.patch(*MIXED_EXTRA)
    env.bind()
    assert mixed.needs_mixed_solve(env.document()[1]) is (flowsheet == "mixed")
    solved = _solve(env, monkeypatch)
    assert solved["run"]["status"] == "completed", solved["run"]
    assert env.get()["results"]["state"] == "current"
    revision = env.revision
    env.current["candidate_digest"] = "cand-2"
    assert env.get()["results"]["state"] == "stale" and env.revision == revision
    assert draft.agent_view(env.project_id, env.draft_id)["results"]["state"] == "stale"
    env.current["candidate_digest"] = "cand-1"
    assert env.get()["results"]["state"] == "current"
    # A layout edit moves the revision: currency then comes from the fingerprint, which must still agree.
    env.patch({"op": "move", "id": "v1", "x": 150, "y": 0})
    assert env.get()["results"]["state"] == "current"


# ---------------------------------------------------------------- criterion 4


@pytest.mark.parametrize(("code", "over"), [
    ("CFD_BINDING_RUN_NOT_FINISHED", {"state": "failed"}),
    ("CFD_BINDING_RUN_NOT_FINISHED", {"state": "running"}),
    ("CFD_BINDING_RUN_NOT_FINISHED", {"status": "refused"}),
    ("CFD_BINDING_RESIDUALS_NOT_CONVERGED", {"residual_converged": False}),
    ("CFD_BINDING_OBSERVABLE_MISSING", {"observables": {"pressure_drop_pa": None}}),
    ("CFD_BINDING_OBSERVABLE_NONFINITE", {"observables": {"pressure_drop_pa": math.nan}}),
    ("CFD_BINDING_OBSERVABLE_NONFINITE", {"observables": {"pressure_drop_pa": math.inf}}),
    ("CFD_BINDING_OBSERVABLE_ERROR", {"observable_errors": ["pressure_drop: probe file truncated"]}),
    ("CFD_BINDING_MASS_IMBALANCE", {"observables": {"mass_imbalance_rel": None}}),
    ("CFD_BINDING_MASS_IMBALANCE", {"observables": {"mass_imbalance_rel": math.nan}}),
    ("CFD_BINDING_MASS_IMBALANCE", {"observables": {"mass_imbalance_rel": 0.0101}}),
    ("CFD_BINDING_PRESSURE_KIND_MISMATCH", {"observables": {"pressure_drop_kind": "piezometric_delta_p_rgh"}}),
    ("CFD_BINDING_SOLVER_MODE_UNSUPPORTED", {"solver_mode": "buoyantBoussinesqSimpleFoam"}),
    ("CFD_BINDING_COVERAGE_MISSING", {"coverage": {}}),
    ("CFD_BINDING_NEGATIVE_VALUE", {"observables": {"pressure_drop_pa": -3.0}}),
])
def test_run_gates_refuse_with_the_exact_code(env: Env, code: str, over: dict[str, Any]) -> None:
    env.write_run(**over)
    env.refused(code)
    (row,) = env.client.get(f"{env.base}/{env.draft_id}/cfd-bindings/eligible-runs").json()
    assert row["eligible"] is False and row["refusal"]["code"] == code


def test_gate_limits_and_other_error_prefixes_pass(env: Env) -> None:
    env.write_run(observables={"mass_imbalance_rel": 0.01}, observable_errors=["y_plus: no rows"])
    env.bind()


def test_target_unit_mode_and_identity_refusals(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.refused("CFD_BINDING_TARGET_UNSUPPORTED", param_key="outlet_pressure")
    env.refused("CFD_BINDING_TARGET_UNSUPPORTED", observable="max_wall_shear_pa")
    env.refused("CFD_BINDING_IDENTITY_MISMATCH", project_id="other")
    env.refused("CFD_BINDING_IDENTITY_MISMATCH", version_id="other")
    env.refused("CFD_BINDING_SOURCE_NOT_FOUND", run_id="f" * 32)
    env.refused("CFD_BINDING_SOURCE_NOT_FOUND", component_id="missing")
    with monkeypatch.context() as patched:
        row = cfd_binding.OBSERVABLES["pressure_drop_pa"]
        patched.setitem(cfd_binding.OBSERVABLES, row.key, replace(row, unit="bar"))
        detail = env.refused("CFD_BINDING_UNIT_MISMATCH")
        assert "'bar'" in detail["message"] and "'Pa'" in detail["message"]
    env.current["setup_digest"] = "setup-2"
    assert env.refused("CFD_BINDING_STALE")["stale_reasons"] == ["setup_changed"]
    env.current["setup_digest"] = "setup-1"
    env.patch({"op": "set_unit_params", "unit": "v1", "mode": "outlet_pressure"})
    env.refused("CFD_BINDING_VALVE_MODE_REQUIRED")


def test_a_draft_without_a_design_version_cannot_link(env: Env) -> None:
    workspace_id = env.client.post("/workspaces", json={"name": "bare", "slug": "bare"}).json()["id"]
    env.project_id, env.base = workspace_id, f"/workspaces/{workspace_id}/process/drafts"
    created = env.client.post(env.base, json={"name": "bare"}).json()
    env.draft_id, env.revision = created["draft_id"], created["revision"]
    env.patch(*TRAIN)
    with open_sqlite_connection() as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("DELETE FROM design_project_versions WHERE data_workspace_id = ?", (workspace_id,))
        connection.commit()
    env.refused("CFD_BINDING_NO_DESIGN_VERSION")


def test_a_binding_copied_to_another_version_is_inactive(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.bind()
    document = env.document()[1]
    assert cfd_binding.check(document["objects"]["v1"]["cfd_bindings"]["pressure_drop"],
                             document["objects"]["v1"], "pressure_drop", None).reasons == [
        "CFD_BINDING_NO_DESIGN_VERSION"]
    other, _base, _component = _project(env.client, "cfd-link-fork")
    env.project_id, env.base = other, f"/workspaces/{other}/process/drafts"
    created = env.client.post(env.base, json={"name": "forked"}).json()
    env.draft_id, env.revision = created["draft_id"], created["revision"]
    env.write_document(document)
    env.current["setup_digest"] = "setup-2"  # the resolver is skipped: the mismatch is shown alone
    view = env.view()
    assert view["status"] == "inactive" and view["run"] is None and view["stale_reasons"] == []
    assert [item["code"] for item in view["reasons"]] == ["CFD_BINDING_VERSION_MISMATCH"]
    assert env.solve_code(monkeypatch) == "CFD_BINDING_VERSION_MISMATCH"


def test_valve_mode_change_makes_the_binding_inactive_and_back(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.bind()
    env.patch({"op": "set_unit_params", "unit": "v1", "mode": "outlet_pressure",
               "values": {"outlet_pressure": q(2, "bar")}})
    stored = env.document()
    view = env.view()
    assert view["status"] == "inactive" and [item["code"] for item in view["reasons"]] == [
        "CFD_BINDING_INACTIVE_MODE"]
    assert env.solve_code(monkeypatch) == "CFD_BINDING_INACTIVE_MODE"
    assert env.document() == stored
    assert "DeltaP" not in draft_compiler.expected(stored[1])["units"]["V1"]
    env.patch({"op": "set_unit_params", "unit": "v1", "mode": "pressure_drop"})
    assert env.view()["status"] == "current"


# ---------------------------------------------------------------- criteria 6, 9


def test_bound_parameter_is_edited_only_after_unbinding(env: Env) -> None:
    env.bind()
    stored = env.document()
    edit = {"op": "set_unit_params", "unit": "v1", "values": {"pressure_drop": q(5, "Pa")}}
    assert env.patch(edit, status=422)["detail"]["code"] == "CFD_BINDING_PARAM_BOUND"
    proposed = env.client.post(f"{env.base}/{env.draft_id}/proposals", json={
        "base_revision": env.revision, "source": "hermes",
        "changes": [{"target": "V1", "property": "pressure_drop", "proposed": q(5, "Pa")}]})
    assert proposed.json()["detail"]["code"] == "CFD_BINDING_PARAM_BOUND"
    assert env.document() == stored
    # The link operations are not reachable through the generic patch route.
    env.patch({"op": "remove_cfd_binding", "unit": "v1", "param_key": "pressure_drop"}, status=422)
    assert env.client.delete(f"{env.base}/{env.draft_id}/cfd-bindings/NOT%20AN%20ID/pressure_drop",
                             params={"expected_revision": env.revision}).status_code == 422
    removed = env.client.delete(f"{env.base}/{env.draft_id}/cfd-bindings/v1/pressure_drop",
                                params={"expected_revision": env.revision})
    assert removed.status_code == 200, removed.text
    env.revision = removed.json()["revision"]
    unit = env.document()[1]["objects"]["v1"]
    assert "cfd_bindings" not in unit and "pressure_drop" not in unit["params"]
    disguised = {**edit, "values": {"pressure_drop": {**q(5, "Pa"), "source": {
        "kind": "result", "ref_id": "x", "label": "CFD result (unvalidated)"}}}}
    assert env.patch(disguised, status=422)["detail"]["code"] == "CFD_BINDING_SOURCE_RESERVED"
    env.patch(edit)
    assert env.document()[1]["objects"]["v1"]["params"]["pressure_drop"] == {"si": 5.0, "value": 5.0, "unit": "Pa"}


def test_a_duplicated_unit_carries_no_link_and_no_linked_value(env: Env) -> None:
    env.bind()
    env.patch({"op": "duplicate_group", "source_unit_id": "v1", "copies": 1, "mode": "series"})
    objects = env.document()[1]["objects"]
    assert "cfd_bindings" not in objects["v1_c1"] and "pressure_drop" not in objects["v1_c1"]["params"]
    assert "cfd_bindings" in objects["v1"]


def test_newer_run_is_announced_and_only_a_rebind_changes_the_link(env: Env) -> None:
    env.bind()
    first = env.view()
    assert first["newer_run"] is None
    env.current["setup_digest"] = "setup-2"
    env.write_run(NEWER, setup_digest="setup-2", queued_at="2026-01-02T10:00:00Z",
                  observables={"pressure_drop_pa": 2000.0})
    env.write_run("9" * 32, setup_digest="setup-2", queued_at="2026-01-03T10:00:00Z", residual_converged=False)
    env.write_run("8" * 32, setup_digest="setup-1", queued_at="2026-01-04T10:00:00Z")  # newest, but itself stale
    stored = env.document()
    view = env.view()
    assert view["newer_run"] == {"run_id": NEWER, "queued_at": "2026-01-02T10:00:00Z", "value_si": 2000.0,
                                 "unit": "Pa", "proposal": "rebind"}
    assert view["status"] == "stale" and view["run_id"] == RUN and view["value_si"] == 1234.5
    assert env.document() == stored
    rows = env.client.get(f"{env.base}/{env.draft_id}/cfd-bindings/eligible-runs").json()
    assert {row["run_id"]: row["eligible"] for row in rows} == {RUN: False, NEWER: True, "9" * 32: False, "8" * 32: False}
    env.bind(run_id=NEWER)
    rebound = env.view()
    assert rebound["supersedes"] == first["binding_digest"] and rebound["value_si"] == 2000.0
    assert rebound["status"] == "current" and rebound["binding_id"] != first["binding_id"]


# ---------------------------------------------------------------- criterion 7


@pytest.mark.parametrize("flowsheet", ["valve", "mixed"])
def test_documents_without_a_binding_keep_their_fingerprints(flowsheet: str) -> None:
    ops = copy.deepcopy(TRAIN)
    ops[-1]["values"] = {"pressure_drop": q(1234.5, "Pa")}
    document = draft.apply_ops(draft.empty_document("pinned"), PatchRequest(
        expected_revision="x", ops=ops + (SEPARATOR if flowsheet == "mixed" else [])).ops)
    assert draft_compiler.result_fingerprint(
        document, dwsim_version="10.2.9", mcp_sha256="a" * 64) == LEGACY_FINGERPRINTS[flowsheet, "result"]
    assert mixed.fingerprint(document, mixed.partition(document), None) == LEGACY_FINGERPRINTS[flowsheet, "mixed"]


# ---------------------------------------------------------------- criterion 11 (real Design context)


def _real_linked(client: TestClient, monkeypatch: pytest.MonkeyPatch, slug: str) -> tuple[Env, str]:
    initialize_database()
    project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, slug)
    saved = _put_generic_setup(client, base, project_id, component_id, mesh_run_id)
    assert saved.status_code == 200, saved.text
    _workspace, current = design_generic_cfd._generic_run_context(project_id, project_id, component_id)
    built = Env(client, project_id, component_id, current)
    built.patch(*TRAIN)
    built.write_run(mesh_run_id=mesh_run_id, candidate_digest=current["candidate_digest"],
                    mesh_setup_digest=current["mesh_setup_digest"], setup_digest=current["setup_digest"])
    built.bind()
    return built, base


def test_resolver_and_design_routes_report_the_same_staleness(monkeypatch: pytest.MonkeyPatch) -> None:
    with TestClient(app) as client:
        linked, base = _real_linked(client, monkeypatch, "cfd-link-real")
        url = f"{base}/{linked.component_id}/generic-cfd-runs/{RUN}"
        ids = (linked.project_id, linked.project_id, linked.component_id, RUN)
        assert client.get(url).json()["stale"] is False and linked.codes() == []
        mesh_run_id = client.get(url).json()["mesh_run_id"]
        assert _put_generic_setup(client, base, linked.project_id, linked.component_id, mesh_run_id,
                                  values={"endTime": 1200}, sources={"endTime": "user"}).status_code == 200
        route = client.get(url).json()
        resolved = design_generic_cfd.generic_run_currency(*ids)
        assert resolved["stale_reasons"] == route["stale_reasons"] == ["setup_changed"]
        assert set(route) == set(resolved["run"]) | {"stale", "stale_reasons"}
        assert linked.view()["stale_reasons"] == ["setup_changed"]


@pytest.mark.parametrize("table", ["design_components", "design_project_versions"])
def test_a_deleted_source_is_run_changed_not_an_error(monkeypatch: pytest.MonkeyPatch, table: str) -> None:
    with TestClient(app) as client:
        linked, _base = _real_linked(client, monkeypatch, f"cfd-gone-{table.split('_')[1]}")
        row_id = linked.component_id if table == "design_components" else linked.project_id
        with open_sqlite_connection() as connection:
            connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))  # noqa: S608 - fixed test names
            connection.commit()
        resolved = design_generic_cfd.generic_run_currency(
            linked.project_id, linked.project_id, linked.component_id, RUN)
        assert resolved["stale_reasons"] == ["source_missing"] and resolved["run"] is None
        view = linked.view()
        assert [item["code"] for item in view["reasons"]] == ["CFD_BINDING_RUN_CHANGED"]
        assert view["stale_reasons"] == ["source_missing"]
        assert linked.solve_code(monkeypatch) == "CFD_BINDING_RUN_CHANGED"


def test_a_run_written_by_case_runs_binds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the solver is faked: the record, its settings and the context are the production ones."""

    def solver(admission: Any, **kwargs: Any) -> GenericFlowExecution:
        return GenericFlowExecution(
            status="finished", solver_mode=admission.values["solver_mode"],
            settings={"values": dict(admission.values), "sources": dict(admission.sources)},
            setup_digest=admission.setup_digest, mesh_run_id=kwargs["mesh_run_id"],
            candidate_digest=kwargs["current_candidate_digest"],
            mesh_setup_digest=kwargs["current_mesh_setup_digest"], residual_converged=True, final_time="1",
            observables={"pressure_drop_pa": 12.5, "pressure_drop_kind": "static_delta_p",
                         "mass_imbalance_rel": 0.001, "mass_flow_in_kg_s": 0.1},
            coverage={"state": "known", "entries": []},
        )

    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "cfd-link-run")
        assert _put_generic_setup(client, base, project_id, component_id, mesh_run_id).status_code == 200
        monkeypatch.setattr(case_runs, "execute_generic_flow", solver)
        run_id = client.post(f"{base}/{component_id}/generic-cfd-runs").json()["run_id"]
        _wait(client, f"{base}/{component_id}/generic-cfd-runs/{run_id}", {"finished", "failed"})
        linked = Env(client, project_id, component_id, {})
        linked.patch(*TRAIN)
        linked.bind(run_id=run_id)
        view = linked.view()
        assert (view["status"], view["value_si"], view["run_id"]) == ("current", 12.5, run_id)
        assert view["settings"]["sources"] and view["inlet"]["volumetric_flow_m3_s"] > 0
