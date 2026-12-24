"""Spec 503 PR 1: settings contract, job, execution fail-closed paths, results, run record, routes (fake worker)."""

from __future__ import annotations

import math

import pytest

from app.modules.bluecad.freecad_fem import settings as fem


def _face(index: int = 1) -> dict:
    return {"face": index, "area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 5.0], "normal": [-1.0, 0.0, 0.0]}


def _setup(**patch):
    return fem.apply_patch(None, patch, "user", host_cpus=4)


def test_defaults_carry_default_source_and_contract_lists_match() -> None:
    setup = fem.default_setup()
    assert set(setup["values"]) == set(fem.EDITABLE_FIELDS) == set(setup["sources"])
    assert set(setup["sources"].values()) == {"default"}
    contract = fem.settings_contract(host_cpus=4)
    assert set(contract["editable"]) == set(fem.EDITABLE_FIELDS)
    assert contract["not_yet_editable"] == fem.DEFERRED_SETTINGS
    assert all(reason for reason in contract["not_yet_editable"].values())
    assert contract["editable"]["solver_cpus"]["maximum"] == 4
    assert not set(contract["editable"]) & set(contract["not_yet_editable"])


@pytest.mark.parametrize("source", ["user", "chat", "local_model"])
def test_patch_labels_only_changed_fields(source: str) -> None:
    out = fem.apply_patch(None, {"mesh_max_length_mm": 2.5}, source, host_cpus=4)
    assert out["sources"]["mesh_max_length_mm"] == source
    assert out["sources"]["mesh_element_order"] == "default"
    again = fem.apply_patch(out, {"solver_cpus": 2}, "chat", host_cpus=4)
    assert again["sources"]["mesh_max_length_mm"] == source and again["sources"]["solver_cpus"] == "chat"


@pytest.mark.parametrize("source", ["default", "admin", "", None])
def test_patch_refuses_bad_source(source) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {"mesh_max_length_mm": 2.0}, source)
    assert exc.value.code == "SETTING_SOURCE_INVALID"


@pytest.mark.parametrize("source", ["user", "chat"])
@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"mesh_max_length_mm": 0.0}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_max_length_mm": 1e9}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_max_length_mm": math.nan}, "SETTING_NOT_FINITE"),
        ({"mesh_max_length_mm": math.inf}, "SETTING_NOT_FINITE"),
        ({"mesh_max_length_mm": True}, "SETTING_NOT_FINITE"),
        ({"mesh_min_length_mm": -1.0}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_min_length_mm": 20.0}, "SETTING_INCONSISTENT"),
        ({"mesh_element_order": 3}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_element_order": "2"}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_algorithm_2d": "Bogus"}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_algorithm_3d": 1}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_matrix_type": "mumps"}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 0}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 5}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 1.5}, "SETTING_INVALID"),
        ({"solver_timeout_s": 1}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_timeout_s": 10**9}, "SETTING_OUT_OF_BOUNDS"),
        ({"self_weight_enabled": 1}, "SETTING_INVALID"),
        ({"gravity_m_s2": [0, 0, -101]}, "SETTING_OUT_OF_BOUNDS"),
        ({"gravity_m_s2": [0, 0]}, "SETTING_INVALID"),
        ({"gravity_m_s2": [0, 0, math.nan]}, "SETTING_NOT_FINITE"),
        ({"material_id": ""}, "SETTING_INVALID"),
        ({"material_id": 7}, "SETTING_INVALID"),
        ({"fixed": [{"faces": []}]}, "SETTING_INVALID"),
        ({"fixed": [{"faces": [{"face": 0}]}]}, "FACE_UNKNOWN"),
        ({"fixed": [{"faces": [{"face": 1}, {"face": 1}]}]}, "SETTING_INVALID"),
        ({"fixed": [{"faces": [_face()], "extra": 1}]}, "SETTING_UNKNOWN"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 0.0, "direction": [1, 0, 0]}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 5.0, "direction": [0, 0, 0]}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"forces": [{"faces": [_face()], "magnitude_n": math.inf, "direction": [1, 0, 0]}]}, "SETTING_NOT_FINITE"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 5.0, "direction": [1, 0, 0], "reversed": "yes"}]}, "SETTING_INVALID"),
        ({"pressures": [{"faces": [_face()], "magnitude_mpa": -1.0}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"pressures": [{"faces": [_face()], "magnitude_mpa": 1.0, "direction": [1, 0, 0]}]}, "SETTING_UNKNOWN"),
    ],
)
def test_out_of_bounds_and_malformed_values_are_refused(patch: dict, code: str, source: str) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, patch, source, host_cpus=4)
    assert exc.value.code == code


@pytest.mark.parametrize("key", sorted(fem.DEFERRED_SETTINGS))
def test_every_deferred_setting_is_refused_with_its_reason(key: str) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {key: 1}, "chat")
    assert exc.value.code == "SETTING_DEFERRED"
    assert exc.value.detail["reason"] == fem.DEFERRED_SETTINGS[key]


def test_unknown_field_is_refused() -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {"run_this_script": "import os"}, "user")
    assert exc.value.code == "SETTING_UNKNOWN"


def test_unknown_and_stale_faces_are_refused_against_the_inspected_part() -> None:
    known = {1: {"area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 5.0]}}
    ok = fem.apply_patch(None, {"fixed": [{"faces": [_face(1)]}]}, "user", known_faces=known)
    assert ok["values"]["fixed"][0]["faces"][0]["face"] == 1
    with pytest.raises(fem.FemSettingError) as unknown:
        fem.apply_patch(None, {"fixed": [{"faces": [_face(2)]}]}, "user", known_faces=known)
    assert unknown.value.code == "FACE_UNKNOWN"
    moved = {1: {"area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 9.0]}}
    with pytest.raises(fem.FemSettingError) as stale:
        fem.admit_setup(ok["values"], ok["sources"], known_faces=moved)
    assert stale.value.code == "FACE_STALE"
    resized = {1: {"area_mm2": 120.0, "centroid_mm": [0.0, 5.0, 5.0]}}
    assert fem.face_is_stale(_face(1), resized[1])


def test_complete_setup_round_trips() -> None:
    setup = _setup(
        material_id="steel",
        fixed=[{"faces": [_face(1)]}],
        forces=[{"faces": [_face(2)], "magnitude_n": 100.0, "direction": [0, 0, -1]}],
        pressures=[{"faces": [_face(3)], "magnitude_mpa": 2.0, "reversed": True}],
        self_weight_enabled=True,
    )
    again = fem.admit_setup(setup["values"], setup["sources"], host_cpus=4)
    assert again == setup
    assert again["values"]["forces"][0]["reversed"] is False


def test_unit_conversions() -> None:
    assert fem.pa_to_mpa(200e9) == pytest.approx(200000.0)
    assert fem.kg_m3_to_tonne_mm3(7850.0) == pytest.approx(7.85e-9)
    assert fem.m_s2_to_mm_s2(9.81) == pytest.approx(9810.0)


# ---------------------------------------------------------------------------------------------------
# Execution, results, run record and routes against a fake worker.
# ---------------------------------------------------------------------------------------------------

import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
import zipfile  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.core.bootstrap import initialize_storage  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.bluecad.freecad_fem import deck_loads, execution, results  # noqa: E402
from app.modules.bluecad.freecad_fem import service as fem_service  # noqa: E402

BASE = "/workspaces/main/bluecad/freecad-fem"
REAL_WORKER = Path(execution.WORKER_SCRIPT)


def _frd(reaction_scale: float = 1.0) -> str:
    def fixed(value: float) -> str:
        return f"{value:12.5E}"

    lines = ["    1C", "    2C                 4                                     1", " -1" + f"{1:10d}" + fixed(0) + fixed(0) + fixed(0),
             " -1" + f"{2:10d}" + fixed(0) + fixed(10) + fixed(0), " -1" + f"{3:10d}" + fixed(200) + fixed(0) + fixed(0),
             " -1" + f"{4:10d}" + fixed(200) + fixed(10) + fixed(0), " -3",
             "    3C                 4                                     1",
             " -4  DISP        4    1", " -5  D1          1    2    1    0", " -5  D2          1    2    2    0",
             " -5  D3          1    2    3    0", " -5  ALL         1    2    0    0 1ALL"]
    for node, w in ((1, 0.0), (2, 0.0), (3, -1.6), (4, -1.5)):
        lines.append(" -1" + f"{node:10d}" + fixed(0) + fixed(0) + fixed(w))
    lines += [" -3", " -4  STRESS      6    1", " -5  SXX         1    4    1    1", " -5  SYY         1    4    2    2",
              " -5  SZZ         1    4    3    3", " -5  SXY         1    4    1    2", " -5  SYZ         1    4    2    3",
              " -5  SZX         1    4    3    1"]
    for node, sxx in ((1, 60.0), (2, -60.0), (3, 1.0), (4, -1.0)):
        lines.append(" -1" + f"{node:10d}" + fixed(sxx) + fixed(0) + fixed(0) + fixed(0) + fixed(0) + fixed(0))
    lines += [" -3", " 9999"]
    return "\n".join(lines) + "\n"


def _inp(cloads: str = "") -> str:
    return ("*NODE, NSET=Nall\n1, 0, 0, 0\n2, 0, 10, 0\n3, 200, 0, 0\n4, 200, 10, 0\n"
            "*ELEMENT, TYPE=C3D4, ELSET=Eall\n1, 1, 2, 3, 4\n*CLOAD\n" + cloads)


def _dat(force_z: float = 100.0) -> str:
    half = force_z / 2.0
    return ("\n forces (fx,fy,fz) for set FIXED and time  0.1000000E+01\n\n"
            f"         1   0.000000E+00  0.000000E+00  {half:.6E}\n         2   0.000000E+00  0.000000E+00  {half:.6E}\n")


FAKE_WORKER = '''
import json, os, shutil, sys
MODE = {mode!r}
op, job_path, result_path = sys.argv[1:4]
job = json.load(open(job_path))
FRD = {frd!r}
DAT = {dat!r}
def done(payload, code=0):
    json.dump(payload, open(result_path, "w"))
    sys.exit(code)
if MODE == "garbage":
    open(result_path, "w").write("not json"); sys.exit(0)
if MODE == "hang":
    import time; time.sleep(60)
if op == "probe":
    done({{"operation": op, "ok": True, "contract_ok": True, "property_drift": {{}}}})
faces = [{{"face": 1, "surface": "Plane", "area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 5.0], "normal": [-1.0, 0.0, 0.0]}},
         {{"face": 2, "surface": "Plane", "area_mm2": 100.0, "centroid_mm": [200.0, 5.0, 5.0], "normal": [1.0, 0.0, 0.0]}}]
if MODE == "curved":
    faces[1].update(surface="Cylinder", normal=None)
if MODE == "moved" or any(o["alias"] == "Length" for o in job["parameter_overrides"]):
    faces[0]["centroid_mm"] = [0.0, 5.0, 9.0]
if op == "inspect":
    done({{"operation": op, "ok": True, "object": "Beam", "solids": [{{"object": "Beam"}}], "faces": faces,
          "aliases": [{{"sheet": "Params", "alias": "Length", "expression": "200 mm"}}], "volume_mm3": 20000.0}})
if MODE == "recompute":
    done({{"operation": op, "ok": False, "error": {{"code": "FREECAD_RECOMPUTE_FAILED", "message": "recompute failed"}}}}, 1)
os.makedirs("solver", exist_ok=True)
open("solver/job.frd", "w").write(FRD)
if DAT:
    open("solver/job.dat", "w").write(DAT)
open("solver/job.inp", "w").write({inp!r})
open("analysis.FCStd", "wb").write(b"PK fake analysis")
print("fake solver log line")
done({{"operation": op, "ok": True, "object": "Beam", "inp": "solver/job.inp", "frd": "solver/job.frd", "dat": "solver/job.dat" if DAT else None,
      "fixed_set_names": ["FIXED"], "analysis_file": "analysis.FCStd", "volume_mm3": 20000.0, "freecad_version": "1.0.0.0",
      "mesh": {{"nodes": 4, "volumes": 1, "min_quality": {quality!r}, "element_order": 2}}}})
'''


def _install_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mode: str = "ok", dat: str | None = None,
                  quality: float | None = 0.4, frd: str | None = None, runtime_suffix: str = "") -> Path:
    worker = tmp_path / "fake_worker.py"
    worker.write_text(FAKE_WORKER.format(mode=mode, frd=frd or _frd(), dat=_dat() if dat is None else dat, inp=_inp(), quality=quality), encoding="utf-8")
    runtime = tmp_path / f"fake-freecad{runtime_suffix}"
    runtime.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
    runtime.chmod(runtime.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_PATH", str(runtime))
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", hashlib.sha256(runtime.read_bytes()).hexdigest())
    monkeypatch.setattr(execution, "WORKER_SCRIPT", worker)
    registry = tmp_path / "registry.yaml"
    tools = []
    for tool_id, kind, version in (("gmsh", "mesher", "4.15.2"), ("calculix", "fem_solver", "2.22")):
        binary = tmp_path / f"fake-{tool_id}"
        binary.write_text(f"#!/bin/sh\necho {tool_id}\n", encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        tools.append(f"""  - id: {tool_id}
    kind: {kind}
    integration_mode: subprocess
    version_pin: "{version}"
    license: {{spdx: GPL-2.0, boundary: C, verified_date: "2026-10-24"}}
    enabled: true
    entrypoint: {binary}
    binary_sha256: {hashlib.sha256(binary.read_bytes()).hexdigest()}
    provenance_url: https://example.invalid/{tool_id}
    capabilities: [x]
    health_check: null
""")
    registry.write_text("registry_version: bluecad_tool_registry_v0_1\ntools:\n" + "".join(tools), encoding="utf-8")
    monkeypatch.setenv("JARVISOS_BLUECAD_TOOL_REGISTRY", str(registry))
    return worker


def _register_part(tmp_path: Path) -> str:
    body_path = tmp_path / "Beam.FCStd"
    with zipfile.ZipFile(body_path, "w") as archive:
        archive.writestr("Document.xml", "<document/>")
    body = body_path.read_bytes()
    digest = hashlib.sha256(body).hexdigest()
    from app.core.paths import build_paths
    source = build_paths().bluecad_freecad_source_file("main", digest)
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(body)
    return digest


def _full_values() -> dict:
    return {
        "material_id": "pet",
        "fixed": [{"faces": [_face(1)]}],
        "forces": [{"faces": [{"face": 2, "area_mm2": 100.0, "centroid_mm": [200.0, 5.0, 5.0], "normal": [1.0, 0.0, 0.0]}],
                    "magnitude_n": 100.0, "direction": [0, 0, -1]}],
        "mesh_max_length_mm": 5.0,
    }


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    initialize_storage(seed_default=True)
    _install_fake(tmp_path, monkeypatch)
    return tmp_path, _register_part(tmp_path)


def _client() -> TestClient:
    return TestClient(create_app())


def test_job_has_no_free_text_host_paths_and_uses_freecad_units() -> None:
    setup = _setup(**_full_values(), self_weight_enabled=True)
    job = execution.build_job("run", object_name="Beam", overrides=[{"alias": "Length", "expression": "210 mm", "source": "chat"}],
                              setup_values=setup["values"], material={"name": "S", "youngs_modulus_mpa": 2e5, "poisson_ratio": 0.3, "density_tonne_mm3": 7.85e-9},
                              tools={"ccx": {"path": "/opt/ccx", "version": "2.22", "sha256": "a" * 64}, "gmsh": {"path": "/opt/gmsh"}})
    assert job["part"] == "part.FCStd"
    assert job["settings"]["gravity_m_s2"] == pytest.approx([0.0, 0.0, -9810.0])
    assert "material_id" not in job["settings"] and "solver_timeout_s" not in job["settings"]
    assert job["tools"] == {"ccx": {"path": "/opt/ccx"}, "gmsh": {"path": "/opt/gmsh"}}
    outside_tools = json.dumps({k: v for k, v in job.items() if k != "tools"})
    assert "/home" not in outside_tools and "/tmp" not in outside_tools and "/opt" not in outside_tools
    assert job["parameter_overrides"] == [{"alias": "Length", "expression": "210 mm", "source": "chat"}]
    assert "script" not in json.dumps(job).lower() and "ccx_cards" not in job["settings"]


def _load_real_worker():
    spec = importlib.util.spec_from_file_location("freecad_fem_worker_under_test", REAL_WORKER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_worker_accepted_fields_match_the_contract_and_it_imports_nothing_from_the_app() -> None:
    worker = _load_real_worker()
    assert set(worker.ACCEPTED_SETTINGS) | {"material_id", "solver_timeout_s"} == set(fem.EDITABLE_FIELDS)
    assert set(worker.OPERATIONS) == {"probe", "inspect", "run"}
    source = REAL_WORKER.read_text(encoding="utf-8")
    assert "import app" not in source and "from app" not in source and "exec(" not in source and "eval(" not in source
    assert "subprocess" not in source and "os.system" not in source
    # every property the contract declares is one the worker can probe
    assert set(fem.CONTRACT_PROPERTIES) == {"Fem::MaterialCommon", "Fem::ConstraintFixed", "Fem::ConstraintForce",
                                            "Fem::ConstraintPressure", "Fem::ConstraintSelfWeight", "Fem::FemMeshGmsh", "Fem::SolverCcxTools"}


def test_worker_refuses_unknown_job_and_settings_fields(tmp_path: Path) -> None:
    worker = _load_real_worker()
    for job in ({"operation": "run", "script": "import os"}, {"operation": "run", "settings": {"ccx_cards": "*X"}},
                {"operation": "other"}, {"operation": "run", "part": "/etc/passwd"}, {"operation": "run", "object_name": "a;b"}):
        path = tmp_path / "job.json"
        path.write_text(json.dumps(job), encoding="utf-8")
        with pytest.raises(worker.WorkerError) as exc:
            worker._load_job(str(path))
        assert exc.value.code == "FREECAD_FEM_JOB_INVALID"


@pytest.mark.parametrize(
    "job",
    [
        {"material": {"name": "S\n*INCLUDE, INPUT=/x"}},
        {"object_name": "Beam\n"},
        {"parameter_overrides": [{"alias": "Length\n", "expression": "1"}]},
        {"parameter_overrides": [{"alias": "Length", "expression": "1\r*X"}]},
        {"settings": {"solver_matrix_type": "default\u2028*X"}},
        {"settings": {"forces": [{"faces": [{"face": "2\x00"}]}]}},
        {"tools": {"ccx": {"path": "/opt/ccx\x7f"}}},
        {"contract_properties": {"Fem::\tX": []}},
    ],
)
def test_worker_refuses_control_characters_in_any_job_string(tmp_path: Path, job: dict) -> None:
    worker = _load_real_worker()
    path = tmp_path / "job.json"
    path.write_text(json.dumps({"operation": "run", **job}), encoding="utf-8")
    with pytest.raises(worker.WorkerError, match="control characters"):
        worker._load_job(str(path))


def test_the_material_name_never_reaches_the_job_and_stays_in_the_run_record(env) -> None:
    from app.core.database import open_sqlite_connection
    from app.core.paths import build_paths
    from app.modules.materials import service as materials
    from app.modules.materials.models import MaterialCreateRequest

    hostile = "Steel\n*INCLUDE, INPUT=/etc/hostname"
    properties = [{"key": key, "label": key, "value": value, "unit": unit, "source": "test"}
                  for key, value, unit in (("youngs_modulus", 2.0e11, "Pa"), ("poisson_ratio", 0.3, "1"), ("density", 7850.0, "kg/m3"))]
    with open_sqlite_connection() as connection:
        workspace = materials.resolve_materials_workspace_id(connection, "main")
        materials.create_material(connection, workspace, MaterialCreateRequest(material_id="hostile", name=hostile, properties=properties))
    _, digest = env
    with _client() as client:
        _ready_setup(client, digest, material_id="hostile")
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["status"] == "completed" and record["material"]["name"] == hostile
    job = (build_paths().bluecad_freecad_fem_dir("main") / "runs" / record["run_id"] / "job.json").read_text(encoding="utf-8")
    assert "INCLUDE" not in job and json.loads(job)["material"]["name"] == execution.JOB_MATERIAL_NAME


def test_worker_main_writes_typed_error_without_freecad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "job.json").write_text(json.dumps({"operation": "probe", "contract_properties": {}}), encoding="utf-8")
    assert worker.main(["w", "probe", "job.json", "result.json"]) == 1
    payload = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert payload["ok"] is False and payload["error"]["code"] == "FREECAD_FEM_WORKER_FAILED"


def test_runtime_and_tools_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVISOS_FREECAD_PYTHON_PATH", raising=False)
    with pytest.raises(execution.FemExecutionError) as absent:
        execution.resolve_runtime()
    assert absent.value.code == "FREECAD_FEM_RUNTIME_UNAVAILABLE"
    worker = _install_fake(tmp_path, monkeypatch)
    runtime = Path(__import__("os").environ["JARVISOS_FREECAD_PYTHON_PATH"])
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", "0" * 64)
    with pytest.raises(execution.FemExecutionError) as mismatch:
        execution.resolve_runtime()
    assert mismatch.value.code == "FREECAD_FEM_RUNTIME_HASH_MISMATCH"
    monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", hashlib.sha256(runtime.read_bytes()).hexdigest())
    assert execution.resolve_runtime()[0] == runtime
    assert worker.is_file()
    # a Windows runtime is refused even with a correct hash
    _install_fake(tmp_path / "w" if (tmp_path / "w").mkdir() is None else tmp_path, monkeypatch, runtime_suffix=".exe")
    with pytest.raises(execution.FemExecutionError) as windows:
        execution.resolve_runtime()
    assert windows.value.code == "FREECAD_FEM_RUNTIME_UNSUPPORTED"
    # registry tool absent or hash-mismatched
    registry = Path(__import__("os").environ["JARVISOS_BLUECAD_TOOL_REGISTRY"])
    good = registry.read_text(encoding="utf-8")
    first_binary = next(line.split("entrypoint:")[1].strip() for line in good.splitlines() if "entrypoint:" in line)
    Path(first_binary).write_text("tampered", encoding="utf-8")
    with pytest.raises(execution.FemExecutionError) as tampered:
        execution.resolve_tools()
    assert tampered.value.code == "FREECAD_FEM_TOOL_HASH_MISMATCH"
    monkeypatch.setenv("JARVISOS_BLUECAD_TOOL_REGISTRY", str(tmp_path / "missing.yaml"))
    with pytest.raises(execution.FemExecutionError) as gone:
        execution.resolve_tools()
    assert gone.value.code == "FREECAD_FEM_TOOL_UNAVAILABLE"


def test_status_reports_unavailable_without_freecad(isolated_data_root: None, monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_storage(seed_default=True)
    monkeypatch.delenv("JARVISOS_FREECAD_PYTHON_PATH", raising=False)
    with _client() as client:
        body = client.get(f"{BASE}/status").json()
        assert body["ready"] is False and body["code"] == "FREECAD_FEM_RUNTIME_UNAVAILABLE"
        file_sha = "a" * 64
        run = client.post(f"{BASE}/runs", json={"file_sha256": file_sha})
        assert run.status_code == 404  # file check precedes the runtime check; nothing is started
        assert client.get(f"{BASE}/runs").json() == []


def test_routes_status_contract_setup_and_source_is_forced_server_side(env) -> None:
    tmp_path, digest = env
    with _client() as client:
        assert client.get(f"{BASE}/status").json()["ready"] is True
        contract = client.get(f"{BASE}/settings-contract").json()
        assert set(contract["editable"]) == set(fem.EDITABLE_FIELDS) and contract["not_yet_editable"] == fem.DEFERRED_SETTINGS
        fresh = client.get(f"{BASE}/setup", params={"file_sha256": digest}).json()
        assert set(fresh["sources"].values()) == {"default"}
        put = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": 2.0}})
        assert put.status_code == 200 and put.json()["sources"]["mesh_max_length_mm"] == "user"
        for body in ({"file_sha256": digest, "values": {}, "source": "chat"},
                     {"file_sha256": digest, "values": {"mesh_max_length_mm": 2.0}, "sources": {"mesh_max_length_mm": "chat"}}):
            assert client.put(f"{BASE}/setup", json=body).status_code == 422
        bad = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": -1}})
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "SETTING_OUT_OF_BOUNDS"
        deferred = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"contact": True}})
        assert deferred.status_code == 400 and deferred.json()["detail"]["code"] == "SETTING_DEFERRED"
        assert client.get(f"{BASE}/setup", params={"file_sha256": "b" * 64}).status_code == 404
        assert client.get(f"{BASE}/setup", params={"file_sha256": "short"}).status_code == 422
        inspected = client.post(f"{BASE}/setup/inspect", json={"file_sha256": digest})
        assert inspected.status_code == 200 and [f["face"] for f in inspected.json()["faces"]] == [1, 2]
        assert inspected.json()["aliases"][0]["alias"] == "Length"
        unknown_face = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"fixed": [{"faces": [{"face": 9}]}]}})
        assert unknown_face.json()["detail"]["code"] == "FACE_UNKNOWN"


def _ready_setup(client: TestClient, digest: str, **extra) -> None:
    values = {**_full_values(), **extra}
    assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": values}).status_code == 200


def test_run_record_contents_and_rerun_with_one_changed_field(env) -> None:
    tmp_path, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        first = client.post(f"{BASE}/runs", json={"file_sha256": digest})
        assert first.status_code == 201, first.text
        record = first.json()
        assert record["status"] == "completed" and record["verdict"] == "pass"
        assert record["settings"]["sources"]["material_id"] == "user" and record["settings"]["sources"]["solver_cpus"] == "default"
        assert record["part_sha256"] == digest and record["worker_sha256"] == execution.worker_sha256()
        assert {"freecad", "ccx", "gmsh"} == set(record["tools"])
        assert record["tools"]["ccx"]["version"] == "2.22" and len(record["tools"]["ccx"]["sha256"]) == 64
        assert all("path" not in tool for tool in record["tools"].values())
        assert "fake solver log line" in record["log"]
        assert str(tmp_path) not in json.dumps(record)
        res = record["results"]
        assert res["max_displacement"]["value_mm"] == pytest.approx(1.6) and res["max_displacement"]["location_mm"] == [200.0, 0.0, 0.0]
        assert res["max_von_mises"]["value_mpa"] == pytest.approx(60.0) and res["max_von_mises"]["node_id"] in (1, 2)
        assert res["reactions"]["total_force_n"] == pytest.approx([0.0, 0.0, 100.0])
        assert res["equilibrium"]["status"] == "ok" and res["equilibrium"]["residual_relative"] == pytest.approx(0.0, abs=1e-9)
        assert res["utilisation"]["value"] == pytest.approx(60.0 / 55.0)
        assert res["units"]["stress"] == "MPa"
        second_put = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": 2.5}})
        assert second_put.status_code == 200
        second = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
        assert second["run_id"] != record["run_id"]
        assert second["settings"]["values"]["mesh_max_length_mm"] == 2.5 and record["settings"]["values"]["mesh_max_length_mm"] == 5.0
        listing = client.get(f"{BASE}/runs").json()
        assert [item["run_id"] for item in listing] == [second["run_id"], record["run_id"]]
        assert client.get(f"{BASE}/runs/{record['run_id']}").json()["settings"]["values"]["mesh_max_length_mm"] == 5.0
        assert client.get(f"{BASE}/runs/femrun_000000000000").status_code == 404
        assert client.get(f"{BASE}/runs/..%2f..").status_code in (404, 422)
    from app.core.paths import build_paths
    run_dir = build_paths().bluecad_freecad_fem_dir("main") / "runs" / record["run_id"]
    assert (run_dir / "analysis.FCStd").is_file() and (run_dir / "run.json").is_file() and (run_dir / "part.FCStd").is_file()
    assert (run_dir / "part.FCStd").read_bytes() == build_paths().bluecad_freecad_source_file("main", digest).read_bytes()


def test_run_refused_until_setup_and_material_are_complete(env) -> None:
    _, digest = env
    with _client() as client:
        empty = client.post(f"{BASE}/runs", json={"file_sha256": digest})
        assert empty.status_code == 409 and empty.json()["detail"]["code"] == "FREECAD_FEM_SETUP_INCOMPLETE"
        values = _full_values()
        values.pop("material_id")
        client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": values})
        nomat = client.post(f"{BASE}/runs", json={"file_sha256": digest})
        assert nomat.json()["detail"]["code"] == "FREECAD_FEM_MATERIAL_MISSING" and "manca il dato" in nomat.json()["detail"]["message"]
        client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"material_id": "does_not_exist"}})
        assert client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()["detail"]["code"] == "FREECAD_FEM_MATERIAL_NOT_FOUND"
        assert client.get(f"{BASE}/runs").json() == []


def test_material_missing_property_blocks_and_missing_yield_does_not(env, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.materials import service as materials

    real = materials._numeric_prop
    monkeypatch.setattr(materials, "_numeric_prop", lambda card, key: None if key == "youngs_modulus" else real(card, key))
    with pytest.raises(execution.FemExecutionError) as blocked:
        fem_service.material_inputs("main", "pet")
    assert blocked.value.code == "FREECAD_FEM_MATERIAL_INCOMPLETE" and blocked.value.detail["missing"] == ["youngs_modulus"]
    monkeypatch.setattr(materials, "_numeric_prop", lambda card, key: None if key == "yield_strength" else real(card, key))
    ok = fem_service.material_inputs("main", "pet")
    assert ok["yield_strength_mpa"] is None
    assert ok["youngs_modulus_mpa"] == pytest.approx(2900.0) and ok["density_tonne_mm3"] == pytest.approx(1.38e-9)


def test_missing_yield_shows_manca_il_dato_without_blocking(env, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.materials import service as materials

    real = materials._numeric_prop
    monkeypatch.setattr(materials, "_numeric_prop", lambda card, key: None if key == "yield_strength" else real(card, key))
    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["status"] == "completed" and record["results"]["utilisation"] == {"status": "not_evaluated", "reason": "manca il dato", "value": None}


def test_parameter_overrides_go_through_the_492_validator_and_a_changed_part_refuses_stale_faces(env) -> None:
    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        bad = client.post(f"{BASE}/runs", json={"file_sha256": digest, "parameter_overrides": [{"alias": "Length", "expression": "#Other.A"}]})
        assert bad.status_code == 400 and bad.json()["detail"]["code"] == "FREECAD_CROSS_DOCUMENT_REFUSED"
        dup = client.post(f"{BASE}/runs", json={"file_sha256": digest, "parameter_overrides": [{"alias": "L", "expression": "1"}, {"alias": "L", "expression": "2"}]})
        assert dup.status_code == 400 and dup.json()["detail"]["code"] == "FREECAD_INVALID_EDIT"
        sourced = client.post(f"{BASE}/runs", json={"file_sha256": digest, "parameter_overrides": [{"alias": "Width", "expression": "11 mm", "source": "chat"}]})
        assert sourced.status_code == 400  # a source in the body is not accepted as an override key
        changed = client.post(f"{BASE}/runs", json={"file_sha256": digest, "parameter_overrides": [{"alias": "Length", "expression": "210 mm"}]})
        assert changed.status_code == 201
        record = changed.json()
        assert record["status"] == "failed" and record["errors"][0]["code"] == "FACE_STALE" and record["errors"][0]["detail"]["faces"] == [1]
        assert record["parameter_overrides"] == [{"alias": "Length", "expression": "210 mm", "source": "user"}]
        assert record["results"] is None and record["verdict"] is None


@pytest.mark.parametrize(("mode", "code"), [("recompute", "FREECAD_RECOMPUTE_FAILED"), ("garbage", "FREECAD_FEM_WORKER_PROTOCOL_ERROR")])
def test_worker_failures_become_typed_failed_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, code: str) -> None:
    initialize_storage(seed_default=True)
    _install_fake(tmp_path, monkeypatch, mode=mode)
    digest = _register_part(tmp_path)
    with _client() as client:
        _ready_setup(client, digest)
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["status"] == "failed" and record["errors"][0]["code"] == code and record["results"] is None


def test_timeout_kills_the_whole_session_and_is_typed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_storage(seed_default=True)
    _install_fake(tmp_path, monkeypatch, mode="hang")
    digest = _register_part(tmp_path)
    with _client() as client:
        _ready_setup(client, digest, solver_timeout_s=10)
        monkeypatch.setattr(execution, "make_limits", lambda run_dir, timeout: execution.RunLimits(
            wall_seconds=1.0, memory_bytes=2**33, disk_bytes=2**30, output_bytes=2**20, disk_path=run_dir, term_grace_seconds=0.2))
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["status"] == "failed" and record["errors"][0]["code"] == "FREECAD_FEM_TIMEOUT"
    assert record["errors"][0]["detail"]["survivors"] == []


def test_run_fails_closed_before_creating_anything_when_runtime_or_tool_is_bad(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        monkeypatch.setenv("JARVISOS_FREECAD_PYTHON_SHA256", "0" * 64)
        bad = client.post(f"{BASE}/runs", json={"file_sha256": digest})
        assert bad.status_code == 409 and bad.json()["detail"]["code"] == "FREECAD_FEM_RUNTIME_HASH_MISMATCH"
        assert client.get(f"{BASE}/runs").json() == []
        assert client.get(f"{BASE}/status").json()["ready"] is False


def test_the_record_says_running_before_the_worker_starts_and_interrupted_once_the_run_is_gone(
        env, monkeypatch: pytest.MonkeyPatch) -> None:
    class Crash(BaseException):
        """The backend dying mid-run: nothing gets to write a final record."""

    seen = []

    def die(operation, run_dir, *args):
        saved = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        seen.append((saved["status"], fem_service.get_run("main", saved["run_id"])["status"]))
        raise Crash

    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        monkeypatch.setattr(execution, "run_worker", die)
        with pytest.raises(Crash):
            fem_service.start_run("main", digest, None, None, "user")
        assert seen == [("running", "running")]
        listed = client.get(f"{BASE}/runs").json()
        assert [item["status"] for item in listed] == ["interrupted"]
        record = client.get(f"{BASE}/runs/{listed[0]['run_id']}").json()
    assert record["status"] == "interrupted" and record["errors"][0]["code"] == "FREECAD_FEM_RUN_INTERRUPTED"
    assert record["results"] is None and record["finished_at"]


@pytest.mark.parametrize("where", ["_stage", "run_worker"])
def test_an_os_error_ends_as_a_failed_record(env, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    def full(*args):
        raise OSError(28, "No space left on device", "/home/someone/secret/path")

    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        monkeypatch.setattr(fem_service if where == "_stage" else execution, where, full)
        response = client.post(f"{BASE}/runs", json={"file_sha256": digest})
        assert response.status_code == 201, response.text
        saved = client.get(f"{BASE}/runs/{response.json()['run_id']}").json()
    assert saved["status"] == "failed" and saved["errors"][0]["code"] == "FREECAD_FEM_RUN_IO_ERROR"
    assert "No space left" in saved["errors"][0]["message"] and "secret" not in json.dumps(saved)


def test_only_one_run_at_a_time(env) -> None:
    _, digest = env
    assert fem_service._RUN_LOCK.acquire(blocking=False)
    try:
        with _client() as client:
            _ready_setup(client, digest)
            busy = client.post(f"{BASE}/runs", json={"file_sha256": digest})
            assert busy.status_code == 409 and busy.json()["detail"]["code"] == "FREECAD_FEM_BUSY"
    finally:
        fem_service._RUN_LOCK.release()


# ---- results gating --------------------------------------------------------------------------------

def _evaluate(tmp_path: Path, *, dat: str | None, quality: float | None = 0.4, values: dict | None = None,
              frd: str | None = None, fixed_count: int = 1, inp: str | None = None):
    (tmp_path / "r.frd").write_text(_frd() if frd is None else frd, encoding="utf-8")
    dat_path = None
    if dat is not None:
        dat_path = tmp_path / "r.dat"
        dat_path.write_text(dat, encoding="utf-8")
    setup = values or _setup(**_full_values())["values"]
    (tmp_path / "r.inp").write_text(_inp() if inp is None else inp, encoding="utf-8")
    return results.evaluate(frd_path=tmp_path / "r.frd", dat_path=dat_path, inp_path=tmp_path / "r.inp", setup_values=setup, mesh={"min_quality": quality},
                            density_tonne_mm3=7.85e-9, volume_mm3=20000.0, yield_mpa=None, fixed_count=fixed_count,
                            fixed_set_names=["FIXED", "FIXED001"][:fixed_count])


def test_pass_needs_equilibrium_and_mesh_quality_evaluated(tmp_path: Path) -> None:
    assert _evaluate(tmp_path, dat=_dat())["verdict"] == "pass"
    no_dat = _evaluate(tmp_path, dat=None)
    assert no_dat["verdict"] == "incomplete" and no_dat["equilibrium"]["status"] == "not_evaluated"
    no_quality = _evaluate(tmp_path, dat=_dat(), quality=None)
    assert no_quality["verdict"] == "incomplete" and no_quality["mesh"]["quality"]["status"] == "not_evaluated"
    off = _evaluate(tmp_path, dat=_dat(force_z=100.5))
    assert off["verdict"] == "warning" and off["equilibrium"]["status"] == "warning"
    assert off["equilibrium"]["residual_relative"] == pytest.approx(0.005)
    with pytest.raises(results.ResultUnbalancedError):
        _evaluate(tmp_path, dat=_dat(force_z=17.0))
    within = _evaluate(tmp_path, dat=_dat(force_z=100.05))
    assert within["equilibrium"]["status"] == "ok" and within["verdict"] == "pass"
    poor = _evaluate(tmp_path, dat=_dat(), quality=0.01)
    assert poor["verdict"] == "warning" and poor["mesh"]["quality"]["status"] == "warning"


def test_pressure_on_a_curved_face_and_zero_load_are_not_evaluated(tmp_path: Path) -> None:
    curved = _setup(material_id="pet", fixed=[{"faces": [_face(1)]}],
                    pressures=[{"faces": [{"face": 2, "area_mm2": 100.0, "centroid_mm": [0, 0, 0]}], "magnitude_mpa": 1.0}])["values"]
    out = _evaluate(tmp_path, dat=_dat(), values=curved)
    assert out["equilibrium"]["status"] == "not_evaluated" and out["verdict"] == "incomplete"
    planar = _setup(material_id="pet", fixed=[{"faces": [_face(1)]}],
                    pressures=[{"faces": [{"face": 2, "area_mm2": 100.0, "centroid_mm": [0, 0, 0], "normal": [0, 0, 1]}], "magnitude_mpa": 1.0}])["values"]
    assert results.applied_load(planar, None, None)["force_n"] == pytest.approx([0.0, 0.0, -100.0])


def test_self_weight_resultant_and_reversed_force() -> None:
    values = _setup(material_id="pet", fixed=[{"faces": [_face(1)]}], self_weight_enabled=True,
                    forces=[{"faces": [_face(2)], "magnitude_n": 10.0, "direction": [1, 0, 0], "reversed": True}])["values"]
    load = results.applied_load(values, 7.85e-9, 1.0e6)
    assert load["force_n"] == pytest.approx([-10.0, 0.0, -7.85e-9 * 1.0e6 * 9810.0])


def _loaded(**loads):
    return _setup(material_id="pet", fixed=[{"faces": [_face(1)]}], **loads)["values"]


def _z_force(magnitude: float, direction: int) -> dict:
    return {"faces": [_face(2)], "magnitude_n": magnitude, "direction": [0, 0, direction]}


def test_opposed_loads_that_cancel_do_not_refuse_a_correct_run(tmp_path: Path) -> None:
    values = _loaded(forces=[_z_force(100.1, 1), _z_force(200.2, 1), _z_force(300.3, -1)])
    out = _evaluate(tmp_path, dat=_dat(force_z=1.0e-5), values=values)
    assert out["equilibrium"]["status"] == "ok" and out["verdict"] == "pass"
    assert out["equilibrium"]["load_scale_n"] == pytest.approx(600.6)


def test_a_large_squeeze_with_a_tiny_side_force_is_scaled_by_the_squeeze(tmp_path: Path) -> None:
    ends = [{"faces": [{"face": face, "area_mm2": 400.0, "centroid_mm": [0, 0, 0], "normal": [sign, 0, 0]}],
             "magnitude_mpa": 100.0} for face, sign in ((2, 1), (3, -1))]
    values = _loaded(forces=[_z_force(0.01, -1)], pressures=ends)
    out = _evaluate(tmp_path, dat=_dat(force_z=0.0109), values=values)
    assert out["equilibrium"]["status"] == "ok" and out["equilibrium"]["load_scale_n"] == pytest.approx(80000.01)


def test_a_wrong_reaction_under_nearly_cancelling_loads_is_still_refused(tmp_path: Path) -> None:
    values = _loaded(forces=[_z_force(1000.0, -1), _z_force(999.0, 1)])
    assert _evaluate(tmp_path, dat=_dat(force_z=1.0), values=values)["equilibrium"]["status"] == "ok"
    with pytest.raises(results.ResultUnbalancedError):
        _evaluate(tmp_path, dat=_dat(force_z=250.0), values=values)


@pytest.mark.parametrize("bad", ["", "-4  DISP        4    1\n -3\n", "garbage"])
def test_malformed_frd_is_a_parse_error(tmp_path: Path, bad: str) -> None:
    with pytest.raises(results.ResultParseError):
        _evaluate(tmp_path, dat=_dat(), frd=bad)


def test_truncated_frd_is_a_parse_error(tmp_path: Path) -> None:
    truncated = "\n".join(_frd().splitlines()[:-5]) + "\n"
    with pytest.raises(results.ResultParseError):
        _evaluate(tmp_path, dat=_dat(), frd=truncated)


def test_incomplete_reaction_sets_do_not_pass_equilibrium(tmp_path: Path) -> None:
    out = _evaluate(tmp_path, dat=_dat(), fixed_count=2)
    assert out["equilibrium"]["status"] == "not_evaluated"
    assert out["verdict"] != "pass"


def test_reaction_moment_and_per_constraint_sets(tmp_path: Path) -> None:
    out = _evaluate(tmp_path, dat=_dat())
    reactions = out["reactions"]
    assert reactions["per_constraint"][0]["set"] == "FIXED" and reactions["per_constraint"][0]["constraint_index"] == 0
    # nodes 1 and 2 at x=0: moment of fz = 50 at y=0 and y=10 about the origin is Mx = +500
    assert reactions["total_moment_n_mm"] == pytest.approx([500.0, 0.0, 0.0])


def test_short_tensor_failure_is_persisted(env, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path, digest = env
    lines = _frd().splitlines()
    lines[-3] = lines[-3][:-12]
    _install_fake(tmp_path, monkeypatch, frd="\n".join(lines))
    with _client() as client:
        _ready_setup(client, digest)
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
        saved = client.get(f"{BASE}/runs/{record['run_id']}").json()
    assert saved["status"] == "failed"
    assert saved["errors"][0]["code"] == "FREECAD_FEM_RESULT_UNREADABLE"


def test_reactions_ignore_aggregate_and_reject_overlap(tmp_path: Path) -> None:
    aggregate = _dat().replace("FIXED", "ALL")
    assert _evaluate(tmp_path, dat=aggregate)["verdict"] == "incomplete"
    assert _evaluate(tmp_path, dat=aggregate + _dat())["verdict"] == "pass"
    shared = _dat(50) + _dat(50).replace("FIXED", "FIXED001")
    assert _evaluate(tmp_path, dat=shared, fixed_count=2)["verdict"] == "incomplete"


def test_disjoint_supports_are_reported_in_setup_order(tmp_path: Path) -> None:
    second = _dat(40).replace("FIXED", "FIXED001").replace("         1 ", "         3 ").replace("         2 ", "         4 ")
    out = _evaluate(tmp_path, dat=second + _dat(60), fixed_count=2)
    assert out["verdict"] == "pass"
    assert [r["force_n"][2] for r in out["reactions"]["per_constraint"]] == [60, 40]


def test_load_on_a_support_node_is_added_back_to_force_and_moment(tmp_path: Path) -> None:
    # 100 N down, 10 N of it on support node 1: CalculiX prints RF = reaction + load, here 40 and 50 N.
    dat = _dat(100).replace("0.000000E+00  5.000000E+01", "0.000000E+00  4.000000E+01", 1)
    out = _evaluate(tmp_path, dat=dat, inp=_inp("3,3,-90\n*CLOAD\n1,3,-6\n1,3,-4\n"))
    assert out["reactions"]["total_force_n"] == pytest.approx([0.0, 0.0, 100.0])
    assert out["reactions"]["total_moment_n_mm"] == pytest.approx([500.0, 0.0, 0.0])
    assert out["equilibrium"]["residual_relative"] == pytest.approx(0.0, abs=1e-9) and out["verdict"] == "pass"


def test_a_node_in_two_constraints_is_counted_once(tmp_path: Path) -> None:
    first = _dat(80)  # nodes 1 and 2, 40 N each
    second = ("\n forces (fx,fy,fz) for set FIXED001 and time 1.0\n\n"
              "         2   0.0 0.0 4.000000E+01\n         3   0.0 0.0 2.000000E+01\n")
    out = _evaluate(tmp_path, dat=first + second, fixed_count=2, inp=_inp("4,3,-100\n"))
    per = out["reactions"]["per_constraint"]
    assert [p["force_n"][2] for p in per] == [80.0, 20.0]
    assert [p["shared_nodes_counted_earlier"] for p in per] == [0, 1]
    assert out["reactions"]["total_force_n"][2] == 100.0 and out["equilibrium"]["status"] == "ok"


@pytest.mark.parametrize(("inp", "reason"), [
    (_inp() + "*DFLUX\n1,BF,1\n", "DFLUX"),
    (_inp() + "*DLOAD\n1,CENTRIF,1,0,0,0,0,0,1\n", "CENTRIF"),
    (_inp() + "*DLOAD\nMissing,GRAV,9810,0,0,-1\n", "non è leggibile"),
    (_inp("FIXED,3,-1\n"), "insieme"),
    (_inp().replace("C3D4", "C3D8"), "C3D8"),
    (_inp() + "*CLOAD, OP=NEW\n3,3,-1\n", "parametri"),
    (_inp() + "*DLOAD, OP=NEW\n1,P1,0\n", "parametri"),
    (_inp() + "*DENSITY\n1e-9\n*DENSITY\n2e-9\n*DLOAD\n1,GRAV,0,0,0,-1\n", "densità"),
    (_inp() + "*ELSET, ELSET=Espan, GENERATE\n1, 1, 1\n", "GENERATE"),
])
def test_a_load_that_cannot_be_corrected_leaves_equilibrium_not_evaluated(tmp_path: Path, inp: str, reason: str) -> None:
    out = _evaluate(tmp_path, dat=_dat(), inp=inp)
    assert out["equilibrium"]["status"] == "not_evaluated" and reason in out["equilibrium"]["reason"]
    assert out["reactions"]["total_force_n"] is None and out["reactions"]["per_constraint"] == []
    assert out["verdict"] == "incomplete"


# One curved 10-node tetrahedron; the expected sums are what CalculiX 2.21 put on the free nodes (2,3,4,6,7,9,10)
# when nodes 1, 5 and 8 were fixed (read back from its reactions).
CURVED_TET = ((0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 0, 10), (5.3, -1.2, -0.9), (6.4, 6.1, 0.2), (-1.0, 5.4, 0.6),
              (-0.7, -0.8, 5.1), (6.0, 0.3, 5.9), (0.4, 6.2, 6.1))


@pytest.mark.parametrize(("card", "expected"), [
    ("EALL,GRAV,2,0,0,-1", [0.0, 0.0, -508.6282]),
    ("1,P1,3", [3.4712, -10.3822, 166.4844]),
    ("1,P2,3", [-18.8089, 78.0296, -19.5319]),
    ("1,P3,3", [-186.0, -176.0, -186.0]),
    ("1,P4,3", [131.7867, -22.24, -25.4178]),
])
def test_curved_element_loads_are_lumped_as_calculix_does(tmp_path: Path, card: str, expected: list[float]) -> None:
    deck = tmp_path / "tet.inp"
    deck.write_text("*Node, NSET=Nall\n" + "".join(f"{i}, {x}, {y}, {z}\n" for i, (x, y, z) in enumerate(CURVED_TET, 1))
                    + "*Element, TYPE=C3D10, ELSET=Evolumes\n1, 1,2,3,4,5,6,7,\n8,9,10\n*ELSET, ELSET=Eall\nEvolumes\n"
                    + f"*DENSITY\n1.0\n*DLOAD\n{card}\n", encoding="utf-8")
    loads = deck_loads.external_loads(deck, {2, 3, 4, 6, 7, 9, 10})
    assert [sum(v[i] for v in loads.values()) for i in range(3)] == pytest.approx(expected, abs=2e-4)


def test_duplicate_displacement_cannot_overwrite_peak(tmp_path: Path) -> None:
    lines = _frd().splitlines()
    start = next(i for i, line in enumerate(lines) if "DISP" in line)
    end = lines.index(" -3", start)
    lines.insert(end, lines[end - 2][:13] + f"{0:12.5E}" * 3)
    with pytest.raises(results.ResultParseError, match="duplicate DISP"):
        _evaluate(tmp_path, dat=_dat(), frd="\n".join(lines))


def test_total_force_header_preserves_nodal_reactions(tmp_path: Path) -> None:
    total = "\n total force (fx,fy,fz) for set FIXED and time 1.0\n 0 0 100\n"
    assert _evaluate(tmp_path, dat=_dat() + total)["verdict"] == "pass"


def test_curved_pressure_cannot_use_client_normal(env, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_path, digest = env
    _install_fake(tmp_path, monkeypatch, mode="curved")
    face = _full_values()["forces"][0]["faces"][0]
    face["normal"] = [0, 0, 1]
    with _client() as client:
        _ready_setup(client, digest, forces=[], pressures=[{"faces": [face], "magnitude_mpa": 1.0}])
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["settings"]["values"]["pressures"][0]["faces"][0]["normal"] is None
    assert record["results"]["equilibrium"]["status"] == "not_evaluated"
    assert record["verdict"] == "incomplete"


def test_worker_traceback_paths_are_masked(tmp_path: Path) -> None:
    text = f'File "{execution.WORKER_SCRIPT}", line 1\nFile "/opt/example/lib/tool.py", line 2'
    assert fem_service._mask(text, tmp_path) == 'File "<worker>", line 1\nFile "<path>", line 2'


@pytest.mark.parametrize("field", ["DISP", "STRESS"])
def test_static_run_rejects_repeated_result_blocks(tmp_path: Path, field: str) -> None:
    lines = _frd().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(" -4") and field in line)
    block = lines[start:lines.index(" -3", start) + 1]
    with pytest.raises(results.ResultParseError, match="repeated"):
        _evaluate(tmp_path, dat=_dat(), frd="\n".join(lines[:-1] + block + lines[-1:]))


# ---- defects exposed by the real run on FreeCAD 1.1.4 ------------------------------------------------

def test_env_points_the_bundled_python_at_freecad_libraries(tmp_path: Path) -> None:
    runtime = tmp_path / "usr" / "bin" / "python"
    runtime.parent.mkdir(parents=True)
    runtime.write_text("", encoding="utf-8")
    assert "PYTHONPATH" not in execution._env(tmp_path / "run", runtime)
    lib = tmp_path / "usr" / "lib"
    lib.mkdir()
    (lib / "FreeCAD.so").write_text("", encoding="utf-8")
    assert execution._env(tmp_path / "run", runtime)["PYTHONPATH"] == str(lib.resolve())


def _doc_object(name: str, shape, *, kind: str = "Part::Feature", users: list | None = None):
    return SimpleNamespace(Name=name, Shape=shape, InList=users or [], isDerivedFrom=lambda other, k=kind: other == k)


def test_worker_picks_the_solid_not_its_container_or_a_fem_mesh_object() -> None:
    worker = _load_real_worker()
    shape = SimpleNamespace(isNull=lambda: False, Solids=[object()])
    beam = _doc_object("Beam", shape)
    container = _doc_object("Cont", shape, kind="App::Part")  # an App::Part shows its child's solid as its own Shape
    mesh = _doc_object("Mesh", beam, kind="Fem::FemMeshObject")  # a mesh object's Shape is a link, not a shape
    beam.InList = [container, mesh]
    copy = _doc_object(worker.FEM_SOLID, shape)
    doc = SimpleNamespace(Objects=[container, beam, mesh, copy])
    assert worker._solid(doc, None) is beam
    assert worker._solid(doc, "Beam") is beam
    with pytest.raises(worker.WorkerError):
        worker._solid(doc, "Cont")


def test_worker_skips_folders_and_link_array_elements() -> None:
    worker = _load_real_worker()
    shape = SimpleNamespace(isNull=lambda: False, Solids=[object()])
    beam = _doc_object("Beam", shape)
    folder = _doc_object("Folder", shape, kind="App::DocumentObjectGroup")
    element = _doc_object("Link_i0", shape, kind="App::LinkElement")
    beam.InList = [folder]
    doc = SimpleNamespace(Objects=[folder, beam, element])
    assert worker._solid(doc, None) is beam
    for name in ("Folder", "Link_i0"):
        with pytest.raises(worker.WorkerError) as refused:
            worker._solid(doc, name)
        assert refused.value.code == "FREECAD_FEM_SOLID_MISSING"


@pytest.mark.parametrize(("contained", "placement"), [(False, "link"), (True, "container*link")])
def test_worker_places_a_link_which_has_no_global_placement(contained: bool, placement: str) -> None:
    worker = _load_real_worker()

    class Placement(str):
        def multiply(self, other):
            return f"{self}*{other}"

    container = SimpleNamespace(getGlobalPlacement=lambda: Placement("container"))
    link = SimpleNamespace(Shape=SimpleNamespace(copy=lambda: SimpleNamespace(Placement="link")),
                           getParentGeoFeatureGroup=lambda: container if contained else None)
    assert worker._global_shape(link).Placement == placement


def test_worker_requests_nodal_reactions_for_fixed_sets_only(tmp_path: Path) -> None:
    deck = tmp_path / "Mesh.inp"
    deck.write_text("*NODE PRINT, NSET=FIXED, TOTALS=ONLY\nRF\n*NODE PRINT, NSET=OTHER, TOTALS=ONLY\nRF\n", encoding="utf-8")
    _load_real_worker()._request_nodal_reactions(str(deck), ["FIXED"])
    assert deck.read_text(encoding="utf-8") == "*NODE PRINT, NSET=FIXED\nRF\n*NODE PRINT, NSET=OTHER, TOTALS=ONLY\nRF\n"


def test_worker_self_weight_uses_magnitude_and_unit_direction() -> None:
    obj = SimpleNamespace()
    _load_real_worker()._set_self_weight(obj, [0.0, 3000.0, -4000.0], lambda *c: c)
    assert obj.GravityAcceleration == "5000.0 mm/s^2"
    assert obj.GravityDirection == pytest.approx((0.0, 0.6, -0.8))


def test_worker_mesh_optimises_curved_second_order_elements() -> None:
    worker, mesh = _load_real_worker(), SimpleNamespace()
    worker._set_mesh(mesh, "part", {"mesh_element_order": 2, "mesh_max_length_mm": 10.0})
    assert (mesh.Shape, mesh.ElementOrder, mesh.HighOrderOptimize) == ("part", "2nd", "Optimization")
    worker._set_mesh(mesh, "part", {"mesh_element_order": 1})
    assert (mesh.ElementOrder, mesh.HighOrderOptimize) == ("1st", "None")


def test_native_mesh_settings_are_listed_fixed_and_recorded_when_a_run_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("solver_matrix_type_pastix", "solver_matrix_type_pardiso", "high_order_optimize", "gmsh_optimize_std",
                "gmsh_optimize_netgen", "gmsh_threads"):
        assert fem.settings_contract()["not_yet_editable"][key]
    for solver in ("pastix", "pardiso"):
        with pytest.raises(fem.FemSettingError) as refused:
            fem.apply_patch(None, {"solver_matrix_type": solver}, "chat")
        assert refused.value.code == "SETTING_DEFERRED" and "not linked" in refused.value.detail["reason"]
    worker = _load_real_worker()
    for order in (1, 2):
        mesh = SimpleNamespace()
        worker._set_mesh(mesh, "part", {"mesh_element_order": order})
        fixed = fem.fixed_native_settings({"mesh_element_order": order, "solver_cpus": 1})
        for prop in ("HighOrderOptimize", "OptimizeStd", "OptimizeNetgen"):
            assert getattr(mesh, prop) == fixed[f"Fem::FemMeshGmsh.{prop}"]
    initialize_storage(seed_default=True)
    _install_fake(tmp_path, monkeypatch, mode="recompute")
    digest = _register_part(tmp_path)
    with _client() as client:
        _ready_setup(client, digest)
        record = client.post(f"{BASE}/runs", json={"file_sha256": digest}).json()
    assert record["status"] == "failed"
    assert record["fixed_native_settings"]["Fem::FemMeshGmsh.HighOrderOptimize"] == "Optimization"
    assert record["fixed_native_settings"]["gmsh General.NumThreads"] == 1


def test_worker_gmsh_uses_the_chosen_threads_and_logs_at_info_level() -> None:
    written = {}
    group = SimpleNamespace(SetBool=lambda *a: None, SetString=written.__setitem__, SetInt=written.__setitem__)
    _load_real_worker()._set_prefs(SimpleNamespace(ParamGet=lambda path: group), {"ccx": {"path": "ccx"}, "gmsh": {"path": "gmsh"}}, 3)
    assert written["NumOfThreads"] == 3 and written["LogVerbosity"] == "4"


class _FakeGmsh:
    ExitStatus = SimpleNamespace(NormalExit=0)

    def __init__(self, output: bytes, code: int, status: int = 0) -> None:
        self.output, self.code, self.status, self.working_dir = output, code, status, None

    def update_mesh_data(self) -> None: ...
    def get_gmsh_command(self) -> None: ...
    def write_gmsh_input_files(self) -> None: ...

    def get_tmp_file_paths(self, directory: str, create: bool) -> None:
        self.working_dir = directory

    def compute(self):
        return self

    def waitForFinished(self, timeout: int) -> bool:  # noqa: N802 - QProcess
        return True

    def readAllStandardOutput(self):  # noqa: N802
        return SimpleNamespace(data=lambda: self.output)

    def readAllStandardError(self):  # noqa: N802
        return SimpleNamespace(data=lambda: b"")

    def exitStatus(self) -> int:  # noqa: N802
        return self.status

    def exitCode(self) -> int:  # noqa: N802
        return self.code


@pytest.mark.parametrize(("output", "code", "status", "message"), [
    (b"Info    : Meshing 3D...\nError   : PLC Error\n", 1, 0, "PLC Error"),
    (b"Error   : bad face\n", 0, 0, "bad face"),
    (b"Info    : Meshing 3D...\n", 1, 0, "exit code 1"),
    (b"", 0, 1, "did not finish"),
])
def test_worker_gmsh_errors_fail_the_run_and_its_output_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str], output: bytes,
                                                                  code: int, status: int, message: str) -> None:
    monkeypatch.chdir(tmp_path)
    worker, gmsh = _load_real_worker(), _FakeGmsh(output, code, status)
    with pytest.raises(worker.WorkerError, match=message) as failed:
        worker._make_mesh(gmsh)
    assert failed.value.code == "FREECAD_FEM_MESH_FAILED"
    assert gmsh.working_dir == str(tmp_path / "mesh") and output.decode() in capsys.readouterr().out


def test_worker_scratch_files_stay_in_the_run_directory_and_are_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fake_worker.py"
    script.write_text("import json, os, tempfile\n"
                      "path = tempfile.mkstemp(prefix='fcfem_')[1]\n"
                      "json.dump({'ok': True, 'scratch': path}, open('result.json', 'w'))\n", encoding="utf-8")
    monkeypatch.setattr(execution, "WORKER_SCRIPT", script)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    limits = execution.RunLimits(wall_seconds=30, memory_bytes=2**30, disk_bytes=2**30, output_bytes=2**20, disk_path=run_dir)
    result = execution.run_worker("run", run_dir, {}, limits, Path(sys.executable))
    assert Path(result["scratch"]).parent == run_dir / "tmp" and not (run_dir / "tmp").exists()


def test_worker_caps_ccx_threads_at_the_chosen_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NUMBER_OF_CPUS", raising=False)
    monkeypatch.delenv("CCX_NPROC_EQUATION_SOLVER", raising=False)
    group = SimpleNamespace(SetBool=lambda *a: None, SetString=lambda *a: None, SetInt=lambda *a: None)
    freecad = SimpleNamespace(ParamGet=lambda path: group)
    _load_real_worker()._set_prefs(freecad, {"ccx": {"path": "ccx"}, "gmsh": {"path": "gmsh"}}, 8)
    assert os.environ["NUMBER_OF_CPUS"] == "8"
    assert os.environ["CCX_NPROC_EQUATION_SOLVER"] == "1"  # threaded SPOOLES returned wrong displacements


def test_worker_keeps_the_solver_output_in_the_log_when_it_fails(capsys: pytest.CaptureFixture[str]) -> None:
    worker = _load_real_worker()
    fea = SimpleNamespace(ccx_run=lambda: 201, ccx_stdout="*ERROR nonpositive jacobian", ccx_stderr="")
    with pytest.raises(worker.WorkerError):
        worker._solve_and_load(fea)
    assert "nonpositive jacobian" in capsys.readouterr().out


def test_worker_probe_reads_enumerations_from_the_object_it_made(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()

    def make(doc):  # FreeCAD's TypeId of a Python feature differs from the contract's type name
        return SimpleNamespace(TypeId="Fem::FeaturePython", PropertiesList=["Algorithm2D"],
                               getEnumerationsOfProperty=lambda prop: ["Automatic"])

    names = ("makeMaterialSolid", "makeConstraintFixed", "makeConstraintForce", "makeConstraintPressure",
             "makeConstraintSelfWeight", "makeMeshGmsh", "makeSolverCalculiXCcxTools")
    monkeypatch.setitem(sys.modules, "ObjectsFem", SimpleNamespace(**dict.fromkeys(names, make)))
    freecad = SimpleNamespace(newDocument=lambda name: SimpleNamespace(Name=name), closeDocument=lambda name: None,
                              Version=lambda: ["1", "1", "4", ""])
    monkeypatch.setattr(worker, "_freecad", lambda: freecad)
    result = worker._probe({"contract_properties": {"Fem::FemMeshGmsh": ["Algorithm2D"]}})
    assert result["contract_ok"] and result["enumerations"] == {"Fem::FemMeshGmsh.Algorithm2D": ["Automatic"]}


# ---- protections: containment, integrity and limits --------------------------------------------------

def test_result_paths_from_the_worker_stay_inside_the_run_directory(tmp_path: Path) -> None:
    run_dir, outside = tmp_path / "run", tmp_path / "outside"
    (run_dir / "solver").mkdir(parents=True)
    outside.mkdir()
    (run_dir / "solver" / "job.frd").write_text("x", encoding="utf-8")
    (outside / "job.frd").write_text("x", encoding="utf-8")
    (run_dir / "link.frd").symlink_to(run_dir / "solver" / "job.frd")
    (run_dir / "away").symlink_to(outside)
    assert fem_service._inside(run_dir, "solver/job.frd") == run_dir / "solver" / "job.frd"
    for bad in (str(run_dir / "solver" / "job.frd"), "solver/../solver/job.frd", "../outside/job.frd", "link.frd", "away/job.frd",
                "", None, 7):
        with pytest.raises(execution.FemExecutionError) as refused:
            fem_service._inside(run_dir, bad)
        assert refused.value.code == "FREECAD_FEM_WORKER_PROTOCOL_ERROR"


# Stands in for FreeCAD waiting on Gmsh or ccx: a child process that outlives its parent unless something kills it.
_SLOW_FREECAD = """import os, subprocess, time
child = subprocess.Popen(["sleep", "60"])
with open("pids.tmp", "w") as handle:
    handle.write(f"{os.getpid()} {child.pid}")
os.replace("pids.tmp", "pids")
time.sleep(60)
"""
_BACKEND = """import sys
from pathlib import Path
from app.modules.bluecad.freecad_fem import execution
run_dir = Path(sys.argv[1])
limits = execution.RunLimits(wall_seconds=60, memory_bytes=2**30, disk_bytes=2**30, output_bytes=2**20, disk_path=run_dir)
execution.run_worker("probe", run_dir, {"operation": "probe"}, limits, Path(sys.argv[2]))
"""


def _fake_runtime(tmp_path: Path, freecad_module: str) -> Path:
    """A runtime whose Python finds a stand-in FreeCAD, so the real worker script runs."""
    (tmp_path / "fake").mkdir()
    (tmp_path / "fake" / "FreeCAD.py").write_text(freecad_module, encoding="utf-8")
    runtime = tmp_path / "python"
    runtime.write_text(f'#!/bin/sh\nPYTHONPATH="{tmp_path / "fake"}" exec "{sys.executable}" "$@"\n', encoding="utf-8")
    runtime.chmod(0o755)
    return runtime


def _running(pid: int) -> bool:
    try:
        line = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return line[line.rfind(")") + 2] != "Z"


def _wait_for(condition, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


def test_the_worker_and_its_tools_stop_when_the_backend_is_killed(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    runtime = _fake_runtime(tmp_path, _SLOW_FREECAD)
    backend = subprocess.Popen([sys.executable, "-c", _BACKEND, str(run_dir), str(runtime)],  # noqa: S603
                               env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    pids: list[int] = []
    try:
        assert _wait_for((run_dir / "pids").exists, 30)
        pids = [int(pid) for pid in (run_dir / "pids").read_text().split()]
        assert all(map(_running, pids))
        backend.kill()
        backend.wait()
        assert _wait_for(lambda: not any(map(_running, pids))), [pid for pid in pids if _running(pid)]
    finally:
        backend.kill()
        backend.wait()
        for pid in pids:
            if _running(pid):
                os.kill(pid, signal.SIGKILL)


def test_the_watcher_does_not_hold_up_a_worker_that_ends_by_itself(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    runtime = _fake_runtime(tmp_path, "raise ImportError('stand-in failure')\n")
    limits = execution.RunLimits(wall_seconds=30, memory_bytes=2**30, disk_bytes=2**30, output_bytes=2**20, disk_path=run_dir)
    result = execution.run_worker("probe", run_dir, {"operation": "probe"}, limits, runtime)
    assert result["ok"] is False and "stand-in failure" in result["error"]["message"]
    assert result["_usage"]["output_open"] is False and result["_usage"]["elapsed_seconds"] < 10


@pytest.mark.parametrize("tamper", ["content", "file_symlink", "directory_symlink"])
def test_a_tampered_or_symlinked_source_file_is_refused(env, tamper: str) -> None:
    from app.core.paths import build_paths

    tmp_path, digest = env
    source = build_paths().bluecad_freecad_source_file("main", digest)
    body = source.read_bytes()
    if tamper == "content":
        source.write_bytes(body + b"x")
    elif tamper == "file_symlink":
        (tmp_path / "elsewhere.FCStd").write_bytes(body)
        source.unlink()
        source.symlink_to(tmp_path / "elsewhere.FCStd")
    else:
        real = tmp_path / "moved"
        source.parent.rename(real)
        source.parent.symlink_to(real)
    with pytest.raises(execution.FemExecutionError) as refused:
        fem_service.get_setup("main", digest)
    assert refused.value.code == ("FREECAD_FILE_INVALID" if tamper == "content" else "FREECAD_FILE_NOT_FOUND")


def _call_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, **limits) -> dict:
    worker = tmp_path / "scripted_worker.py"
    worker.write_text(script, encoding="utf-8")
    monkeypatch.setattr(execution, "WORKER_SCRIPT", worker)
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    values = {"wall_seconds": 30, "memory_bytes": 2**30, "disk_bytes": 2**30, "output_bytes": 2**20, **limits}
    return execution.run_worker("run", run_dir, {}, execution.RunLimits(disk_path=run_dir, **values), Path(sys.executable))


OK_RESULT = "open('result.json', 'w').write('{\"ok\": true}')\n"


def test_the_worker_gets_a_minimal_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_TEST_API_KEY", "not-for-the-worker")
    result = _call_worker(tmp_path, monkeypatch, "import json, os\n"
                          "json.dump({'ok': True, 'env': sorted(os.environ)}, open('result.json', 'w'))\n")
    allowed = {"PATH", "PYTHONPATH", "TMPDIR", "HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
               "QT_QPA_PLATFORM", "LANG", "LC_ALL", "PYTHONIOENCODING", "OMP_NUM_THREADS",
               "JARVIS_FEM_LIFELINE"}
    assert set(result["env"]) - {"LC_CTYPE"} <= allowed


def test_a_result_left_by_an_earlier_call_is_never_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "result.json").write_text('{"ok": true}', encoding="utf-8")
    with pytest.raises(execution.FemExecutionError) as refused:
        _call_worker(tmp_path, monkeypatch, "pass\n")
    assert refused.value.code == "FREECAD_FEM_WORKER_PROTOCOL_ERROR"


def test_a_symlinked_or_oversized_result_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "planted.json").write_text('{"ok": true}', encoding="utf-8")
    with pytest.raises(execution.FemExecutionError):
        _call_worker(tmp_path, monkeypatch, f"import os\nos.symlink({str(tmp_path / 'planted.json')!r}, 'result.json')\n")
    monkeypatch.setattr(execution, "MAX_RESULT_BYTES", 8)
    with pytest.raises(execution.FemExecutionError) as refused:
        _call_worker(tmp_path, monkeypatch, OK_RESULT)
    assert refused.value.code == "FREECAD_FEM_WORKER_PROTOCOL_ERROR"


def test_a_resource_limit_is_a_typed_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(execution.FemExecutionError) as limit:
        _call_worker(tmp_path, monkeypatch, OK_RESULT + "print('x' * 100000)\n", output_bytes=100)
    assert limit.value.code == "FREECAD_FEM_LIMIT"


@pytest.mark.parametrize(("free", "code"), [(2**60, None), (2**20, "FREECAD_FEM_HOST_RESOURCES")])
def test_run_limits_are_capped_and_have_a_floor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free: int, code: str | None) -> None:
    monkeypatch.setattr(execution, "read_host", lambda root: None)
    monkeypatch.setattr(execution, "host_ceilings", lambda host: {"memory_bytes": free, "disk_bytes": free})
    if code is None:
        limits = execution.make_limits(tmp_path, 60)
        assert (limits.memory_bytes, limits.disk_bytes) == (execution.MAX_MEMORY_BYTES, execution.MAX_DISK_BYTES)
        return
    with pytest.raises(execution.FemExecutionError) as refused:
        execution.make_limits(tmp_path, 60)
    assert refused.value.code == code


def test_inspect_is_refused_while_another_analysis_runs(env) -> None:
    _, digest = env
    assert fem_service._RUN_LOCK.acquire(blocking=False)
    try:
        with _client() as client:
            busy = client.post(f"{BASE}/setup/inspect", json={"file_sha256": digest})
            assert busy.status_code == 409 and busy.json()["detail"]["code"] == "FREECAD_FEM_BUSY"
    finally:
        fem_service._RUN_LOCK.release()


@pytest.mark.parametrize("damage", ["node_count", "missing_field_node", "no_terminator"])
def test_an_incomplete_frd_is_a_parse_error(tmp_path: Path, damage: str) -> None:
    lines, mesh_nodes = _frd().splitlines(), 4
    if damage == "node_count":
        mesh_nodes = 5
    elif damage == "missing_field_node":
        del lines[next(i for i, line in enumerate(lines) if "DISP" in line) + 5]
    else:
        lines.remove(" 9999")
    (tmp_path / "r.frd").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(results.ResultParseError):
        results.evaluate(frd_path=tmp_path / "r.frd", dat_path=None, inp_path=None, setup_values=_setup(**_full_values())["values"],
                         mesh={"nodes": mesh_nodes}, density_tonne_mm3=None, volume_mm3=None, yield_mpa=None, fixed_count=1,
                         fixed_set_names=["FIXED"])


def test_a_repeated_reaction_set_is_not_evaluated(tmp_path: Path) -> None:
    assert _evaluate(tmp_path, dat=_dat() + _dat())["equilibrium"]["status"] == "not_evaluated"


# ---- protections inside the worker, against a fake FreeCAD -------------------------------------------

class _Stop(Exception):
    """Raised at the mesh step: everything the job asked for has been built."""


def _fake_freecad(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, worker, *, state: tuple = ()) -> SimpleNamespace:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "part.FCStd").write_bytes(b"PK")
    for name in ("NUMBER_OF_CPUS", "CCX_NPROC_EQUATION_SOLVER"):
        monkeypatch.setenv(name, "")
    seen = SimpleNamespace(prefs={}, made={}, sheet_edits=[])

    def add(kind: str, name: str):
        obj = SimpleNamespace(Name=name, TypeId=kind, State=[], InList=[], addObject=lambda item: None)
        seen.made[name] = seen.made[kind] = obj
        doc.Objects.append(obj)
        return obj

    point = SimpleNamespace(x=0.0, y=0.0, z=0.0)
    face = SimpleNamespace(Surface=object(), Area=1.0, CenterOfMass=point)
    shape = SimpleNamespace(isNull=lambda: False, Solids=[object()], Faces=[face, face], Volume=1.0)
    beam = SimpleNamespace(Name="Beam", TypeId="Part::Feature", Shape=shape, InList=[], State=list(state),
                           isDerivedFrom=lambda kind: False, getParentGeoFeatureGroup=lambda: None,
                           getGlobalPlacement=lambda: None)
    def cell_value(cell: str):
        text = seen.sheet_edits[-1][1] if seen.sheet_edits else "200 mm"
        unit = {"mm": (1, 0, 0), "kg": (0, 1, 0), "deg": (0, 0, 1)}.get(text.split()[-1])
        return float(text.split()[0]) if unit is None else SimpleNamespace(Unit=SimpleNamespace(Signature=unit))

    sheet = SimpleNamespace(Name="Params", TypeId="Spreadsheet::Sheet", State=[], InList=[], isDerivedFrom=lambda kind: False,
                            getCellFromAlias={"Length": "A1"}.get, get=cell_value,
                            set=lambda cell, text: seen.sheet_edits.append((cell, text)))
    doc = SimpleNamespace(Name="d", Objects=[beam, sheet], addObject=add, recompute=lambda: None)
    seen.beam = beam

    def group(path: str):
        values = seen.prefs.setdefault(path.rsplit("/", 1)[-1], {})
        return SimpleNamespace(SetBool=values.__setitem__, SetString=values.__setitem__, SetInt=values.__setitem__)

    monkeypatch.setattr(worker, "_freecad", lambda: SimpleNamespace(ParamGet=group, openDocument=lambda name: doc,
                                                                      Vector=lambda *c: c))
    makers = ("Analysis", "SolverCalculiXCcxTools", "MaterialSolid", "ConstraintFixed", "ConstraintForce",
              "ConstraintPressure", "ConstraintSelfWeight", "MeshGmsh")
    fem_objects = {"make" + kind: lambda doc_, name="Mesh", kind=kind: add(kind, name) for kind in makers}
    monkeypatch.setitem(sys.modules, "ObjectsFem", SimpleNamespace(**fem_objects))
    monkeypatch.setitem(sys.modules, "femmesh", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "femmesh.gmshtools", SimpleNamespace(GmshTools=lambda mesh: None))
    monkeypatch.setitem(sys.modules, "femtools", SimpleNamespace(ccxtools=None))
    monkeypatch.setattr(worker, "_probe", lambda job: {"contract_ok": True, "property_drift": {}})

    def stop(tool):
        raise _Stop

    monkeypatch.setattr(worker, "_make_mesh", stop)
    return seen


def _worker_job(**settings) -> dict:
    values = {"fixed": [{"faces": [{"face": 1}]}], "solver_cpus": 2, **settings}
    return {"operation": "run", "object_name": None, "parameter_overrides": [], "settings": values,
            "material": {"name": "JarvisMaterial", "youngs_modulus_mpa": 2.0e5, "poisson_ratio": 0.3, "density_tonne_mm3": 7.85e-9},
            "tools": {"ccx": {"path": "/pinned/ccx"}, "gmsh": {"path": "/pinned/gmsh"}}}


def test_worker_builds_loads_material_and_tool_paths_from_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()
    seen = _fake_freecad(monkeypatch, tmp_path, worker)
    job = _worker_job(forces=[{"faces": [{"face": 2}], "magnitude_n": 100.0, "direction": [0, 3, -4], "reversed": True}],
                      pressures=[{"faces": [{"face": 2}], "magnitude_mpa": 3.0, "reversed": True}],
                      self_weight_enabled=True, gravity_m_s2=[0.0, 0.0, -9810.0])
    with pytest.raises(_Stop):
        worker._run(job)
    force, pressure, line = seen.made["ConstraintForce"], seen.made["ConstraintPressure"], seen.made["ForceDirection"]
    assert (force.Force, force.Reversed) == ("100.0 N", True) and force.References == [(seen.beam, ["Face2"])]
    assert (line.X2, line.Y2, line.Z2) == pytest.approx((0.0, 0.6, -0.8)) and force.Direction == (line, ["Edge1"])
    assert (pressure.Pressure, pressure.Reversed) == ("3.0 MPa", True)
    assert seen.made["ConstraintFixed"].References == [(seen.beam, ["Face1"])]
    material = seen.made["MaterialSolid"].Material
    assert float(material["Density"].split()[0]) == pytest.approx(7850.0) and material["Density"].endswith("kg/m^3")
    assert material["YoungsModulus"] == "200000.0 MPa" and material["PoissonRatio"] == "0.3"
    assert seen.made["ConstraintSelfWeight"].GravityDirection == pytest.approx((0.0, 0.0, -1.0))
    assert seen.prefs["Ccx"]["ccxBinaryPath"] == "/pinned/ccx" and seen.prefs["Ccx"]["UseStandardCcxLocation"] is False
    assert seen.prefs["Gmsh"]["gmshBinaryPath"] == "/pinned/gmsh" and seen.prefs["Gmsh"]["UseStandardGmshLocation"] is False


@pytest.mark.parametrize(("case", "code"), [
    ("unknown_face", "FACE_UNKNOWN"), ("drift", "FREECAD_FEM_CONTRACT_DRIFT"), ("recompute", "FREECAD_RECOMPUTE_FAILED"),
    ("alias", "FREECAD_ALIAS_NOT_FOUND"),
])
def test_worker_refuses_what_the_part_or_freecad_does_not_have(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                              case: str, code: str) -> None:
    worker = _load_real_worker()
    _fake_freecad(monkeypatch, tmp_path, worker, state=("Invalid",) if case == "recompute" else ())
    job = _worker_job()
    if case == "unknown_face":
        job["settings"]["fixed"] = [{"faces": [{"face": 3}]}]
    elif case == "drift":
        monkeypatch.setattr(worker, "_probe", lambda job: {"contract_ok": False, "property_drift": {"X": ["Y"]}})
    elif case == "alias":
        job["parameter_overrides"] = [{"alias": "Width", "expression": "1 mm", "source": "user"}]
    with pytest.raises(worker.WorkerError) as refused:
        worker._run(job)
    assert refused.value.code == code


def test_worker_applies_a_known_alias_to_the_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()
    seen = _fake_freecad(monkeypatch, tmp_path, worker)
    job = _worker_job()
    job["parameter_overrides"] = [{"alias": "Length", "expression": "210 mm", "source": "user"}]
    with pytest.raises(_Stop):
        worker._run(job)
    assert seen.sheet_edits == [("A1", "210 mm")]


@pytest.mark.parametrize(("expression", "accepted"), [("210 mm", True), ("210", True), ("300 kg", False), ("300 deg", False)])
def test_worker_refuses_an_override_of_another_unit_dimension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                             expression: str, accepted: bool) -> None:
    worker = _load_real_worker()
    _fake_freecad(monkeypatch, tmp_path, worker)
    job = _worker_job()
    job["parameter_overrides"] = [{"alias": "Length", "expression": expression, "source": "user"}]
    with pytest.raises(_Stop if accepted else worker.WorkerError) as raised:
        worker._run(job)
    if not accepted:
        assert raised.value.code == "FREECAD_ALIAS_UNIT_MISMATCH"
        assert "same kind of unit as the current one, or a plain number" in raised.value.message


def test_worker_says_what_to_type_for_a_plain_number_parameter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()
    seen = _fake_freecad(monkeypatch, tmp_path, worker)
    doc = worker._freecad().openDocument("part")
    doc.Objects[1].get = lambda cell: SimpleNamespace(Unit=SimpleNamespace(Signature=(1, 0, 0))) if seen.sheet_edits else 100.0
    job = _worker_job()
    job["parameter_overrides"] = [{"alias": "Length", "expression": "120 mm", "source": "user"}]
    with pytest.raises(worker.WorkerError) as refused:
        worker._run(job)
    assert "type a number or a formula without a unit: 120, not 120 mm" in refused.value.message


@pytest.mark.parametrize("patch", [
    {"mesh_max_length_mm": 10**400},
    {"gravity_m_s2": [0, 0, 10**400]},
    {"forces": [{"faces": [_face(2)], "magnitude_n": 10**400, "direction": [0, 0, -1]}]},
    {"fixed": [{"faces": [{"face": 1, "area_mm2": 10**400}]}]},
])
def test_a_huge_integer_is_a_422_not_a_crash(env, patch: dict) -> None:
    _, digest = env
    with _client() as client:
        response = client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": patch})
    assert response.status_code == 422 and response.json()["detail"]["code"] == "SETTING_NOT_FINITE"


def test_a_setup_saved_on_a_larger_host_is_not_corrupt(env) -> None:
    _, digest = env
    path = fem_service._setup_path("main", digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_stored({"solver_cpus": 100_000}), encoding="utf-8")
    assert fem_service.get_setup("main", digest)["values"]["solver_cpus"] == 100_000


def test_a_direction_too_large_to_normalise_is_refused() -> None:
    with pytest.raises(fem.FemSettingError):
        _setup(forces=[{"faces": [_face(2)], "magnitude_n": 1.0, "direction": [1e200, 0, 0]}])


def _stored(values: dict | None = None, sources: dict | None = None) -> str:
    setup = fem.default_setup()
    return json.dumps({**setup, "values": {**setup["values"], **(values or {})}, "sources": {**setup["sources"], **(sources or {})}})


@pytest.mark.parametrize("content", [
    "{not json", "[]", '{"values": {}, "sources": {}}', _stored({"fixed": "abc"}), _stored({"mesh_max_length_mm": "10"}),
    _stored({"mesh_min_length_mm": 50.0}), _stored(sources={"fixed": "robot"}),
], ids=["not json", "not an object", "no fields", "constraint as text", "number as text", "min above max", "unknown source"])
def test_a_corrupt_setup_is_reported_and_only_a_whole_setup_replaces_it(env, content: str) -> None:
    _, digest = env
    with _client() as client:
        _ready_setup(client, digest)
        fem_service._setup_path("main", digest).write_text(content, encoding="utf-8")
        for response in (client.get(f"{BASE}/setup", params={"file_sha256": digest}),
                         client.post(f"{BASE}/runs", json={"file_sha256": digest}),
                         client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": {"mesh_max_length_mm": 2.0}})):
            assert response.status_code == 409 and response.json()["detail"]["code"] == "FREECAD_FEM_SETUP_CORRUPT"
        assert fem_service._setup_path("main", digest).read_text(encoding="utf-8") == content
        whole = {**fem.default_setup()["values"], **_full_values()}
        assert client.put(f"{BASE}/setup", json={"file_sha256": digest, "values": whole}).status_code == 200
        assert client.get(f"{BASE}/setup", params={"file_sha256": digest}).json()["values"]["material_id"] == "pet"


def test_concurrent_setup_changes_are_not_lost(env, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    _, digest = env
    real = fem.apply_patch

    def slow(*args, **kwargs):
        time.sleep(0.2)  # both writers have read the setup unless the change is serialised
        return real(*args, **kwargs)

    monkeypatch.setattr(fem, "apply_patch", slow)
    failures: list[BaseException] = []

    def change(patch: dict) -> None:
        try:
            fem_service.put_setup("main", digest, patch, "user")
        except BaseException as exc:  # noqa: BLE001 - reported by the assertion below
            failures.append(exc)

    writers = [threading.Thread(target=change, args=(patch,)) for patch in ({"mesh_max_length_mm": 2.0}, {"mesh_element_order": 1})]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    values = fem_service.get_setup("main", digest)["values"]
    assert not failures and (values["mesh_max_length_mm"], values["mesh_element_order"]) == (2.0, 1)


def test_worker_probe_reports_a_missing_property(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _load_real_worker()
    names = ("makeMaterialSolid", "makeConstraintFixed", "makeConstraintForce", "makeConstraintPressure",
             "makeConstraintSelfWeight", "makeMeshGmsh", "makeSolverCalculiXCcxTools")
    monkeypatch.setitem(sys.modules, "ObjectsFem",
                        SimpleNamespace(**dict.fromkeys(names, lambda doc: SimpleNamespace(PropertiesList=["Force"]))))
    monkeypatch.setattr(worker, "_freecad", lambda: SimpleNamespace(newDocument=lambda name: SimpleNamespace(Name=name),
                                                                      closeDocument=lambda name: None, Version=lambda: ["1"]))
    result = worker._probe({"contract_properties": {"Fem::ConstraintForce": ["Force", "Reversed"], "Fem::Unknown": []}})
    assert not result["contract_ok"]
    assert result["property_drift"] == {"Fem::ConstraintForce": ["Reversed"], "Fem::Unknown": ["<object type unknown to the worker>"]}


@pytest.mark.parametrize("job", [
    {"parameter_overrides": [{"alias": "a b", "expression": "1"}]},
    {"parameter_overrides": [{"alias": "A", "expression": "1", "script": "x"}]},
    {"material": {"name": "S", "script": "x"}},
])
def test_worker_refuses_a_malformed_alias_or_material(tmp_path: Path, job: dict) -> None:
    worker = _load_real_worker()
    (tmp_path / "job.json").write_text(json.dumps({"operation": "run", **job}), encoding="utf-8")
    with pytest.raises(worker.WorkerError) as refused:
        worker._load_job(str(tmp_path / "job.json"))
    assert refused.value.code == "FREECAD_FEM_JOB_INVALID"
