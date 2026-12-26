"""Spec 506: solve, settings and chat on an enclosure with no internal body, offline with fake tools."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes.supervisor import HermesSupervisor, dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.bluecad.cfd_pipe import case_runs, generic_flow_execution
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    GenericFlowExecution,
    execute_generic_flow,
    generic_flow_coverage,
    generic_flow_dictionaries,
    resolve_patch_names,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces import design_generic_cfd, design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC as TWO_SOLID_SPEC
from tests.test_478_mesh_setup import _mapping as two_solid_route_mapping
from tests.test_491_generic_flow_execution import (
    CANDIDATE_DIGEST,
    CUSTOM_PATCHES,
    HOST,
    MESH_SETUP_DIGEST,
    _json_digest,
    _sha,
    _solver_log,
    _write_unit_cube_polymesh,
)
from tests.test_506_single_body_mapping import face_mapping, pipe_spec

THREE = {role: name for role, name in CUSTOM_PATCHES.items() if role != "solid_wall"}
SOLID_NAME = CUSTOM_PATCHES["solid_wall"]


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _admissions() -> dict[str, Any]:
    cases = {
        "iso_komega": {"solver_mode": "simpleFoam"},
        "iso_kepsilon_flow_rate": {"simulationType": "RAS", "RASModel": "kEpsilon", "inlet_spec": "volumetric_flow_rate",
                                   "volumetric_flow_rate_m3_s": 0.05},
        "laminar": {"simulationType": "laminar", "inlet_spec": "volumetric_flow_rate"},
        "thermal_ras": {"solver_mode": "buoyantBoussinesqSimpleFoam", "enclosure_wall_thermal_mode": "fixed_heat_flux",
                        "enclosure_wall_heat_flux_w_m2": 5000.0},
        "thermal_laminar": {"solver_mode": "buoyantBoussinesqSimpleFoam", "simulationType": "laminar",
                            "enclosure_wall_thermal_mode": "fixed_temperature"},
    }
    return {name: admit_generic_flow_settings(values, {key: "user" for key in values}, host_readings=HOST)
            for name, values in cases.items()}


def _without_solid(text: str) -> str:
    """The four-patch text with every solid-wall entry removed, as the three-patch writer must produce it."""
    text = re.sub(rf"^    {SOLID_NAME}\n    {{\n(?:        .*\n)*?    }}\n", "", text, flags=re.MULTILINE)
    text = re.sub(
        rf"^            {SOLID_NAME}\n            {{\n(?:                .*\n)*?            }}\n",
        "",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(r"^    solid_forces\n    \{\n(?:        .*\n)*?    \}\n", "", text, flags=re.MULTILINE)
    return text.replace(f" {SOLID_NAME})", ")")


@pytest.mark.parametrize("case", list(_admissions()))
def test_three_patch_dictionaries_have_no_solid_entries_and_no_solid_forces(case: str) -> None:
    admission = _admissions()[case]
    three = generic_flow_dictionaries(admission, THREE, inlet_area_m2=0.25)
    four = generic_flow_dictionaries(admission, CUSTOM_PATCHES, inlet_area_m2=0.25)
    assert set(three) == set(four)
    joined = "".join(three.values())
    assert SOLID_NAME not in joined and "solid_forces" not in joined and "libforces.so" not in joined
    control = three["system/controlDict"]
    assert control.count(f"patches ({THREE['enclosure_wall']});") == 4  # wallShearStress, yPlus, generic_fields_3d_flow, generic_fields_3d_wall
    for path, text in three.items():
        # Everything else is exactly the two-solid case: no solid entry is replaced by another value.
        assert text == _without_solid(four[path]), path
    assert any(SOLID_NAME in text for text in four.values())


def test_patch_maps_of_neither_shape_are_refused_by_the_case_writer() -> None:
    admission = _admissions()["iso_komega"]
    for patches in ({"inlet": "a", "outlet": "b"}, {**THREE, "extra": "c"},
                    {"inlet": "a", "outlet": "b", "solid_wall": "c"}):
        with pytest.raises(ValueError, match="patches must map exactly"):
            generic_flow_dictionaries(admission, patches, inlet_area_m2=0.25)


def _mapping(**override: Any) -> dict[str, Any]:
    return {
        "version": "bluecad_cfd_region_mapping_v1",
        "candidate_digest": CANDIDATE_DIGEST,
        "enclosure_id": "duct",
        "solid_id": None,
        "inlet": {"name": THREE["inlet"], "faces": ["duct:face:1"]},
        "outlet": {"name": THREE["outlet"], "faces": ["duct:face:2"]},
        "enclosure_wall": {"name": THREE["enclosure_wall"], "faces": ["duct:face:3"]},
        "solid_wall": None,
        **override,
    }


def test_resolve_patch_names_reads_three_roles_and_refuses_a_missing_or_half_pair() -> None:
    assert resolve_patch_names({"mapping": _mapping()}) == THREE
    for key in ("solid_id", "solid_wall"):
        partial = {name: value for name, value in _mapping().items() if name != key}
        with pytest.raises(ValueError, match="lacks solid_id or solid_wall"):
            resolve_patch_names({"mapping": partial})
    with pytest.raises(ValueError, match="both be set or both be null"):
        resolve_patch_names({"mapping": _mapping(solid_id="sphere")})


def test_coverage_states_no_internal_body_and_reads_solid_id_without_a_fallback() -> None:
    admission = _admissions()["thermal_ras"]
    coverage = generic_flow_coverage(mesh_run_id="m" * 32, mesh_run_record={"mesh": {"cells": 10}},
                                     mesh_setup={"mapping": _mapping()}, admission=admission, patches=THREE)
    domain = coverage["scope"]["domain"]
    assert domain["solid_id"] is None and domain["internal_body"] is False
    assert domain["statement"] == "no internal body: the fluid is the enclosure interior"
    assert domain["patches"] == THREE
    text = json.dumps(coverage)
    assert "no internal body" in text
    assert "enclosed internal solid" not in text and "flow with internal body" not in text
    assert "solid_wall=" not in text and SOLID_NAME not in text
    outputs = [name for entry in coverage["entries"] for name in entry.get("affected_outputs") or ()]
    assert outputs and not [name for name in outputs if name.startswith("solid_")]
    with pytest.raises(KeyError):
        generic_flow_coverage(mesh_run_id="m" * 32, mesh_run_record={"mesh": {"cells": 10}},
                              mesh_setup={"mapping": {"enclosure_id": "duct"}}, admission=admission, patches=THREE)


# --- Execution with the fake solver on a three-patch unit cube -----------------------------------------------------

def _enclosure_only_mesh(tmp_path: Path) -> tuple[dict, dict, Path]:
    """The Spec 491 unit cube with its solid-wall face given to the enclosure wall: three patches."""
    mesh_case_dir = tmp_path / "mesh_run" / "case"
    polymesh = mesh_case_dir / "2" / "polyMesh"
    _write_unit_cube_polymesh(polymesh)
    boundary = (
        "FoamFile { version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
        "4\n(\n"
        f"    {THREE['inlet']}\n    {{\n        type patch;\n        nFaces 1;\n        startFace 0;\n    }}\n"
        f"    {THREE['outlet']}\n    {{\n        type patch;\n        nFaces 1;\n        startFace 1;\n    }}\n"
        f"    {THREE['enclosure_wall']}\n    {{\n        type wall;\n        nFaces 4;\n        startFace 2;\n    }}\n"
        "    background\n    {\n        type patch;\n        nFaces 0;\n        startFace 6;\n    }\n"
        ")\n"
    )
    (polymesh / "boundary").write_text(boundary, encoding="utf-8")
    digests = {name: _sha((polymesh / name).read_bytes())
               for name in ("points", "faces", "owner", "neighbour", "boundary")}
    mesh_setup = {"mapping": _mapping()}
    record = {
        "run_id": "a" * 32, "kind": "mesh", "state": "finished", "candidate_digest": CANDIDATE_DIGEST,
        "setup_digest": MESH_SETUP_DIGEST, "setup_file_digest": _json_digest(mesh_setup),
        "mesh": {"status": "meshed", "cells": 1, "polymesh_sha256": digests,
                 "patch_faces": {THREE["inlet"]: 1, THREE["outlet"]: 1, THREE["enclosure_wall"]: 4, "background": 0}},
    }
    return record, mesh_setup, mesh_case_dir


def _postprocessing(case_dir: Path, *, thermal: bool, phi_in: float, t_in: float = 293.15, t_out: float = 293.15,
                    wall_grad: float = 0.0) -> None:
    """Final-time outputs of an enclosure-only case: no solid_forces, wall rows for the enclosure wall only."""
    def write_sfv(name: str, value: float) -> None:
        folder = case_dir / "postProcessing" / name / "0"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "surfaceFieldValue.dat").write_text(f"# Time\tval\n10\t{value}\n", encoding="utf-8")

    write_sfv("inlet_flow", phi_in)
    write_sfv("outlet_flow", -phi_in)
    write_sfv("inlet_pressure", 0.05)
    write_sfv("outlet_pressure", 0.0)
    wall = THREE["enclosure_wall"]
    for name, file, row in (("wall_shear_stress", "wallShearStress.dat", "(0 0 0) (0.01 0 0)"),
                            ("wall_y_plus", "yPlus.dat", "10 50 35")):
        folder = case_dir / "postProcessing" / name / "0"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / file).write_text(f"# Time patch\n10 {wall} {row}\n", encoding="utf-8")
    final = case_dir / "10"
    final.mkdir(parents=True, exist_ok=True)
    if thermal:
        write_sfv("inlet_temperature", t_in)
        write_sfv("outlet_temperature", t_out)
        (final / "T").write_text(
            "FoamFile { version 2.0; format ascii; class volScalarField; object T; }\n"
            "dimensions [0 0 0 1 0 0 0];\ninternalField nonuniform List<scalar> 1 ( 303.15 );\nboundaryField {\n"
            f"    {THREE['inlet']} {{ type fixedValue; value uniform {t_in}; }}\n"
            f"    {THREE['outlet']} {{ type inletOutlet; inletValue uniform {t_in}; value uniform {t_out}; }}\n"
            f"    {wall} {{ type fixedGradient; gradient uniform {wall_grad}; }}\n"
            "    background { type zeroGradient; }\n}\n", encoding="utf-8")
        (final / "alphat").write_text(
            "FoamFile { version 2.0; format ascii; class volScalarField; object alphat; }\n"
            "dimensions [0 2 -1 0 0 0 0];\ninternalField uniform 0;\nboundaryField {\n"
            f"    {THREE['inlet']} {{ type calculated; value uniform 0; }}\n"
            f"    {THREE['outlet']} {{ type calculated; value uniform 0; }}\n"
            f"    {wall} {{ type fixedValue; value uniform 0; }}\n"
            "    background { type calculated; value uniform 0; }\n}\n", encoding="utf-8")


def _execute(monkeypatch, tmp_path: Path, admission, *, thermal: bool, **post: float) -> GenericFlowExecution:
    record, mesh_setup, mesh_dir = _enclosure_only_mesh(tmp_path)
    log = _solver_log(10, thermal=thermal, turb=("k", "omega"), residual=1e-6)
    monkeypatch.setattr(generic_flow_execution, "resolve_tool", lambda _tool, _reg=None: {"version_pin": "v2412"})

    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if on_stdout is not None:
            for line in log.splitlines(keepends=True):
                on_stdout(line)
        _postprocessing(Path(cwd), thermal=thermal, **post)
        return ToolRunResult(0, log, "")

    monkeypatch.setattr(generic_flow_execution, "run_tool", fake_run)
    return execute_generic_flow(
        admission, mesh_run_id=record["run_id"], mesh_run_record=record, mesh_setup=mesh_setup,
        mesh_case_dir=mesh_dir, case_dir=tmp_path / "flow", current_candidate_digest=CANDIDATE_DIGEST,
        current_mesh_setup_digest=MESH_SETUP_DIGEST)


def test_execute_without_an_internal_body_omits_solid_observables_and_says_so(monkeypatch, tmp_path: Path) -> None:
    admission = admit_generic_flow_settings({"rho_ref": 1000.0, "endTime": 10, "writeInterval": 10},
                                            {"rho_ref": "user", "endTime": "user", "writeInterval": "user"},
                                            host_readings=HOST)
    result = _execute(monkeypatch, tmp_path, admission, thermal=False, phi_in=-0.2)
    assert result.status == "finished" and result.residual_converged is True, result
    assert result.patches == THREE and result.observable_errors == ()
    assert not [key for key in result.observables if key.startswith("solid_")]  # absent, not zero
    assert result.observables["pressure_drop_pa"] == pytest.approx(50.0)
    assert result.observables["max_wall_shear_pa"] == pytest.approx(10.0)
    assert result.observables["mean_y_plus"] == pytest.approx(35.0)
    control = (tmp_path / "flow" / "system" / "controlDict").read_text(encoding="utf-8")
    assert "solid_forces" not in control and f"patches ({THREE['enclosure_wall']});" in control
    domain = result.coverage["scope"]["domain"]
    assert domain["solid_id"] is None and domain["internal_body"] is False
    solved = next(entry for entry in result.coverage["entries"] if entry["id"] == "solved_domain")
    assert "for enclosure duct with no internal body" in solved["detail"]
    physics = next(entry for entry in result.coverage["entries"] if entry["id"] == "modelled_physics")
    assert "flow with no internal body" in physics["detail"]


def test_execute_thermal_without_a_body_balances_energy_on_the_enclosure_wall(monkeypatch, tmp_path: Path) -> None:
    rho, cp, nu, pr = 998.2, 4182.0, 1.004e-6, 6.99
    k_fluid = rho * cp * nu / pr
    q_flux, m_in = 20_000.0, 2.0
    t_in = 293.15
    t_out = t_in + 4 * q_flux / (m_in * cp)  # four unit wall faces
    values = {"solver_mode": "buoyantBoussinesqSimpleFoam", "rho_ref": rho, "cp_j_kg_k": cp, "nu": nu, "Pr": pr,
              "enclosure_wall_thermal_mode": "fixed_heat_flux", "enclosure_wall_heat_flux_w_m2": q_flux,
              "endTime": 10, "writeInterval": 10}
    admission = admit_generic_flow_settings(values, {key: "user" for key in values}, host_readings=HOST)
    result = _execute(monkeypatch, tmp_path, admission, thermal=True, phi_in=-m_in / rho, t_in=t_in, t_out=t_out,
                      wall_grad=q_flux / k_fluid)
    assert result.status == "finished", result
    assert result.observable_errors == ()
    assert "solid_heat_rate_w" not in result.observables
    assert result.observables["wall_heat_rate_w"] == pytest.approx(4 * q_flux, rel=1e-9)
    assert result.observables["energy_imbalance_rel"] == pytest.approx(0.0, abs=1e-9)
    temperature = (tmp_path / "flow" / "0" / "T").read_text(encoding="utf-8")
    assert SOLID_NAME not in temperature
    physics = next(entry for entry in result.coverage["entries"] if entry["id"] == "modelled_physics")
    assert "(enclosure_wall=fixed_heat_flux)" in physics["detail"]


# --- Design route and chat: settings that need an internal body ----------------------------------------------------

def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    record: dict = {}
    while time.time() < deadline:
        record = client.get(url).json()
        if record.get("state") in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def _revision(client: TestClient, base: str, component_id: str) -> int:
    return next(item for item in client.get(base).json() if item["id"] == component_id)["revision"]


def _mesh(client: TestClient, monkeypatch, base: str, project_id: str, component_id: str, mapping: dict) -> str:
    saved = client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
        "mapping": mapping, "expected_revision": _revision(client, base, component_id),
        "expected_active_version_id": project_id})
    assert saved.status_code == 200, saved.text
    monkeypatch.setattr(case_runs, "run_snappy_mesh", lambda *_a, **_kw: SnappyMeshExecution(
        status="meshed", settings={"values": {}}, limits={"values": {}}, cells=100))
    started = client.post(f"{base}/{component_id}/cfd-mesh-runs")
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    assert _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})["state"] == "finished"
    return run_id


def _pipe_component(client: TestClient, monkeypatch, slug: str) -> tuple[str, str, str, str]:
    project_id, base, component_id = _project(client, slug)
    _add_candidate(project_id, f"pipe-{slug}", pipe_spec())
    _attach(client, base, project_id, component_id, "geometry", candidate_id=f"pipe-{slug}")
    faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
    return project_id, base, component_id, _mesh(client, monkeypatch, base, project_id, component_id, face_mapping(faces))


def _put_setup(client: TestClient, base: str, project_id: str, component_id: str, mesh_run_id: str,
               values: dict[str, Any]):
    return client.put(f"{base}/{component_id}/generic-cfd-setup", json={
        "mesh_run_id": mesh_run_id, "settings": {"values": values, "sources": {key: "user" for key in values}},
        "expected_revision": _revision(client, base, component_id), "expected_active_version_id": project_id})


class _Chat:
    """Calls the ordinary-turn generic CFD tools as the chat does."""

    def __init__(self, project_id: str) -> None:
        self.worker = HermesSupervisor("unused")
        brief = SurfaceBrief(surface="none", route_id="none", workspace_id=project_id, summary="none", text="",
                             digest="sha256:" + "0" * 64)
        _install_surface_grants(self.worker, project_id, "thread-506", SurfaceRef(route_id="none"), brief,
                                question="Update CFD turbulence and heat flux setup")
        self.session = AgentSessionRef(jarvis_thread_id="thread-506", hermes_session_id="hermes-506",
                                       profile_id="isaac", workspace_id=project_id, generation=1,
                                       upstream_revision="test")

    def __call__(self, capability: str, arguments: dict[str, Any], call_id: str):
        grant = next(g for g in self.worker.live_grants.values() if g.capability_id == capability)
        now = datetime.now(UTC)
        return dispatch_tool(StructuredToolCall(
            call_id=call_id, capability_id=capability, grant_id=grant.grant_id, correlation_id=f"corr-{call_id}",
            session_ref=self.session, arguments=arguments, requested_at=now, deadline_at=now + timedelta(seconds=60),
        ), live_grants=self.worker.live_grants, ai_job_id="ai-job-506")


THERMAL_SOLID = {"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux",
                 "solid_wall_heat_flux_w_m2": 2000.0}


def test_solid_wall_settings_are_refused_without_a_body_through_route_and_chat(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _pipe_component(client, monkeypatch, "gcfd-506-refuse")

        refused = _put_setup(client, base, project_id, component_id, mesh_run_id, THERMAL_SOLID)
        assert refused.status_code == 422, refused.text
        detail = refused.json()["detail"]
        assert set(detail) == {"code", "field", "message", "detail"}  # the SETTING_* refusal shape
        assert detail["code"] == "SOLID_WALL_NOT_APPLICABLE"
        assert detail["field"] in {"solid_wall_thermal_mode", "solid_wall_heat_flux_w_m2"}
        assert "no internal body" in detail["message"] and "no internal body" in detail["detail"]["reason"]
        temperature_only = _put_setup(client, base, project_id, component_id, mesh_run_id,
                                      {"solid_wall_temperature_k": 330.0})
        assert temperature_only.status_code == 422
        assert temperature_only.json()["detail"]["field"] == "solid_wall_temperature_k"
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json() is None

        # An explicit value equal to the default is inert and accepted.
        defaults = {"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "adiabatic",
                    "solid_wall_temperature_k": 313.15, "solid_wall_heat_flux_w_m2": 0.0}
        saved = _put_setup(client, base, project_id, component_id, mesh_run_id, defaults)
        assert saved.status_code == 200, saved.text
        assert saved.json()["stale"] is False and saved.json()["stale_reasons"] == []

        chat = _Chat(project_id)
        through_chat = chat("jarvis.generic_cfd_act", {"op": "set_setup", "settings": {
            "solid_wall_thermal_mode": "fixed_temperature", "solid_wall_temperature_k": 330.0}}, "a1")
        assert through_chat.status == "refused"
        assert through_chat.error_code == "solid_wall_not_applicable"
        assert client.get(f"{base}/{component_id}/generic-cfd-setup").json()["setup_digest"] == saved.json()["setup_digest"]
        allowed = chat("jarvis.generic_cfd_act", {"op": "set_setup", "settings": {"endTime": 400}}, "a2")
        assert allowed.status == "succeeded", allowed

        # The read result names the missing body in words.
        read = chat("jarvis.generic_cfd_read", {"op": "get_setup"}, "r1")
        assert read.status == "succeeded"
        domain = read.result["domain"]
        assert domain["internal_body"] is False and domain["solid_id"] is None and domain["enclosure_id"] == "pipe"
        assert domain["statement"].startswith("no internal body")

        # An empty pipe starts and runs.
        def fake_execute(admission, **kwargs):
            assert kwargs["mesh_setup"]["mapping"]["solid_id"] is None
            return GenericFlowExecution(
                status="finished", solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest, mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"], patches={"inlet": "inlet", "outlet": "outlet",
                                                                                  "enclosure_wall": "wall"},
                observables={"pressure_drop_pa": 3.0}, residual_converged=True)

        monkeypatch.setattr(case_runs, "execute_generic_flow", fake_execute)
        started = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert started.status_code == 202, started.text
        done = _wait(client, f"{base}/{component_id}/generic-cfd-runs/{started.json()['run_id']}", {"finished", "failed"})
        assert done["state"] == "finished", done


def test_the_no_body_refusal_wins_over_the_isothermal_rule_under_simplefoam(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _pipe_component(client, monkeypatch, "gcfd-506-simple")
        values = {"solver_mode": "simpleFoam", "solid_wall_thermal_mode": "fixed_temperature"}
        refused = _put_setup(client, base, project_id, component_id, mesh_run_id, values)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"]["code"] == "SOLID_WALL_NOT_APPLICABLE"
        assert refused.json()["detail"]["field"] == "solid_wall_thermal_mode"
        assert _put_setup(client, base, project_id, component_id, mesh_run_id, {}).status_code == 200
        through_chat = _Chat(project_id)("jarvis.generic_cfd_act", {"op": "set_setup", "settings": values}, "a1")
        assert through_chat.error_code == "solid_wall_not_applicable"


@pytest.mark.parametrize("saved_with_body", [False, True])
def test_the_chat_read_does_not_name_a_domain_from_a_stale_or_missing_mesh_setup(
    monkeypatch, saved_with_body: bool,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        slug = f"gcfd-506-stale-{int(saved_with_body)}"
        project_id, base, component_id = _project(client, slug)
        specs = {False: pipe_spec(), True: TWO_SOLID_SPEC}
        _add_candidate(project_id, f"first-{slug}", specs[saved_with_body])
        _attach(client, base, project_id, component_id, "geometry", candidate_id=f"first-{slug}")
        chat = _Chat(project_id)

        def domain(call_id: str) -> dict:
            return chat("jarvis.generic_cfd_read", {"op": "get_setup"}, call_id).result["domain"]

        missing = domain("r1")
        assert missing["internal_body"] is None
        assert "no mesh setup is saved" in missing["statement"]

        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        mapping = two_solid_route_mapping(faces) if saved_with_body else face_mapping(faces)
        _mesh(client, monkeypatch, base, project_id, component_id, mapping)
        assert domain("r2")["internal_body"] is saved_with_body

        _add_candidate(project_id, f"second-{slug}", specs[not saved_with_body])
        _attach(client, base, project_id, component_id, "geometry", candidate_id=f"second-{slug}")
        stale = domain("r3")
        assert stale["internal_body"] is None and stale["solid_id"] is None and stale["enclosure_id"] is None
        assert stale["statement"].startswith("domain not known until the mesh setup is saved again")


def test_solid_wall_settings_are_accepted_with_a_body_and_the_read_names_it(monkeypatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-506-body")
        _add_candidate(project_id, "two-gcfd-506-body", TWO_SOLID_SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="two-gcfd-506-body")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        mesh_run_id = _mesh(client, monkeypatch, base, project_id, component_id, two_solid_route_mapping(faces))
        saved = _put_setup(client, base, project_id, component_id, mesh_run_id, THERMAL_SOLID)
        assert saved.status_code == 200, saved.text
        chat = _Chat(project_id)
        through_chat = chat("jarvis.generic_cfd_act", {"op": "set_setup", "settings": {
            "solid_wall_heat_flux_w_m2": 3000.0}}, "a1")
        assert through_chat.status == "succeeded", through_chat
        domain = chat("jarvis.generic_cfd_read", {"op": "get_setup"}, "r1").result["domain"]
        assert domain["internal_body"] is True and domain["solid_id"] == "body"
        assert domain["statement"] == "enclosure enclosure around internal solid body"


def test_stored_solid_wall_settings_on_a_mesh_setup_that_lost_its_body_read_stale_and_refuse_to_run(
    monkeypatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-506-stale")
        _add_candidate(project_id, "two-gcfd-506-stale", TWO_SOLID_SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="two-gcfd-506-stale")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        mesh_run_id = _mesh(client, monkeypatch, base, project_id, component_id, two_solid_route_mapping(faces))
        assert _put_setup(client, base, project_id, component_id, mesh_run_id, THERMAL_SOLID).status_code == 200

        # The geometry becomes one empty pipe and the mesh setup is saved without an internal body.
        _add_candidate(project_id, "pipe-gcfd-506-stale", pipe_spec())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="pipe-gcfd-506-stale")
        pipe_faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        saved = client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
            "mapping": face_mapping(pipe_faces), "expected_revision": _revision(client, base, component_id),
            "expected_active_version_id": project_id})
        assert saved.status_code == 200, saved.text

        setup = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert setup["stale"] is True
        assert "solid_wall_settings_without_body" in setup["stale_reasons"]
        assert {"geometry_changed", "mesh_setup_changed"} & set(setup["stale_reasons"])
        assert setup["settings"]["values"]["solid_wall_heat_flux_w_m2"] == 2000.0  # kept and shown, never dropped

        monkeypatch.setattr(case_runs, "execute_generic_flow",
                            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not run")))
        refused = client.post(f"{base}/{component_id}/generic-cfd-runs")
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "generic_cfd_setup_stale"
        assert "solid_wall_settings_without_body" in refused.json()["detail"]["stale_reasons"]


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda record, _setup, _dir: record.update({"candidate_digest": "bluecad_geometry_spec_v0_1:" + "f" * 64}),
     "candidate_digest"),
    (lambda record, _setup, _dir: record.update({"setup_digest": "sha256:" + "f" * 64}), "setup_digest"),
    (lambda record, _setup, _dir: record["mesh"].update({"status": "refused"}), "meshed"),
    (lambda _record, setup, _dir: setup["mapping"].update({"enclosure_wall": {"name": "other", "faces": ["x"]}}),
     "setup_file_digest"),
    (lambda _record, _setup, folder: (folder / "2" / "polyMesh" / "points").write_text("tampered"), "digest mismatch"),
])
def test_a_flow_run_without_a_body_refuses_a_stale_or_changed_mesh(monkeypatch, tmp_path: Path, mutate,
                                                                  reason: str) -> None:
    record, mesh_setup, mesh_dir = _enclosure_only_mesh(tmp_path)
    mutate(record, mesh_setup, mesh_dir)
    monkeypatch.setattr(generic_flow_execution, "run_tool",
                        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not run")))
    result = execute_generic_flow(
        admit_generic_flow_settings(None, None, host_readings=HOST), mesh_run_id=record["run_id"],
        mesh_run_record=record, mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "flow",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST)
    assert result.status == "refused" and reason in result.reasons[0], result.reasons
    assert not (tmp_path / "flow").exists()
